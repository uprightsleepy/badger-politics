"""Small GCS adapter. Tokens, raw responses, and data never go to public logs."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

import requests


class StorageError(RuntimeError):
    pass


class Conflict(StorageError):
    pass


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def denial_category(response) -> str:
    """Only fixed labels are safe to show in public logs."""
    categories = {
        "BILLING_DISABLED": "billing disabled",
        "billingNotEnabled": "billing disabled",
        "accountDisabled": "account disabled",
        "IAM_PERMISSION_DENIED": "permission denied",
        "rateLimitExceeded": "rate limit",
        "userRateLimitExceeded": "rate limit",
    }
    try:
        error = response.json()["error"]
        for entry in [*error.get("details", []), *error.get("errors", [])]:
            if category := categories.get(entry.get("reason")):
                return category
    except (ValueError, TypeError, AttributeError, KeyError, requests.RequestException):
        pass
    return "response omitted"


class GCS:
    def __init__(self, bucket: str):
        self.bucket = bucket
        self.http = requests.Session()
        executable = shutil.which("gcloud.cmd" if os.name == "nt" else "gcloud")
        if not executable:
            raise StorageError("Google Cloud CLI is not available on PATH")
        try:
            token = subprocess.run([executable, "auth", "print-access-token"], check=True,
                                   capture_output=True, text=True, timeout=60).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            raise StorageError("GCP authentication unavailable; check the CLI identity") from None
        if not token:
            raise StorageError("GCP access token is missing")
        self.http.headers["Authorization"] = f"Bearer {token}"
        self.base = f"https://storage.googleapis.com/storage/v1/b/{bucket}/o"

    def request(self, method: str, url: str, **kwargs):
        # Writes reconcile at their operation boundary; replaying a consumed
        # upload stream or an uncertain manifest mutation is not a safe retry.
        for attempt in range(4):
            response = None
            try:
                response = self.http.request(method, url, timeout=(30, 600), **kwargs)
            except requests.RequestException:
                if method not in ("GET", "HEAD") or attempt == 3:
                    raise StorageError(
                        "GCS transport interrupted; completion may need recovery") from None
            else:
                if (method not in ("GET", "HEAD") or attempt == 3
                        or response.status_code not in (408, 429, 500, 502, 503, 504)):
                    break
            delay = min(30, 2**attempt + random.random())
            if response is not None:
                retry_after = response.headers.get("Retry-After")
                if retry_after is not None:
                    try:
                        requested = float(retry_after) if retry_after.isdigit() else (
                            parsedate_to_datetime(retry_after) - datetime.now(UTC)).total_seconds()
                        if requested > 30:
                            break  # Return the failure rather than retry before its deadline.
                        delay = max(delay, requested)
                    except (ValueError, TypeError, OverflowError):
                        break  # Unknown retry timing requires review.
                response.close()
            time.sleep(delay)
        if response.status_code == 412:
            response.close()
            raise Conflict("GCS generation changed; do not overwrite the current state")
        if response.status_code == 404:
            response.close()
            raise FileNotFoundError("Checkpoint missing or expired; explicit recovery needed")
        if not response.ok:
            status = response.status_code
            detail = denial_category(response) if status == 403 else "response omitted"
            response.close()
            raise StorageError(f"GCS request failed (HTTP {status}); {detail}")
        return response

    def metadata(self, name: str) -> dict:
        return self.request("GET", f"{self.base}/{quote(name, safe='')}").json()

    def list_names(self, prefix: str) -> list[str]:
        names = []
        params = {"prefix": prefix, "maxResults": 1000, "fields": "items(name),nextPageToken"}
        for _ in range(10):
            result = self.request("GET", self.base, params=params).json()
            names.extend(item["name"] for item in result.get("items", []))
            token = result.get("nextPageToken")
            if not token:
                return names
            params["pageToken"] = token
        raise StorageError("Policy report listing exceeds its limit")

    def read_json(self, name: str) -> tuple[dict, str]:
        meta = self.metadata(name)
        with self.request("GET", f"{self.base}/{quote(name, safe='')}",
                          params={"alt": "media", "generation": meta["generation"]},
                          stream=True) as response:
            content = bytearray()
            for chunk in response.iter_content(65536):
                content.extend(chunk)
                if len(content) > 1024 * 1024:
                    raise StorageError("Manifest exceeds 1 MiB")
        return json.loads(content), str(meta["generation"])

    def upload(self, name: str, path: Path, generation: str = "0") -> dict:
        sha = digest(path)
        # Resumable initiation carries a checksum in metadata; completion is
        # atomic. Never retry an uncertain completion with a blind overwrite.
        response = self.request(
            "POST", f"https://storage.googleapis.com/upload/storage/v1/b/{self.bucket}/o",
            params={"uploadType": "resumable", "ifGenerationMatch": generation},
            json={"name": name, "metadata": {"sha256": sha}},
            headers={"X-Upload-Content-Length": str(path.stat().st_size)},
        )
        location = response.headers["Location"]
        if not location.startswith("https://storage.googleapis.com/"):
            raise StorageError("Unexpected GCS upload origin")
        try:
            with path.open("rb") as stream:
                meta = self.request("PUT", location, data=stream,
                                    headers={"Content-Length": str(path.stat().st_size)}).json()
        except StorageError:
            # The server may have committed before the connection disappeared.
            # Accept only the exact intended content; never overwrite to find out.
            meta = self.metadata(name)
            if (meta.get("metadata", {}).get("sha256") != sha
                    or int(meta["size"]) != path.stat().st_size):
                raise Conflict("Uncertain upload differs from the intended content") from None
        return {"object": name, "generation": str(meta["generation"]),
                "sha256": sha, "bytes": path.stat().st_size}

    def put_json(self, name: str, document: dict, scratch: Path, generation: str = "0"):
        path = scratch / "manifest-upload.json"
        path.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
        return self.upload(name, path, generation)

    def download(self, ref: dict, target: Path):
        pending = target.with_suffix(target.suffix + ".pending")
        try:
            for attempt in range(4):
                count = 0
                try:
                    with self.request("GET", f"{self.base}/{quote(ref['object'], safe='')}",
                                      params={"alt": "media", "generation": ref["generation"]},
                                      stream=True) as response, pending.open("wb") as stream:
                        for chunk in response.iter_content(1024 * 1024):
                            count += len(chunk)
                            if count > ref["bytes"]:
                                raise StorageError("Bundle exceeds its declared size")
                            stream.write(chunk)
                except requests.RequestException:
                    if attempt == 3:
                        raise StorageError("GCS download exhausted its retry budget") from None
                    if reserve := getattr(self, "reserve_retry", None):
                        reserve(ref["bytes"])
                    time.sleep(2**attempt + random.random())
                    continue
                if count != ref["bytes"] or digest(pending) != ref["sha256"]:
                    raise StorageError("Checkpoint digest/size mismatch")
                pending.replace(target)
                return
        finally:
            pending.unlink(missing_ok=True)

    def copy(self, ref: dict, name: str) -> dict:
        url = (f"{self.base}/{quote(ref['object'], safe='')}/rewriteTo/b/"
               f"{self.bucket}/o/{quote(name, safe='')}")
        params = {"sourceGeneration": ref["generation"], "ifGenerationMatch": "0"}
        try:
            while True:
                result = self.request("POST", url, params=params, json={}).json()
                if result["done"]:
                    meta = result["resource"]
                    break
                params["rewriteToken"] = result["rewriteToken"]
        except Conflict:
            # A previous completion may have succeeded just before a job died.
            meta = self.metadata(name)
            if (meta.get("metadata", {}).get("sha256") != ref["sha256"]
                    or int(meta["size"]) != ref["bytes"]):
                raise Conflict("Existing snapshot differs from this run") from None
        return {**ref, "object": name, "generation": str(meta["generation"])}

    def delete(self, name: str, generation: str):
        self.request("DELETE", f"{self.base}/{quote(name, safe='')}",
                     params={"ifGenerationMatch": generation}).close()

    def hold(self, ref: dict, held: bool):
        name = ref["object"]
        if (not name.startswith(("parser-state/checkpoints/runs/", "snapshots/"))
                or not re.fullmatch(r"[a-zA-Z0-9_./-]+", name) or ".." in name.split("/")):
            raise ValueError("Retention applies only to parser archives and snapshots")
        try:
            meta = self.metadata(name)
        except FileNotFoundError:
            if held:
                raise
            return  # An obsolete, already-released object can have expired.
        if (str(meta["generation"]) != ref["generation"]
                or int(meta["size"]) != ref["bytes"]
                or meta.get("metadata", {}).get("sha256") != ref["sha256"]):
            raise Conflict("Retention object differs from the validated manifest")
        owned = meta.get("metadata", {}).get("badgerParserHold") == "v1"
        if bool(meta.get("temporaryHold")) == held or not held and not owned:
            return
        metadata = {**meta.get("metadata", {}), "badgerParserHold": "v1" if held else None}
        try:
            self.request("PATCH", f"{self.base}/{quote(name, safe='')}",
                         params={"ifGenerationMatch": ref["generation"],
                                 "ifMetagenerationMatch": str(meta["metageneration"])},
                         json={"temporaryHold": held, "metadata": metadata}).close()
        except StorageError:
            current = self.metadata(name)
            if (str(current["generation"]) != ref["generation"]
                    or bool(current.get("temporaryHold")) != held
                    or held and current.get("metadata", {}).get("badgerParserHold") != "v1"):
                raise
