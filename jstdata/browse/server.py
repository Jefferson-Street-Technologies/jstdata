"""Read-only local HTTP server for live Session previews."""

from __future__ import annotations

import hashlib
import html
import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlsplit

from ..client import JSTDataClient
from ..investigation.model import InvestigationError
from ..investigation.session import validate_session_id
from ..investigation.session_store import (
    list_sessions,
    session_exists,
    try_load_session,
)
from ..preview.data import (
    PreviewTarget,
    build_local_preview_model,
    resolve_preview_target,
)
from ..preview.render import render_html, render_session_sections

ProgressFn = Callable[[str], None]


def session_sections_html(resource_id: str, *, app_dir: Optional[Path] = None) -> str:
    """Backward-compatible entry point for the Session's shared preview fragment."""
    session = try_load_session(resource_id, app_dir=app_dir)
    return render_session_sections(session) if session is not None else ""


def default_port() -> int:
    return 8765


def _watched_paths(resource_id: str, *, app_dir: Optional[Path]) -> list[Path]:
    return resolve_preview_target(resource_id, app_dir=app_dir).paths(app_dir=app_dir)


def _aggregate_mtime(paths: list[Path]) -> float:
    return _path_state(paths)[1]


def _path_state(paths: list[Path]) -> tuple[str, float]:
    """Track replacements, removals and edits even when mtimes are non-monotonic."""
    entries = []
    latest = 0.0
    for path in paths:
        try:
            stat = path.stat()
        except FileNotFoundError:
            entries.append((str(path),))
        else:
            latest = max(latest, stat.st_mtime)
            entries.append((str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size))
    revision = hashlib.sha256(repr(entries).encode()).hexdigest()
    return revision, latest


def _selector(target: PreviewTarget, *, app_dir: Optional[Path]) -> str:
    sessions = list_sessions(app_dir=app_dir)
    if not sessions:
        return ""
    options = []
    if target.kind != "session":
        options.append('<option value="" disabled selected>Choose a Session</option>')
    for sid in sessions:
        selected = " selected" if target.kind == "session" and sid == target.id else ""
        options.append(
            f'<option value="{html.escape(sid)}"{selected}>{html.escape(sid)}</option>'
        )
    return (
        '<form method="get" action="/" style="max-width:1280px;margin:0 auto 24px">'
        '<label for="jst-session-selector">Session </label>'
        '<select id="jst-session-selector" name="session">'
        + "".join(options)
        + '</select> <button type="submit">Open</button></form>'
    )


def _poll_script(revision: str) -> str:
    return """
<script>
(function () {
  var rendered = %s;
  function tick() {
    fetch('/status' + location.search).then(function (r) {
      if (r.ok) return r.json();
    }).then(function (status) {
      if (status && status.revision !== rendered) location.reload();
    }).catch(function () {});
  }
  setInterval(tick, 2000);
  tick();
})();
</script>
""" % json.dumps(revision)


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
    """Serve the active/selected Session with a read-only local selector."""
    initial = resolve_preview_target(resource_id, app_dir=app_dir)
    cache: dict[PreviewTarget, tuple[str, str]] = {}
    render_lock = threading.Lock()

    def render(
        target: PreviewTarget, *, initial_render: bool = False
    ) -> tuple[str, str]:
        with render_lock:
            revision, _ = _path_state(target.paths(app_dir=app_dir))
            cached = cache.get(target)
            if cached is not None and cached[0] == revision:
                return cached
            model = build_local_preview_model(
                client,
                target,
                app_dir=app_dir,
                progress=progress if initial_render else None,
            )
            # Stamp what was seen before building: a concurrent edit must be
            # visible to the next poll even if it arrived during chart loading.
            result = revision, render_html(model)
            cache[target] = result
            return result

    if progress:
        progress("Building initial preview…")
    render(initial, initial_render=True)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:  # noqa: A003
            return

        def _send(self, content: str, content_type: str) -> None:
            body = content.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            request = urlsplit(self.path)
            if request.path not in ("/", "/index.html", "/preview", "/status"):
                self.send_error(404)
                return
            target = initial
            sessions = parse_qs(request.query).get("session")
            if sessions:
                sid = sessions[0]
                try:
                    validate_session_id(sid)
                except InvestigationError:
                    self.send_error(404, "Session not found")
                    return
                if request.path != "/status" and not session_exists(sid, app_dir=app_dir):
                    self.send_error(404, "Session not found")
                    return
                target = PreviewTarget("session", sid)
            try:
                if request.path == "/status":
                    revision, mtime = _path_state(target.paths(app_dir=app_dir))
                    payload = {
                        "id": target.id,
                        "revision": revision,
                        "mtime": mtime,
                        "rendering": render_lock.locked(),
                    }
                    self._send(json.dumps(payload), "application/json")
                    return

                revision, page = render(target)
                # Add the selector at the beginning of the main page and the
                # poller at the end; the shared static rendering stays intact.
                page = page.replace(
                    '<div class="page-shell">',
                    _selector(target, app_dir=app_dir) + '<div class="page-shell">',
                    1,
                )
                page = page.replace("</body>", _poll_script(revision) + "</body>", 1)
            except (InvestigationError, OSError) as exc:
                self.send_error(500, str(exc))
                return
            self._send(page, "text/html; charset=utf-8")

    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{server.server_port}/"
    try:
        if progress:
            progress(f"Serving {initial.id} at {url}")
        if open_browser:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        server.serve_forever()
    except KeyboardInterrupt:
        if progress:
            progress("Stopped.")
    finally:
        server.server_close()
