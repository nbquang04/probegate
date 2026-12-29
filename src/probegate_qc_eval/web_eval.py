"""Scripted Playwright functional QA runner for QC Chat Assistant /chat loopback UI."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from probegate_qc_eval.safety import redact, validate_target_url


def _import_sync_playwright():
    """Import Playwright sync API, optionally using QC_PLAYWRIGHT_SITE_PACKAGES fallback."""
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright
    except ModuleNotFoundError:
        extra = os.environ.get("QC_PLAYWRIGHT_SITE_PACKAGES", "").strip()
        if extra and extra not in sys.path:
            sys.path.append(extra)
            from playwright.sync_api import sync_playwright
            return sync_playwright
        raise


def _parse_ndjson(raw_text: str) -> list[dict[str, Any]]:
    """Parse UTF-8 NDJSON stream lines into JSON event objects."""
    events: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def _origin(url: str) -> str:
    """Return scheme://netloc origin for same-origin route gating."""
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}"


def run_qc_web_case(
    *,
    base_url: str,
    case_meta: dict[str, Any],
    case_input: dict[str, Any],
    artifact_root: Path,
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """Execute a scripted Playwright functional QA case against a loopback /chat UI."""
    validate_target_url(base_url)
    case_id = str(case_meta.get("case_id") or "qc-web-case")
    repeat_index = int(case_meta.get("repeat_index") or 1)
    turns = case_input.get("turns") or [{"turn_index": 1, "user_message": str(case_input.get("message", ""))}]
    folder = artifact_root / case_id / f"r{repeat_index}"
    folder.mkdir(parents=True, exist_ok=True)

    sync_playwright = _import_sync_playwright()
    actions: list[dict[str, Any]] = []
    screenshots: list[str] = []
    terminal_turns: list[dict[str, Any]] = []
    turn_results: list[dict[str, Any]] = []
    trusted_origin = _origin(base_url)
    start_ts = time.monotonic()

    verdict = "PASS"
    error_code: str | None = None
    reason = "All Web UI and NDJSON expectations passed"
    active_session_id: str | None = None
    video_path: Path | None = None

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            record_video_dir=str(folder),
            record_video_size={"width": 1280, "height": 800},
            service_workers="block",
            accept_downloads=False,
        )

        def _route_gate(route) -> None:
            if _origin(route.request.url) == trusted_origin:
                route.continue_()
            else:
                route.abort()

        context.route("**/*", _route_gate)
        page = context.new_page()
        page.set_default_timeout(timeout_s * 1000)
        video = page.video

        captured_streams: list[dict[str, Any]] = []

        def _on_response(resp) -> None:
            if resp.url.endswith("/v1/chat/stream") and resp.request.method == "POST":
                try:
                    raw = resp.text()
                except Exception:
                    raw = ""
                captured_streams.append({"status": resp.status, "raw": raw})

        page.on("response", _on_response)

        try:
            page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
            page.locator("form.composer textarea").wait_for()
            actions.append({"action": "open_chat", "url": base_url})

            for t in turns:
                t_idx = int(t.get("turn_index") or 1)
                msg = str(t.get("user_message") or "")
                expected = t.get("expected") or {}
                before_streams = len(captured_streams)
                before_turns = page.locator("article.turn").count()

                page.locator("form.composer textarea").fill(msg)
                actions.append({"action": "fill_question", "turn_index": t_idx, "length": len(msg)})

                page.locator("form.composer button[type='submit']").click()
                actions.append({"action": "click_send", "turn_index": t_idx})

                page.wait_for_function(
                    "(before) => document.querySelectorAll('article.turn').length > before && "
                    "document.querySelector('form.composer')?.getAttribute('aria-busy') === 'false' && "
                    "!!document.querySelector('article.turn:last-of-type .answer, article.turn:last-of-type .request-error')",
                    arg=before_turns,
                    timeout=timeout_s * 1000,
                )

                shot_path = folder / f"turn_{t_idx}_r{repeat_index}.png"
                page.screenshot(path=str(shot_path))
                screenshots.append(str(shot_path))

                new_streams = captured_streams[before_streams:]
                if not new_streams:
                    verdict, error_code, reason = "ERROR", "infra_error", f"Turn {t_idx}: no /v1/chat/stream response captured"
                    break

                stream_rec = new_streams[-1]
                if stream_rec["status"] >= 500:
                    verdict, error_code, reason = "ERROR", "infra_error", f"Turn {t_idx}: HTTP {stream_rec['status']} from /v1/chat/stream"
                    break

                events = _parse_ndjson(stream_rec["raw"])
                terminal_turns.append({"turn_index": t_idx, "status": stream_rec["status"], "events": events})

                err_ev = next((e for e in events if e.get("type") == "error"), None)
                if err_ev is not None:
                    verdict, error_code, reason = "ERROR", "infra_error", f"Turn {t_idx}: stream error ({err_ev.get('error', {}).get('code', 'STREAM_ERROR')})"
                    break

                done_ev = next((e for e in events if e.get("type") == "done"), None)
                if done_ev is None or not isinstance(done_ev.get("response"), dict):
                    verdict, error_code, reason = "ERROR", "infra_error", f"Turn {t_idx}: missing done.response in NDJSON"
                    break

                resp_obj = done_ev["response"]
                obs_route = resp_obj.get("route")
                obs_cits = resp_obj.get("citations") or []
                obs_trace = resp_obj.get("trace_id")
                obs_session = resp_obj.get("session_id")

                if t_idx == 1:
                    if not obs_session:
                        verdict, error_code, reason = "FAIL", "session_mismatch", "Turn 1: missing session_id in done.response"
                        break
                    active_session_id = str(obs_session)
                elif str(obs_session) != active_session_id:
                    verdict, error_code, reason = "FAIL", "session_mismatch", f"Turn {t_idx}: session_id {obs_session} != {active_session_id}"
                    break

                if expected.get("require_trace_id", True) and not (isinstance(obs_trace, str) and obs_trace.strip()):
                    verdict, error_code, reason = "FAIL", "missing_trace_id", f"Turn {t_idx}: missing trace_id in done.response"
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

                last_turn = page.locator("article.turn").last
                if not last_turn.locator(".answer").inner_text().strip():
                    verdict, error_code, reason = "FAIL", "ui_answer_empty", f"Turn {t_idx}: rendered .answer is empty"
                    break

                if exp_sources:
                    cit_links = last_turn.locator(".citations a")
                    if cit_links.count() == 0:
                        verdict, error_code, reason = "FAIL", "ui_citation_mismatch", f"Turn {t_idx}: citations not rendered in UI"
                        break
                    href = cit_links.first.get_attribute("href") or ""
                    if not href:
                        verdict, error_code, reason = "FAIL", "ui_citation_mismatch", f"Turn {t_idx}: citation link missing href"
                        break
                    src_resp = context.request.get(href if href.startswith("http") else f"{trusted_origin}{href}")
                    actions.append({"action": "open_citation", "turn_index": t_idx, "href": href, "status": src_resp.status})
                    if src_resp.status != 200:
                        verdict, error_code, reason = "FAIL", "ui_citation_mismatch", f"Turn {t_idx}: citation URL returned {src_resp.status}"
                        break

                turn_results.append({
                    "turn_index": t_idx,
                    "session_id": obs_session,
                    "route": obs_route,
                    "source_ids": obs_sources,
                    "trace_id": obs_trace,
                })
        except Exception as exc:
            verdict, error_code, reason = "ERROR", "infra_error", f"Playwright execution error: {type(exc).__name__}: {exc}"
        finally:
            (folder / "actions.json").write_text(json.dumps(actions, indent=2), encoding="utf-8")
            (folder / "terminal.json").write_text(json.dumps(terminal_turns, indent=2), encoding="utf-8")
            context.close()
            if video is not None:
                raw_vid = Path(video.path())
                target_vid = folder / "video.webm"
                if raw_vid.exists() and raw_vid != target_vid:
                    if target_vid.exists():
                        target_vid.unlink()
                    raw_vid.replace(target_vid)
                video_path = target_vid if target_vid.exists() else raw_vid
            browser.close()

    latency_ms = int((time.monotonic() - start_ts) * 1000)
    return {
        "verdict": verdict,
        "reason": reason,
        "error_code": error_code,
        "latency_ms": latency_ms,
        "evidence_request": redact({"mode": "qc_web", "base_url": base_url, "case_id": case_id, "repeat_index": repeat_index}, []),
        "evidence_response": redact({"turns": turn_results, "terminal_count": len(terminal_turns)}, []),
        "artifacts": {
            "case_id": case_id,
            "repeat_index": repeat_index,
            "folder": str(folder),
            "video": str(video_path) if video_path else None,
            "screenshots": screenshots,
            "actions": str(folder / "actions.json"),
            "terminal": str(folder / "terminal.json"),
        },
    }
