from __future__ import annotations

from pathlib import Path

import pytest

from probegate_qc_eval.cli import main as cli_main, start_fixture_server
from probegate_qc_eval.dialog_eval import run_qc_dialog_case
from probegate_qc_eval.safety import redact, validate_target_url
from probegate_qc_eval.web_eval import run_qc_web_case


@pytest.fixture()
def fixture_server():
    srv = start_fixture_server()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        srv.shutdown()


def test_loopback_safety_and_redaction():
    assert validate_target_url("http://127.0.0.1:8000/v1/chat") == "http://127.0.0.1:8000/v1/chat"
    assert validate_target_url("http://localhost:3000/chat") == "http://localhost:3000/chat"
    with pytest.raises(PermissionError):
        validate_target_url("https://example.com/v1/chat")
    with pytest.raises(ValueError):
        validate_target_url("ftp://127.0.0.1/v1/chat")

    cleaned = redact({"Authorization": "Bearer super-secret-token", "note": "secret-val"}, ["secret-val"])
    assert cleaned["Authorization"] == "***"
    assert cleaned["note"] == "***"


def test_dialog_two_turn_session_pass(fixture_server):
    res = run_qc_dialog_case(
        base_url=f"{fixture_server}/v1/chat",
        case_meta={"case_id": "DLG-PASS", "repeat_index": 1},
        case_input={
            "turns": [
                {"turn_index": 1, "user_message": "What is BVA?", "expected": {"route": "rag", "source_ids": ["istqb-ctfl-v4-note"]}},
                {"turn_index": 2, "user_message": "Give an example.", "expected": {"route": "rag", "source_ids": ["istqb-ctfl-v4-note"]}},
            ]
        },
        auth_token="demo-secret-token",
    )
    assert res["verdict"] == "PASS"
    turns = res["evidence_response"]["turns"]
    assert len(turns) == 2
    assert turns[0]["session_id"] == turns[1]["session_id"]
    assert res["evidence_request"]["headers"]["Authorization"] == "***"


def test_dialog_failures(fixture_server):
    r_route = run_qc_dialog_case(
        base_url=f"{fixture_server}/v1/chat",
        case_meta={"case_id": "DLG-ROUTE"},
        case_input={"turns": [{"turn_index": 1, "user_message": "WRONG_ROUTE", "expected": {"route": "rag"}}]},
    )
    assert r_route["verdict"] == "FAIL"
    assert r_route["error_code"] == "wrong_route"

    r_cit = run_qc_dialog_case(
        base_url=f"{fixture_server}/v1/chat",
        case_meta={"case_id": "DLG-CIT"},
        case_input={"turns": [{"turn_index": 1, "user_message": "WRONG_CIT", "expected": {"route": "rag", "source_ids": ["istqb-ctfl-v4-note"]}}]},
    )
    assert r_cit["verdict"] == "FAIL"
    assert r_cit["error_code"] == "wrong_citation"

    r_trace = run_qc_dialog_case(
        base_url=f"{fixture_server}/v1/chat",
        case_meta={"case_id": "DLG-TRACE"},
        case_input={"turns": [{"turn_index": 1, "user_message": "NO_TRACE", "expected": {"route": "rag", "require_trace_id": True}}]},
    )
    assert r_trace["verdict"] == "FAIL"
    assert r_trace["error_code"] == "missing_trace_id"


def test_web_two_turn_pass_and_artifacts(fixture_server, tmp_path):
    res = run_qc_web_case(
        base_url=f"{fixture_server}/chat",
        case_meta={"case_id": "WEB-PASS", "repeat_index": 1},
        case_input={
            "turns": [
                {"turn_index": 1, "user_message": "What is BVA?", "expected": {"route": "rag", "source_ids": ["istqb-ctfl-v4-note"]}},
                {"turn_index": 2, "user_message": "Follow up", "expected": {"route": "rag", "source_ids": ["istqb-ctfl-v4-note"]}},
            ]
        },
        artifact_root=tmp_path,
    )
    assert res["verdict"] == "PASS"
    assert len(res["evidence_response"]["turns"]) == 2
    assert len(res["artifacts"]["screenshots"]) == 2
    assert all(Path(p).exists() for p in res["artifacts"]["screenshots"])
    assert Path(res["artifacts"]["actions"]).exists()
    assert Path(res["artifacts"]["terminal"]).exists()
    assert res["artifacts"]["video"] and Path(res["artifacts"]["video"]).exists()


def test_web_failures(fixture_server, tmp_path):
    for msg, exp_verdict, exp_code in [
        ("WRONG_ROUTE", "FAIL", "wrong_route"),
        ("WRONG_CIT", "FAIL", "wrong_citation"),
        ("NO_TRACE", "FAIL", "missing_trace_id"),
        ("STREAM_ERR", "ERROR", "infra_error"),
    ]:
        res = run_qc_web_case(
            base_url=f"{fixture_server}/chat",
            case_meta={"case_id": f"WEB-{exp_code}", "repeat_index": 1},
            case_input={"turns": [{"turn_index": 1, "user_message": msg, "expected": {"route": "rag", "source_ids": ["istqb-ctfl-v4-note"], "require_trace_id": True}}]},
            artifact_root=tmp_path,
        )
        assert res["verdict"] == exp_verdict
        assert res["error_code"] == exp_code


def test_cli_fixture_all_entrypoint():
    assert cli_main(["--mode", "all", "--fixture"]) == 0
