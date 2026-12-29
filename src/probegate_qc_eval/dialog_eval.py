"""Multi-turn HTTP Dialog functional QA runner for QC Chat Assistant POST /v1/chat."""

from __future__ import annotations

import time
from typing import Any, Callable

import httpx

from probegate_qc_eval.safety import redact, validate_target_url

SenderFn = Callable[[str, str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]]


def _default_sender(method: str, url: str, headers: dict[str, str], body: dict[str, Any], timeout_s: float) -> tuple[int, dict[str, Any]]:
    """Send HTTP JSON request using httpx and return (status_code, json_body)."""
    with httpx.Client(timeout=timeout_s) as client:
        resp = client.request(method, url, headers=headers, json=body)
        try:
            data = resp.json()
        except Exception:
            data = {}
        return resp.status_code, data if isinstance(data, dict) else {}


def run_qc_dialog_case(
    *,
    base_url: str,
    case_meta: dict[str, Any],
    case_input: dict[str, Any],
    timeout_s: float = 20.0,
    sender: SenderFn | None = None,
    auth_token: str | None = None,
) -> dict[str, Any]:
    """Execute a multi-turn Dialog case against POST /v1/chat, preserving session_id."""
    validate_target_url(base_url)
    case_id = str(case_meta.get("case_id") or "qc-dialog-case")
    repeat_index = int(case_meta.get("repeat_index") or 1)
    turns = case_input.get("turns") or [{"turn_index": 1, "user_message": str(case_input.get("message", ""))}]
    send_fn = sender or _default_sender

    headers = {"Content-Type": "application/json"}
    secrets = [auth_token] if auth_token else []
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"

    start_ts = time.monotonic()
    active_session_id: str | None = None
    verdict = "PASS"
    error_code: str | None = None
    reason = "All Dialog turns passed"
    turn_results: list[dict[str, Any]] = []

    for t in turns:
        t_idx = int(t.get("turn_index") or 1)
        msg = str(t.get("user_message") or "")
        expected = t.get("expected") or {}
        req_body = {"message": msg, "session_id": active_session_id}

        try:
            status, data = send_fn("POST", base_url, headers, req_body, timeout_s)
        except Exception as exc:
            verdict, error_code, reason = "ERROR", "infra_error", f"Turn {t_idx}: {type(exc).__name__}: {exc}"
            break

        if status >= 500 or status == 0:
            verdict, error_code, reason = "ERROR", "infra_error", f"Turn {t_idx}: HTTP {status}"
            break
        if status >= 400:
            verdict, error_code, reason = "FAIL", f"http_{status}", f"Turn {t_idx}: unexpected HTTP {status}"
            break

        obs_session = data.get("session_id")
        obs_route = data.get("route")
        obs_cits = data.get("citations") or []
        obs_trace = data.get("trace_id")
        obs_answer = data.get("answer")

        if t_idx == 1:
            if not obs_session:
                verdict, error_code, reason = "FAIL", "session_mismatch", "Turn 1: missing session_id in response"
                break
            active_session_id = str(obs_session)
        elif str(obs_session) != active_session_id:
            verdict, error_code, reason = "FAIL", "session_mismatch", f"Turn {t_idx}: session_id {obs_session} != {active_session_id}"
            break

        if expected.get("require_trace_id", True) and not (isinstance(obs_trace, str) and obs_trace.strip()):
            verdict, error_code, reason = "FAIL", "missing_trace_id", f"Turn {t_idx}: missing trace_id"
            break

        exp_route = expected.get("route")
        if exp_route is not None and obs_route != exp_route:
            verdict, error_code, reason = "FAIL", "wrong_route", f"Turn {t_idx}: expected route '{exp_route}', got '{obs_route}'"
            break

        exp_sources = expected.get("source_ids")
        obs_sources = [c.get("source_id") for c in obs_cits if isinstance(c, dict)]
        if exp_sources is not None:
            if not obs_sources:
                verdict, error_code, reason = "FAIL", "missing_citation", f"Turn {t_idx}: expected citations {exp_sources}, got empty"
                break
            if not set(exp_sources).issubset(set(obs_sources)):
                verdict, error_code, reason = "FAIL", "wrong_citation", f"Turn {t_idx}: expected {exp_sources}, got {obs_sources}"
                break

        if not (isinstance(obs_answer, str) and obs_answer.strip()):
            verdict, error_code, reason = "FAIL", "empty_answer", f"Turn {t_idx}: empty answer"
            break

        turn_results.append({
            "turn_index": t_idx,
            "session_id": obs_session,
            "route": obs_route,
            "source_ids": obs_sources,
            "trace_id": obs_trace,
        })

    latency_ms = int((time.monotonic() - start_ts) * 1000)
    return {
        "verdict": verdict,
        "reason": reason,
        "error_code": error_code,
        "latency_ms": latency_ms,
        "evidence_request": redact({"mode": "qc_dialog", "base_url": base_url, "headers": headers, "case_id": case_id, "repeat_index": repeat_index}, secrets),
        "evidence_response": redact({"turns": turn_results}, secrets),
    }
