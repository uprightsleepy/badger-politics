"""Exercise the local Legistar diagnostic without touching live sources or state."""

import pytest
import requests

import check_legistar
from scraper.source_access import USER_AGENT


@pytest.fixture
def probe(monkeypatch, legacy_legistar_policy):
    calls = []
    monkeypatch.setattr(check_legistar.time, "sleep", lambda delay: None)

    def simulate(status, headers=None):
        def send(adapter, request, **kwargs):
            assert kwargs["verify"]
            assert request.method == "GET" and request.headers["User-Agent"] == USER_AGENT
            assert "Authorization" not in request.headers
            calls.append(request.url)
            response = requests.Response()
            response.url = request.url
            response.request = request
            response.status_code = status
            response.headers.update(headers or {})
            response._content = b"private details. Reference &#35;18.abcd.1234.00ff"
            response._content_consumed = True
            return response

        monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
        return check_legistar.main(), calls

    return simulate


def test_current_operator_hold_stops_diagnostics_without_transport(monkeypatch):
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send",
                        lambda *args, **kwargs: pytest.fail("Operator hold must prevent requests"))
    assert check_legistar.main() == 1


def test_checks_only_reviewed_robots_and_writes_no_state(probe, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SOURCE_POLICY_REPORT", "must-not-be-used.json")
    status, calls = probe(404)
    assert status == 0 and len(calls) == 6
    assert set(calls) == {f"https://{host}.legistar.com/robots.txt" for host in (
        "webapi", "milwaukee", "westalliswi", "madison", "cityofappleton", "waukesha",
    )}
    assert not list(tmp_path.iterdir())


def test_denial_shows_reference_and_retry_delay_without_body_or_further_requests(probe, capsys):
    status, calls = probe(403, {"Retry-After": "600", "Set-Cookie": "private-cookie"})
    assert status != 0 and calls == ["https://webapi.legistar.com/robots.txt"]
    output = capsys.readouterr().out
    assert "18.abcd.1234.00ff" in output and "HTTP 403" in output
    assert "Retry-After 600s" in output and "private" not in output


@pytest.mark.parametrize("code, headers", [
    (200, {}), (302, {"Location": "/Calendar.aspx"}), (429, {}),
])
def test_change_or_limit_stops_without_collecting(probe, code, headers):
    status, calls = probe(code, headers)
    assert status != 0 and calls == ["https://webapi.legistar.com/robots.txt"]
