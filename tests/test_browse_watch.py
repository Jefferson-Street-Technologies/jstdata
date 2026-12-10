"""Milestone 7 thin: browse server watches Session YAML mtimes."""

from __future__ import annotations

from pathlib import Path

from jstdata.browse.server import _aggregate_mtime, _watched_paths
from jstdata.investigation import create_investigation, save_session, load_session
from jstdata.investigation.session import Note


def test_watched_paths_include_session_yaml(tmp_path: Path):
    create_investigation(
        "browse-demo",
        title="Browse demo",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    paths = _watched_paths("browse-demo", app_dir=tmp_path)
    assert any(p.name == "session.yaml" for p in paths)
    before = _aggregate_mtime(paths)
    session = load_session("browse-demo", app_dir=tmp_path)
    session.notes["n-1"] = Note(id="n-1", text="live update")
    save_session(session, app_dir=tmp_path)
    after = _aggregate_mtime(paths)
    assert after >= before
