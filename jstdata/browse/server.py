"""Read-only local HTTP server that re-renders Session preview on change."""

from __future__ import annotations

import html
import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

from ..client import JSTDataClient
from ..investigation.session_store import (
    session_exists,
    session_yaml_path,
    try_load_session,
)
from ..investigation.store import investigation_path, investigations_dir
from ..preview import preview_investigation

ProgressFn = Callable[[str], None]

_POLL_SNIPPET = """
<script>
(function () {
  var last = null;
  function tick() {
    fetch('/status').then(function (r) { return r.json(); }).then(function (s) {
      if (last !== null && s.mtime !== last) {
        location.reload();
      }
      last = s.mtime;
    }).catch(function () {});
  }
  setInterval(tick, 2000);
  tick();
})();
</script>
"""

_SESSION_PANEL_CSS = """
<style>
#jst-session-panel {
  margin: 1.5rem 1rem 3rem;
  padding: 1rem 1.25rem;
  border: 1px solid #333;
  background: #111;
  color: #e5e5e5;
  font-family: ui-sans-serif, system-ui, sans-serif;
  font-size: 14px;
  line-height: 1.45;
}
#jst-session-panel h2 {
  margin: 0 0 0.5rem;
  font-size: 1.1rem;
  color: #4ade80;
}
#jst-session-panel h3 {
  margin: 1rem 0 0.35rem;
  font-size: 0.95rem;
  color: #a3a3a3;
}
#jst-session-panel ul { margin: 0.25rem 0 0; padding-left: 1.2rem; }
#jst-session-panel li { margin: 0.15rem 0; }
#jst-session-panel .muted { color: #737373; }
#jst-session-panel .pin { color: #86efac; }
</style>
"""


def session_sections_html(
    resource_id: str, *, app_dir: Optional[Path] = None
) -> str:
    """HTML fragment: Session title, queries, analytical configs, notes+pins."""
    session = try_load_session(resource_id, app_dir=app_dir)
    if session is None:
        return (
            _SESSION_PANEL_CSS
            + '<aside id="jst-session-panel">'
            "<h2>Session</h2>"
            f'<p class="muted">No session.yaml for {html.escape(resource_id)} '
            "(showing chart HTML only).</p>"
            "</aside>"
        )
    title = html.escape(session.title or session.id)
    sid = html.escape(session.id)
    bits: list[str] = [
        _SESSION_PANEL_CSS,
        '<aside id="jst-session-panel">',
        f"<h2>{title}</h2>",
        f'<p class="muted">Session <code>{sid}</code> · workspace is vestigial '
        "staging; Research uses named queries.</p>",
        "<h3>Queries</h3>",
        "<ul>",
    ]
    if not session.queries:
        bits.append('<li class="muted">(none)</li>')
    else:
        for qid in sorted(session.queries):
            q = session.queries[qid]
            name = html.escape(q.name or f"Query {qid}")
            flag = "saved" if q.in_report else "draft"
            n_m = len(q.metric or [])
            n_e = len(q.entity or [])
            bits.append(
                f"<li><strong>{name}</strong> "
                f"<span class='muted'>(#{qid}, {flag}, "
                f"{n_m} metric / {n_e} entity)</span></li>"
            )
    bits.append("</ul><h3>Analytical configs</h3><ul>")
    if not session.analytical_configs:
        bits.append('<li class="muted">(none)</li>')
    else:
        for cid in sorted(session.analytical_configs):
            cfg = session.analytical_configs[cid]
            label = html.escape(cfg.display_label(session.queries.get(cfg.query_id)))
            bits.append(
                f"<li><code>{html.escape(cid)}</code> · {label} · "
                f"query #{cfg.query_id}</li>"
            )
    bits.append("</ul><h3>Notes</h3><ul>")
    if not session.notes:
        bits.append('<li class="muted">(none)</li>')
    else:
        for nid in sorted(session.notes):
            note = session.notes[nid]
            ntitle = html.escape(note.title or note.id)
            pin = (note.analytical_config_id or "").strip()
            pin_html = (
                f" <span class='pin'>pin:{html.escape(pin)}</span>" if pin else ""
            )
            preview = html.escape((note.text or "").strip().replace("\n", " ")[:80])
            bits.append(f"<li><strong>{ntitle}</strong>{pin_html} — {preview}</li>")
    bits.append("</ul></aside>")
    return "\n".join(bits)


