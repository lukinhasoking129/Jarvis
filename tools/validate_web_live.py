"""Explicitly approved public-web probes, no model/user context or retries.

--authorize-public-probes is always required. If a report exists, ONLY
--resume-remaining can continue its unused consent (four reserved hops TOTAL).
Each untouched fixed probe can run once; redirects/failures consume that cap.
The production fetcher, TLS checks, SSRF checks, quotas and cooldowns remain.
Native blocking DNS is cooperative, not forcibly cancellable.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
from pathlib import Path
import socket
import ssl
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from web_research import WebResearch, WebResearchError, HTTPSPinnedFetcher

REPORT_PATH = ROOT / "VALIDACAO_WEB_PUBLICA.json"
PROBES = (
    ("page", "https://example.com/"),
    ("page", "https://docs.python.org/robots.txt"),
    ("search", "site:docs.python.org Python unittest"),
    ("search", "site:sqlite.org SQLite transactions"),
)


def _utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _sanitized_exception(exc, stage):
    # No str(exc), URLs, IPs, peer certificate, headers, query or traceback text.
    if isinstance(exc, socket.gaierror):
        stage = "dns"
    elif isinstance(exc, ssl.SSLError):
        stage = "tls"
    else:
        frame = exc.__traceback__
        names = []
        while frame is not None:
            names.append(frame.tb_frame.f_code.co_name)
            frame = frame.tb_next
        if stage == "connect_tls_or_send" and names and names[-1] == "connect":
            stage = "tcp_connect"
    result = {"type": type(exc).__name__, "stage": stage}
    for field in ("errno", "winerror", "verify_code"):
        value = getattr(exc, field, None)
        if isinstance(value, int):
            result[field] = value
    return result


class _DiagnosticResponse:
    def __init__(self, response, owner):
        self._response, self._owner = response, owner

    def __getattr__(self, name):
        return getattr(self._response, name)

    def read(self, *args):
        self._owner.stage = "http_body"
        return self._response.read(*args)


class _DiagnosticConnection:
    def __init__(self, connection, owner):
        self._connection, self._owner = connection, owner

    def request(self, *args, **kwargs):
        self._owner.stage = "connect_tls_or_send"
        self._owner.request_paths_entered += 1
        result = self._connection.request(*args, **kwargs)
        self._owner.request_writes_completed += 1
        return result

    def getresponse(self):
        self._owner.stage = "http_headers"
        response = self._connection.getresponse()
        self._owner.responses_received += 1
        return _DiagnosticResponse(response, self._owner)

    def close(self):
        return self._connection.close()


class DiagnosticFetcher(HTTPSPinnedFetcher):
    """Wrap test seams, not production code; preserve original exceptions."""
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.stage = "validation_or_quota"
        self.diagnostics = []
        self.dns_attempts = 0
        self.request_paths_entered = 0
        self.request_writes_completed = 0
        self.responses_received = 0
        resolver, factory = self.resolver, self.connection_factory

        def resolve(*args, **kw):
            self.stage = "dns"
            self.dns_attempts += 1
            value = resolver(*args, **kw)
            self.stage = "dns_validation"
            return value

        def connection(*args, **kw):
            self.stage = "connection_setup"
            return _DiagnosticConnection(factory(*args, **kw), self)

        self.resolver, self.connection_factory = resolve, connection

    def read(self, *args, **kwargs):
        self.stage = "validation_or_quota"
        try:
            return super().read(*args, **kwargs)
        except Exception as exc:
            self.diagnostics.append(_sanitized_exception(exc, self.stage))
            raise


class ProbeResearch(WebResearch):
    def __init__(self, *, prior_hops=0, on_reservation=None, **kwargs):
        super().__init__(**kwargs)
        self.session_requests = prior_hops
        self._daily_requests = prior_hops  # Conservative across the short resume.
        self._day = dt.datetime.now(dt.timezone.utc).date().isoformat()
        self.on_reservation = on_reservation

    def _reserve_request(self):
        if self.session_requests >= 4:
            raise WebResearchError("Four-hop validation consent exhausted.", "validation_quota")
        super()._reserve_request()
        # Write-ahead evidence: a crash must not silently restore spent consent.
        if self.on_reservation is not None:
            self.on_reservation(self.session_requests)


def _previous_state(previous):
    consumed = previous.get("http_hops")
    if not isinstance(consumed, int) or not 0 <= consumed <= 4:
        raise ValueError("Previous report has no trustworthy consent-hop count.")
    entries = previous.get("probes", [])
    if not isinstance(entries, list):
        raise ValueError("Invalid previous probe evidence.")
    states, last_hops = {}, 0
    for entry in entries:
        key = (entry.get("operation"), entry.get("payload"))
        if key not in PROBES:
            raise ValueError("Previous report contains a probe outside fixed consent.")
        hops = entry.get("http_hops_so_far", last_hops)
        attempted = entry.get("attempted")
        if attempted is None:
            attempted = isinstance(hops, int) and hops > last_hops
        if attempted or entry.get("status") == "IN_PROGRESS":
            saved = copy.deepcopy(entry)
            saved["attempted"] = bool(attempted)
            saved.setdefault("status", "PASSED" if saved.get("ok") else "FAILED")
            states[key] = saved
        last_hops = hops if isinstance(hops, int) else last_hops
    return consumed, states


def _wait_production_interval(web):
    remaining = max(0.0, web._next_request - web.clock())
    if remaining >= 299:
        return False
    if remaining > 31:
        return False
    if remaining:
        print(json.dumps({"waiting_production_seconds": round(remaining, 3)}), flush=True)
        # One bounded wait for the production timer; no polling or timer reset.
        time.sleep(remaining + 0.05)
    return True


def run(*, previous=None, report_path=REPORT_PATH, fetcher=None):
    prior_hops, retained = _previous_state(previous) if previous is not None else (0, {})
    historical = []
    if previous is not None:
        historical = list(previous.get("previous_attempts", []))[-1:]
        snapshot = {key: copy.deepcopy(value) for key, value in previous.items()
                    if key != "previous_attempts"}
        historical.append(snapshot)
    report = {
        "status": "running", "started_at_utc": _utc(), "resume_remaining": previous is not None,
        "previous_attempts": historical[-2:], "user_context_sent": False,
        "model_used": False, "retries": 0,
        "consent_scope": "Exactly four fixed public probes, at most four reserved hops across original and continuation; no retries.",
        "configured": {"public_https": True, "dns": True, "search": True, "probe_count": 4},
        "attempted": {"probes": len(retained), "http_hops_reserved": prior_hops,
                      "dns_calls_this_run": 0, "request_paths_entered_this_run": 0,
                      "request_writes_completed_this_run": 0, "responses_received_this_run": 0,
                      "search_probes": sum(key[0] == "search" for key in retained)},
        "successful": {"probes": 0, "search_probes": 0},
        "probes": list(retained.values()), "errors": [], "http_hops": prior_hops,
        "limits": {"max_http_hops_total": 4, "remaining_at_start": 4 - prior_hops,
                   "per_turn_hops": 2, "per_day_hops": 24, "body_bytes": 400000,
                   "result_chars": 2950},
        "scope": "Production HTTPS pinning/TLS/parser/quotas; not an OS sandbox. Native DNS can outlast cooperative deadline. No Gemini/iPhone/audio.",
        "notes": [
            "A reserved hop precedes DNS: reservation alone does not prove DNS, TCP, TLS or HTTP completed.",
            "Legacy real_https/real_dns/real_search flags in previous_attempts were configuration, not successful-network evidence.",
            "No failed or reserved probe is retried. Only previously cooldown-blocked/untouched fixed probes may run.",
            "Diagnostics contain exception class, stage and numeric codes only; no raw exception text or peer certificate.",
        ],
    }
    fetcher = fetcher or DiagnosticFetcher()
    started = time.monotonic()

    def save():
        if report_path is not None:
            Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    def reservation(total):
        report["http_hops"] = total
        report["attempted"]["http_hops_reserved"] = total
        if active_entry is not None:
            active_entry["attempted"] = True
            active_entry["http_hops_so_far"] = total
        save()

    active_entry = None
    web = ProbeResearch(enabled=True, fetcher=fetcher, prior_hops=prior_hops,
                        on_reservation=reservation)
    # Restore any still-live failure cooldown from the old wall-clock evidence.
    if previous is not None:
        pending = []
        for item in previous.get("probes", []):
            code = item.get("code")
            if code not in {"fetch_failed", "rate_limited", "http_error", "content_type", "body_size", "redirect", "blocked", "timeout"}:
                continue
            stamp = item.get("finished_at_utc") or previous.get("finished_at_utc") or previous.get("started_at_utc")
            if stamp:
                ended = dt.datetime.fromisoformat(stamp)
                duration = 300 if code == "rate_limited" else 30
                elapsed = max(0.0, (dt.datetime.now(dt.timezone.utc) - ended).total_seconds())
                pending.append(max(0.0, duration - elapsed))
        if pending:
            web._next_request = web.clock() + max(pending)
    stop_reason = None
    save()
    try:
        for operation, payload in PROBES:
            if (operation, payload) in retained:
                continue
            if web.session_requests >= 4:
                stop_reason = "quota"
            if stop_reason is None and not _wait_production_interval(web):
                stop_reason = "cooldown"
            entry = {"operation": operation, "payload": payload, "attempted": False,
                     "status": "NOT_TESTED", "http_hops_so_far": web.session_requests}
            report["probes"].append(entry)
            if stop_reason is not None:
                entry["reason"] = stop_reason
                continue
            active_entry = entry
            entry["status"] = "IN_PROGRESS"
            entry["started_at_utc"] = _utc()
            save()
            before = web.session_requests
            diag_start = len(fetcher.diagnostics)
            tick = time.monotonic()
            web.reset_turn()
            result = (web.read_authorized_page(payload, authorized=True) if operation == "page"
                      else web.execute_tool("pesquisar_web", {"consulta": payload}))
            sources = result.get("fontes", [])
            valid_hashes = bool(sources) and all(source.get("sha256") == hashlib.sha256(
                source.get("trecho", "").encode("utf-8")).hexdigest() for source in sources)
            size = len(json.dumps(result, ensure_ascii=False))
            entry.update({"attempted": web.session_requests > before,
                          "status": "PASSED" if result.get("ok") and valid_hashes and size <= 2950 else "FAILED",
                          "finished_at_utc": _utc(), "seconds": round(time.monotonic() - tick, 3),
                          "ok": result.get("ok") is True, "code": result.get("code"),
                          "source_count": len(sources), "excerpt_hashes_valid": valid_hashes,
                          "serialized_chars": size, "result": result,
                          "diagnostics": fetcher.diagnostics[diag_start:],
                          "http_hops_so_far": web.session_requests})
            if not entry["attempted"]:
                entry["status"], entry["reason"] = "NOT_TESTED", result.get("code", "blocked")
            print(json.dumps(entry, ensure_ascii=False), flush=True)
            active_entry = None
            if result.get("code") == "rate_limited":
                stop_reason = "cooldown"
            elif result.get("code") in {"validation_quota", "quota"}:
                stop_reason = "quota"
            save()
    finally:
        report["http_hops"] = web.session_requests
        attempted_entries = [entry for entry in report["probes"] if entry.get("attempted", entry.get("http_hops_so_far", 0) > 0)]
        successful = [entry for entry in report["probes"] if entry.get("ok") and entry.get("source_count")
                      and entry.get("excerpt_hashes_valid") and entry.get("serialized_chars", 9999) <= 2950]
        report["attempted"].update({"probes": len(attempted_entries), "http_hops_reserved": web.session_requests,
            "search_probes": sum(entry["operation"] == "search" for entry in attempted_entries),
            "dns_calls_this_run": fetcher.dns_attempts,
            "request_paths_entered_this_run": fetcher.request_paths_entered,
            "request_writes_completed_this_run": fetcher.request_writes_completed,
            "responses_received_this_run": fetcher.responses_received})
        report["successful"] = {"probes": len(successful), "search_probes": sum(entry["operation"] == "search" for entry in successful)}
        report["successful_probes"] = len(successful)
        report["status"] = "passed" if len(successful) == 4 else "partial" if successful else "failed"
        report["turn_quota_respected"] = web.turn_requests <= 2
        report["consent_hop_cap_respected"] = web.session_requests <= 4
        report["direct_urls_not_granted_to_model"] = all(payload not in web._allowed_urls for operation, payload in PROBES if operation == "page")
        report["finished_at_utc"] = _utc()
        report["total_seconds_this_run"] = round(time.monotonic() - started, 3)
        save()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorize-public-probes", action="store_true")
    parser.add_argument("--resume-remaining", action="store_true")
    args = parser.parse_args()
    if not args.authorize_public_probes:
        parser.error("Explicit --authorize-public-probes required for: " + repr(PROBES))
    previous = None
    if REPORT_PATH.exists():
        if not args.resume_remaining:
            parser.error("Report already exists; fresh-run resets are prohibited. Use --resume-remaining.")
        previous = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    elif args.resume_remaining:
        parser.error("--resume-remaining requires an existing consent report.")
    report = run(previous=previous)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
