"""Offline tests for the local Legistar robots decision and real record guards."""

import json
import time

import pytest
import requests

from scraper import http
from scraper.source_access import (
    USER_AGENT,
    SourceAccess,
    SourceAccessError,
    policy_digest,
    validate_report,
)

API = "webapi.legistar.com"
HOSTS = [API, "milwaukee.legistar.com", "westalliswi.legistar.com",
         "madison.legistar.com", "cityofappleton.legistar.com", "waukesha.legistar.com"]


@pytest.fixture
def network(monkeypatch, legacy_legistar_policy):
    calls = []
    reply = {"status": 403, "headers": {}, "body": b"Access denied. Reference #18.ab.123.abc"}

    def send(adapter, request, **kwargs):
        assert kwargs["verify"] and request.headers["User-Agent"] == USER_AGENT
        assert "Authorization" not in request.headers
        calls.append(request.url)
        response = requests.Response()
        response.url, response.request = request.url, request
        response.status_code = reply["status"]
        response.headers.update(reply["headers"])
        response._content, response._content_consumed = reply["body"], True
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    return calls, reply


@pytest.mark.parametrize("code", [403, 404])
def test_local_review_is_limited_to_six_unavailable_files(network, code):
    from resume_legistar import LocalReview

    calls, reply = network
    reply["status"] = code
    review = LocalReview()
    default = SourceAccess(use_report=False)
    assert {h for h, p in review.policies.items() if p != default.policies[h]} == set(HOSTS)
    for host in HOSTS:
        review.verify_robots(host, review.policies[host])
    assert calls == [f"https://{h}/robots.txt" for h in HOSTS]
    reply["status"] = 403
    with pytest.raises(SourceAccessError, match="HTTP 403"):
        default.verify_robots(API, default.policies[API])
    other = "campaignfinance.wi.gov"
    with pytest.raises(SourceAccessError, match="HTTP 403"):
        review.verify_robots(other, review.policies[other])


@pytest.mark.parametrize("status,headers,body", [
    (403, {"Retry-After": "60"}, b"denied"),
    (403, {"X-RateLimit-Reset": "120"}, b"denied"),
    (403, {"X-RateLimit-Remaining": "0"}, b"denied"),
    (403, {"WWW-Authenticate": "Basic"}, b"denied"),
    (403, {}, b"User-agent: *\nDisallow: /"),
    (404, {"Retry-After": "1"}, b""),
    (200, {}, b"User-agent: *\nDisallow: /"),
    (302, {"Location": "/login"}, b""),
    (401, {}, b""), (429, {}, b""), (500, {}, b""),
])
def test_other_policy_responses_stop(network, status, headers, body):
    from resume_legistar import LocalReview

    calls, reply = network
    reply.update(status=status, headers=headers, body=body)
    review = LocalReview()
    with pytest.raises(SourceAccessError):
        review.verify_robots(API, review.policies[API])
    assert calls == [f"https://{API}/robots.txt"]


@pytest.mark.parametrize("status", [200, 401, 403, 429])
def test_data_request_uses_normal_collector_guards(network, tmp_path, monkeypatch, status):
    from resume_legistar import LocalReview

    calls, reply = network
    review = LocalReview()
    review.verify_robots(API, review.policies[API])
    now = time.time()
    report = {"version": 1, "started_at": now, "policy_sha256": policy_digest(review.policies),
              "sources": {host: {"state": "pending"} for host in review.policies}}
    report["sources"][API] = {"state": "approved", "checked_at": now}
    with pytest.raises(SourceAccessError, match="mismatched"):
        validate_report(report, SourceAccess().policies, now)
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    monkeypatch.setenv("SOURCE_POLICY_REPORT", str(path))
    monkeypatch.setattr(http, "ACCESS", SourceAccess(review.policies))
    reply.update(status=status, body=b"[]")
    url = f"https://{API}/v1/milwaukee/VoteTypes"
    with http.session() as session:
        with pytest.raises(SourceAccessError, match="Unreviewed"):
            session.get(f"https://{API}/v1/other/VoteTypes")
        if status == 200:
            assert session.get(url).json() == []
        else:
            with pytest.raises(SourceAccessError, match=f"HTTP {status}"):
                session.get(url)
            with pytest.raises(SourceAccessError, match="stopped"):
                session.get(url)
    assert calls == [f"https://{API}/robots.txt", url]
