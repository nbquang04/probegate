# ProbeGate QC Functional Eval

Standalone functional QA evaluation suite for **QC Chat Assistant**, supporting:

- **Dialog Mode (`dialog`):** Multi-turn HTTP JSON evaluation against `POST /v1/chat`, preserving `session_id` across turns and verifying `route`, `citations`, and `trace_id`.
- **Web Mode (`web`):** Scripted Playwright evaluation against `/chat`, verifying rendered answers, citation link opening, NDJSON terminal events on `POST /v1/chat/stream`, and saving `video.webm`, screenshots, `actions.json`, and `terminal.json`.
- **Loopback Safety & Redaction:** Target URLs are restricted to explicit loopback hosts (`127.0.0.1`, `localhost`, `::1`) or hosts listed in `QC_EVAL_ALLOWLIST`; secret values and bearer headers are redacted in outputs.

## Installation

```bash
pip install -e .[dev]
playwright install chromium
```

## Quick Start (Offline Fixtures)

Run both Dialog and Web functional fixtures end-to-end via the CLI entrypoint:

```bash
python -m probegate_qc_eval.cli --mode all --fixture
```

Or run Dialog-only / Web-only against a configured loopback QC Chat Assistant target:

```bash
python -m probegate_qc_eval.cli --mode dialog --base-url http://127.0.0.1:8000/v1/chat --cases fixtures/qc_functional_cases.json
python -m probegate_qc_eval.cli --mode web --base-url http://127.0.0.1:8000/chat --cases fixtures/qc_functional_cases.json --artifact-dir artifacts
```

## Running Tests

```bash
pytest -v
```

## License

MIT — see [LICENSE](LICENSE).