def default_port() -> int:
    return 8765


def _watched_paths(resource_id: str, *, app_dir: Optional[Path]) -> list[Path]:
    paths: list[Path] = []
    if session_exists(resource_id, app_dir=app_dir):
        paths.append(session_yaml_path(resource_id, app_dir=app_dir))
    root = None
    if app_dir is not None:
        # investigations live under app_dir/investigations when custom.
        candidate = Path(app_dir) / "investigations"
        root = candidate if candidate.is_dir() else investigations_dir()
    inv = investigation_path(resource_id, root=root)
    if inv.is_file():
        paths.append(inv)
    return paths


def _aggregate_mtime(paths: list[Path]) -> float:
    best = 0.0
    for path in paths:
        try:
            if path.is_file():
                best = max(best, path.stat().st_mtime)
        except OSError:
            continue
    return best


def browse_session(
    client: JSTDataClient,
    resource_id: Optional[str] = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    app_dir: Optional[Path] = None,
    progress: Optional[ProgressFn] = None,
) -> None:
    """Serve a live-updating preview for one Session / investigation / project.

    Blocks until interrupted. Read-only with respect to research mutations.
    """
    if progress:
        progress("Building initial preview…")

    html_path = preview_investigation(
        client,
        resource_id,
        open_browser=False,
        progress=progress,
        app_dir=app_dir,
    )
    # Resolve the id that was written (preview may pick active/latest).
    resolved_id = html_path.stem
    state = {
        "html_path": html_path,
        "resolved_id": resolved_id,
        "mtime": _aggregate_mtime(
            _watched_paths(resolved_id, app_dir=app_dir)
        ),
        "lock": threading.Lock(),
        "rendering": False,
    }

    def ensure_fresh() -> Path:
        with state["lock"]:
            paths = _watched_paths(state["resolved_id"], app_dir=app_dir)
            mtime = _aggregate_mtime(paths)
            if mtime > state["mtime"] and not state["rendering"]:
                state["rendering"] = True
            else:
                return Path(state["html_path"])
        try:
            path = preview_investigation(
                client,
                state["resolved_id"],
                open_browser=False,
                app_dir=app_dir,
            )
            with state["lock"]:
                state["html_path"] = path
                state["mtime"] = _aggregate_mtime(
                    _watched_paths(state["resolved_id"], app_dir=app_dir)
                )
                return path
        finally:
            with state["lock"]:
                state["rendering"] = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:  # noqa: A003
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/status"):
                paths = _watched_paths(state["resolved_id"], app_dir=app_dir)
                payload = {
                    "id": state["resolved_id"],
                    "mtime": _aggregate_mtime(paths),
                    "rendering": state["rendering"],
                }
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path not in ("/", "/index.html", "/preview"):
                self.send_error(404)
                return

            path = ensure_fresh()
            try:
                page = path.read_text(encoding="utf-8")
            except OSError as exc:
                self.send_error(500, str(exc))
                return
            panel = session_sections_html(
                state["resolved_id"], app_dir=app_dir
            )
            inject = panel + _POLL_SNIPPET
            if "</body>" in page:
                page = page.replace("</body>", inject + "</body>", 1)
            else:
                page = page + inject
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    if progress:
        progress(f"Serving {state['resolved_id']} at {url}")
    if open_browser:
        # Brief delay so the server accepts the first connection.
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        if progress:
            progress("Stopped.")
    finally:
        server.server_close()
