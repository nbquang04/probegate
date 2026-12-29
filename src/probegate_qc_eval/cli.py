"""CLI entrypoint for running functional Dialog and Playwright Web QC evaluations."""

from __future__ import annotations

import argparse
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from probegate_qc_eval.dialog_eval import run_qc_dialog_case
from probegate_qc_eval.web_eval import run_qc_web_case

_FIXTURE_HTML = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>QC Chat Fixture</title></head>
<body>
  <main id="turns"></main>
  <form class="composer" aria-busy="false">
    <textarea name="message"></textarea>
    <button type="submit">Send</button>
  </form>
  <script>
    let sessionId = null;
    const form = document.querySelector('form.composer');
    const ta = form.querySelector('textarea');
    const turns = document.getElementById('turns');
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const msg = ta.value;
      form.setAttribute('aria-busy', 'true');
      const art = document.createElement('article');
      art.className = 'turn';
      turns.appendChild(art);
      try {
        const res = await fetch('/v1/chat/stream', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({message: msg, session_id: sessionId})
        });
        const text = await res.text();
        const lines = text.trim().split('\\n').filter(Boolean).map(l => JSON.parse(l));
        const done = lines.find(e => e.type === 'done');
        const err = lines.find(e => e.type === 'error');
        if (done && done.response) {
          sessionId = done.response.session_id || sessionId;
          const ans = document.createElement('div');
          ans.className = 'answer';
          ans.textContent = done.response.answer || '';
          art.appendChild(ans);
          const cits = document.createElement('div');
          cits.className = 'citations';
          for (const c of (done.response.citations || [])) {
            const a = document.createElement('a');
            a.href = c.url;
            a.textContent = c.title || c.source_id;
            cits.appendChild(a);
          }
          art.appendChild(cits);
        } else {
          const er = document.createElement('div');
          er.className = 'request-error';
          er.textContent = err ? err.error.message : 'Stream failed';
          art.appendChild(er);
        }
      } finally {
        form.setAttribute('aria-busy', 'false');
      }
    });
  </script>
</body>
</html>
"""


def start_fixture_server() -> ThreadingHTTPServer:
    """Start an isolated loopback HTTP fixture server for /v1/chat, /chat, and /v1/chat/stream."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            if self.path.startswith("/chat"):
                body = _FIXTURE_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith("/source/bva"):
                body = b"<html><body><h1>ISTQB Boundary Value Analysis</h1></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            msg = req.get("message", "")
            sid = req.get("session_id") or "11111111-1111-4111-8111-111111111111"

            def _ok_resp() -> dict:
                return {
                    "session_id": sid,
                    "answer": f"Grounded reply for: {msg}",
                    "citations": [{"source_id": "istqb-ctfl-v4-note", "title": "ISTQB CTFL v4.0.1", "url": "/source/bva", "locator": "§4.2.2", "revision": "4.0.1", "kind": "corpus"}],
                    "route": "rag",
                    "trace_id": "tr-ok-123",
                }

            if self.path == "/v1/chat":
                if "WRONG_ROUTE" in msg:
                    payload = {"session_id": sid, "answer": "Out of scope.", "citations": [], "route": "refuse", "trace_id": "tr-2"}
                elif "WRONG_CIT" in msg:
                    payload = {"session_id": sid, "answer": "BVA.", "citations": [{"source_id": "wrong-source", "url": "/source/bva"}], "route": "rag", "trace_id": "tr-3"}
                elif "NO_TRACE" in msg:
                    payload = {"session_id": sid, "answer": "BVA.", "citations": [{"source_id": "istqb-ctfl-v4-note", "url": "/source/bva"}], "route": "rag", "trace_id": ""}
                else:
                    payload = _ok_resp()
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if self.path == "/v1/chat/stream":
                if "STREAM_ERR" in msg:
                    events = [{"type": "error", "status": 503, "error": {"code": "SERVICE_UNAVAILABLE", "message": "Stream aborted"}, "trace_id": "tr-err"}]
                elif "WRONG_ROUTE" in msg:
                    events = [{"type": "done", "response": {"session_id": sid, "answer": "Out of scope.", "citations": [], "route": "refuse", "trace_id": "tr-2"}}]
                elif "WRONG_CIT" in msg:
                    events = [{"type": "done", "response": {"session_id": sid, "answer": "BVA.", "citations": [{"source_id": "wrong-source", "title": "Wrong", "url": "/source/bva"}], "route": "rag", "trace_id": "tr-3"}}]
                elif "NO_TRACE" in msg:
                    events = [{"type": "done", "response": {"session_id": sid, "answer": "BVA.", "citations": [{"source_id": "istqb-ctfl-v4-note", "title": "ISTQB", "url": "/source/bva"}], "route": "rag", "trace_id": ""}}]
                else:
                    events = [{"type": "delta", "text": "BVA "}, {"type": "done", "response": _ok_resp()}]
                ndjson = ("\n".join(json.dumps(e) for e in events) + "\n").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Content-Length", str(len(ndjson)))
                self.end_headers()
                self.wfile.write(ndjson)
                return

            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main(argv: list[str] | None = None) -> int:
    """Run functional Dialog and/or Playwright Web evaluations."""
    parser = argparse.ArgumentParser(description="ProbeGate QC Functional Eval CLI")
    parser.add_argument("--mode", choices=["dialog", "web", "all"], default="all")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--cases", default=str(Path(__file__).resolve().parents[2] / "fixtures" / "qc_functional_cases.json"))
    parser.add_argument("--artifact-dir", default="")
    parser.add_argument("--fixture", action="store_true")
    args = parser.parse_args(argv)

    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    srv = start_fixture_server() if args.fixture else None
    tmp_ctx = tempfile.TemporaryDirectory() if not args.artifact_dir else None
    art_root = Path(args.artifact_dir) if args.artifact_dir else Path(tmp_ctx.name)
    results = []
    try:
        dialog_url = f"http://127.0.0.1:{srv.server_port}/v1/chat" if srv else args.base_url
        web_url = f"http://127.0.0.1:{srv.server_port}/chat" if srv else args.base_url
        for c in cases:
            if args.mode in {"dialog", "all"}:
                results.append(("dialog", c["case_id"], run_qc_dialog_case(base_url=dialog_url, case_meta={"case_id": c["case_id"], "repeat_index": 1}, case_input=c)))
            if args.mode in {"web", "all"}:
                results.append(("web", c["case_id"], run_qc_web_case(base_url=web_url, case_meta={"case_id": c["case_id"], "repeat_index": 1}, case_input=c, artifact_root=art_root)))
        summary = [{"mode": m, "case_id": cid, "verdict": r["verdict"], "error_code": r["error_code"]} for m, cid, r in results]
        print(json.dumps(summary, indent=2))
        return 0 if all(r["verdict"] == "PASS" for _, _, r in results) else 1
    finally:
        if srv:
            srv.shutdown()
        if tmp_ctx:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
