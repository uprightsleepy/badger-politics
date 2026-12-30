"""Check Legistar's reviewed robots endpoints without collecting or saving state."""

import html
import re
import time
from datetime import UTC, datetime

from scraper.source_access import SourceAccess, SourceAccessError


def support_reference(response, **kwargs):
    """Keep one provider reference for support, never the error page or cookies."""
    if response.status_code == 403:
        body = html.unescape(response.content[:8192].decode("ascii", errors="replace"))
        match = re.search(r"Reference\s*#\s*([a-f0-9]{1,16}(?:\.[a-f0-9]{1,16}){3})\b", body, re.I)
        if match:
            print(f"Access denial reference {match[1]}", flush=True)


class LegistarCheck(SourceAccess):
    def _robots_response(self, http, url, host, policy):
        if url != f"https://{host}/robots.txt":
            raise SourceAccessError(f"Unexpected robots redirect for {host}")
        http.hooks["response"] = [support_reference]
        return super()._robots_response(http, url, host, policy)


def main() -> int:
    access = LegistarCheck(use_report=False)
    hosts = [host for host in access.policies if host.endswith(".legistar.com")]
    if "webapi.legistar.com" not in hosts:
        raise SystemExit("No Legistar API policy found")
    hosts.sort(key=lambda host: host != "webapi.legistar.com")
    for index, host in enumerate(hosts):
        policy = access.policies[host]
        if policy.get("paused"):
            print(f"{host} is paused. Stopping without a request.")
            return 1
        if index:
            time.sleep(policy["delay_seconds"])
        print(f"{datetime.now(UTC).isoformat()} https://{host}/robots.txt", flush=True)
        try:
            access.verify_robots(host, policy)
        except SourceAccessError as error:
            print(f"Stopped. {error}", flush=True)
            return 1
        print(f"Matched the reviewed HTTP {policy['robots']['status']} response", flush=True)
    print("All Legistar policy checks passed. No records requested or checkpoints changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
