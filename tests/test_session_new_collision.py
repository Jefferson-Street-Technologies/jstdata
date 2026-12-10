"""jst new must not collide with a legacy project lacking matching inv YAML."""

from __future__ import annotations

from pathlib import Path

from jstdata.investigation import create_investigation, load_session
from jstdata.investigation.active import load_active
from jstdata.investigation.api import persist_investigation
from jstdata.investigation.project_store import (
    create_project_with_investigation,
    project_exists,
)
from jstdata.investigation.session_store import allocate_session_id, session_exists


def test_allocate_session_id_skips_existing_project(tmp_path: Path):
    create_project_with_investigation(
        project_id="untitled",
        title="Legacy Untitled",
        investigation_id="inv-legacy",
        investigation_title="Legacy tab",
        app_dir=tmp_path,
    )
    assert project_exists("untitled", app_dir=tmp_path)
    sid = allocate_session_id(preferred="untitled", app_dir=tmp_path)
    assert sid == "untitled-2"
    assert not project_exists(sid, app_dir=tmp_path)


def test_create_investigation_untitled_avoids_legacy_project(tmp_path: Path):
    create_project_with_investigation(
        project_id="untitled",
        title="Legacy Untitled",
        investigation_id="inv-legacy",
        investigation_title="Legacy tab",
        app_dir=tmp_path,
    )
    inv = create_investigation(
        title="Untitled",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    assert inv.id != "untitled"
    assert session_exists(inv.id, app_dir=tmp_path)
    active = load_active(app_dir=tmp_path)
    assert active.session == inv.id
    assert active.investigation == inv.id
    session = load_session(inv.id, app_dir=tmp_path)
    assert session.title == "Untitled"
    # Host-facing persist goes to session SoT.
    persist_investigation(inv, app_dir=tmp_path)
    assert (tmp_path / "sessions" / inv.id / "session.yaml").is_file()
