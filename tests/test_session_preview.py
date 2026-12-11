"""Static and live local preview use Session state rather than a legacy mirror."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from queue import Queue
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from jstdata.browse import server as browse
from jstdata.investigation.active import ActiveContext, active_path, save_active
from jstdata.investigation.analytical import AnalyticalConfig, ObservationCite
from jstdata.investigation.model import Query
from jstdata.investigation.project_store import create_project_with_investigation
from jstdata.investigation.session import Note
from jstdata.investigation.session_store import (
    create_session,
    edit_session,
    session_yaml_path,
)
from jstdata.preview import preview_investigation
from jstdata.preview.data import resolve_preview_target


def _seed(app_dir, sid, title):
    create_session(sid, title=title, app_dir=app_dir)

    def add(session):
        query = Query(
            id=1, name="Data to research", metric=["real-gdp"], in_report=False
        )
        session.queries[query.id] = query
        session.notes["n-1"] = Note(
            id="n-1",
            title="A view-only Note",
            view=AnalyticalConfig.from_query("view-one", query, kind="time_series"),
            citations=[ObservationCite(series=["series-a"], from_="2025-01-01")],
        )
        session.notes["n-2"] = Note(id="n-2", text="<script>alert(1)</script>")

    edit_session(sid, add, app_dir=app_dir)


def test_static_session_preview_renders_without_investigation_or_api(tmp_path):
    create_project_with_investigation(
        project_id="sample",
        title="Old project title",
        investigation_id="sample",
        app_dir=tmp_path,
    )
    assert resolve_preview_target("sample", app_dir=tmp_path).kind == "project"
    _seed(tmp_path, "sample", "Current Session title")
    save_active(
        ActiveContext("sample", session="sample", project="sample"), app_dir=tmp_path
    )
    path = preview_investigation(object(), app_dir=tmp_path, open_browser=False)
    html = path.read_text()
    assert path == tmp_path / "exports" / "preview" / "sample.html"
    assert "Current Session title" in html and "Old project title" not in html
    assert "A view-only Note" in html
    assert "Data to research" in html and "real-gdp" in html
    assert "Saved view" in html and "series-a · 2025-01-01 to …" in html
    assert (
        "jst-session-panel" in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    )
    assert "<script>alert(1)</script>" not in html


def test_live_selector_and_status_follow_selected_yaml_without_writes(
    tmp_path, monkeypatch
):
    _seed(tmp_path, "first", "First title")
    _seed(tmp_path, "second", "Second title")
    save_active(ActiveContext("first", session="first"), app_dir=tmp_path)
    active_before = active_path(app_dir=tmp_path).read_bytes()
    first_path = session_yaml_path("first", app_dir=tmp_path)
    first_before = first_path.read_bytes()
    servers = Queue()

    def start_server(address, handler):
        server = ThreadingHTTPServer(address, handler)
        servers.put(server)
        return server

    monkeypatch.setattr(browse, "ThreadingHTTPServer", start_server)

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(
            browse.browse_session,
            object(),
            port=0,
            open_browser=False,
            app_dir=tmp_path,
        )
        server = servers.get(timeout=5)
        base = f"http://127.0.0.1:{server.server_port}"

        def fetch(path):
            with urlopen(base + path, timeout=5) as response:
                return response.read().decode()

        try:
            page = fetch("/")
            assert "First title" in page and 'name="session"' in page
            assert '<option value="second">second</option>' in page
            assert "Second title" in fetch("/?session=second")
            status = json.loads(fetch("/status?session=second"))
            assert status["id"] == "second"
            assert status["revision"] in fetch("/?session=second")

            edit_session(
                "second",
                lambda s: setattr(s.notes["n-2"], "text", "Live update"),
                app_dir=tmp_path,
            )
            edited = session_yaml_path("second", app_dir=tmp_path)
            os.utime(edited, (1, 1))  # replacing a file can lower its mtime
            assert (
                json.loads(fetch("/status?session=second"))["revision"]
                != status["revision"]
            )
            assert "Live update" in fetch("/?session=second")
            assert "Live update" not in fetch("/")

            with pytest.raises(HTTPError) as error:
                fetch("/?session=../not-a-session")
            assert error.value.code == 404
        finally:
            server.shutdown()
        future.result(timeout=5)

    assert active_path(app_dir=tmp_path).read_bytes() == active_before
    assert first_path.read_bytes() == first_before
    assert not (tmp_path / "exports").exists()
