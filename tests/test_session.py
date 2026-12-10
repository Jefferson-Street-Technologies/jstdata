"""Session foundation: schema, persistence, migration, recovery."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from jstdata.investigation import (
    Investigation,
    QueryRemark,
    Session,
    create_investigation,
    create_project_with_investigation,
    create_session,
    ensure_bootstrap,
    list_sessions,
    load_session,
    migrate_projects_to_sessions,
    open_investigation,
    persist_investigation,
    restore_session_from_backup,
    save_session,
    session_exists,
    session_yaml_path,
)
from jstdata.investigation.model import Query
from jstdata.investigation.session_store import session_backup_path


def test_session_round_trip(tmp_path: Path):
    session = create_session(
        "aerospace",
        title="Aerospace research",
        description="cash generation",
        app_dir=tmp_path,
    )
    assert session.id == "aerospace"
    assert session.investigation.blocks == []
    assert session.notes == {}
    assert session_yaml_path("aerospace", app_dir=tmp_path).is_file()

    loaded = load_session("aerospace", app_dir=tmp_path)
    assert loaded.title == "Aerospace research"
    assert loaded.description == "cash generation"
    assert loaded.schema_version == 2
    data = yaml.safe_load(
        session_yaml_path("aerospace", app_dir=tmp_path).read_text()
    )
    assert data["schema_version"] == 2
    assert data["session"]["id"] == "aerospace"
    assert data["notes"] == []
    assert data["investigation"]["blocks"] == []
    assert "actions" in data


def test_create_session_does_not_discard_another(tmp_path: Path):
    create_session("one", title="One", app_dir=tmp_path)
    create_session("two", title="Two", app_dir=tmp_path)
    assert set(list_sessions(app_dir=tmp_path)) == {"one", "two"}
    assert load_session("one", app_dir=tmp_path).title == "One"


def test_session_reopen_restores_queries_and_notes(tmp_path: Path):
    inv = create_investigation(
        "housing",
        title="Housing",
        notes="slowdown",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    inv.add_query(metric=["gdp"], entity=["united-states"], name="US GDP")
    inv.queries[1].remarks = [
        QueryRemark(text="soft landing?", name="Thesis")
    ]
    persist_investigation(inv, app_dir=tmp_path)

    session = load_session("housing", app_dir=tmp_path)
    assert 1 in session.queries
    assert session.queries[1].name == "US GDP"
    # Remarks retained on query and copied into Notes.
    assert session.queries[1].remarks
    assert any(n.source == "remark" for n in session.notes.values())

    reopened = open_investigation("housing", app_dir=tmp_path)
    assert reopened.queries[1].metric == ["gdp"]


def test_migrate_multi_tab_project_to_separate_sessions(tmp_path: Path):
    create_project_with_investigation(
        project_id="ftai-aviation",
        title="FTAI Aviation",
        investigation_id="fundamentals",
        investigation_title="Fundamentals",
        app_dir=tmp_path,
    )
    from jstdata.investigation import add_investigation_to_project

    peers = add_investigation_to_project(
        "ftai-aviation",
        investigation_id="peers",
        title="Peers",
        app_dir=tmp_path,
    )
    peers.add_query(metric=["revenue"], entity=["ftai"], name="Revenue")
    from jstdata.investigation.project_store import save_project_investigation

    save_project_investigation("ftai-aviation", peers, app_dir=tmp_path)

    created = migrate_projects_to_sessions(app_dir=tmp_path)
    assert "fundamentals" in created or session_exists(
        "fundamentals", app_dir=tmp_path
    )
    assert session_exists("peers", app_dir=tmp_path) or any(
        sid.endswith("peers") or "peers" in sid
        for sid in list_sessions(app_dir=tmp_path)
    )

    # Idempotent
    again = migrate_projects_to_sessions(app_dir=tmp_path)
    assert again == []

    fund = load_session("fundamentals", app_dir=tmp_path)
    assert fund.migrated_from == {
        "project": "ftai-aviation",
        "investigation": "fundamentals",
    }


def test_backup_and_restore(tmp_path: Path):
    session = create_session("recover-me", title="Original", app_dir=tmp_path)
    session.title = "Updated"
    save_session(session, app_dir=tmp_path)
    assert session_backup_path("recover-me", app_dir=tmp_path).is_file()

    primary = session_yaml_path("recover-me", app_dir=tmp_path)
    primary.write_text("not: valid: yaml: [[[", encoding="utf-8")

    with pytest.raises(Exception):
        load_session("recover-me", app_dir=tmp_path)

    restored = restore_session_from_backup("recover-me", app_dir=tmp_path)
    assert restored.title in {"Original", "Updated"}
    assert load_session("recover-me", app_dir=tmp_path).id == "recover-me"


def test_ensure_bootstrap_installs_sessions(tmp_path: Path):
    ensure_bootstrap(app_dir=tmp_path)
    assert session_exists("tutorial", app_dir=tmp_path)
    assert session_exists("plain-bagel", app_dir=tmp_path)


def test_adapter_round_trip_preserves_actions(tmp_path: Path):
    inv = Investigation.new("demo", title="Demo")
    inv.add_action("table", parent_id=0, args={"sort_by": "value"})
    session = Session.from_investigation(inv)
    save_session(session, app_dir=tmp_path)
    loaded = load_session("demo", app_dir=tmp_path).to_investigation()
    assert 1 in loaded.actions
    assert loaded.actions[1].type == "table"


def test_interrupted_write_leaves_backup(tmp_path: Path):
    create_session("safe", title="Safe", app_dir=tmp_path)
    session = load_session("safe", app_dir=tmp_path)
    session.title = "Safer"
    save_session(session, app_dir=tmp_path)
    bak = session_backup_path("safe", app_dir=tmp_path)
    assert bak.is_file()
    bak_data = yaml.safe_load(bak.read_text(encoding="utf-8"))
    assert bak_data["session"]["id"] == "safe"
