"""Compatibility migration and transactional edits of Session YAML."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
import yaml

from jstdata.investigation.model import InvestigationError
from jstdata.investigation.session import Session
from jstdata.investigation.session_store import (
    create_session,
    edit_session,
    load_session,
    load_session_snapshot,
    restore_session_from_backup,
    session_backup_path,
    session_revision,
    session_yaml_path,
)


def _legacy_data():
    return {
        "schema_version": 2,
        "session": {"id": "sample", "title": "Sample"},
        "workspace": {
            "id": 0,
            "metric": ["legacy-m"],
            "entity": ["legacy-e"],
            "series": ["legacy-s"],
            "taxonomy": "country",
            "start_date": "2022-01-01",
            "sort_by": "value",
            "as_of": "2024-01-01",
            "tail": 8,
        },
        "queries": [
            {
                "id": 7,
                "name": "Existing query",
                "metric": ["m"],
                "entity": ["e"],
                "remarks": [
                    {"text": "old text", "series": ["old-s"]},
                    {
                        "text": "still to import",
                        "series": ["new-s"],
                        "to": "2024-03-01",
                    },
                ],
            }
        ],
        "notes": [
            {
                "id": "q7-r1",
                "source": "remark",
                "query_id": 7,
                "text": "Edited note",
                "analytical_config_id": "pinned",
                "series": ["edited-s"],
                "citations": [{"entity": "edited-e", "from": "2023-01-01"}],
            },
            {"id": "another", "analytical_config_id": "pinned"},
            {"id": "orphan-view", "text": "Unrelated note keeps its ID"},
        ],
        "analytical_configs": [
            {"id": "pinned", "kind": "time_series", "query_id": 7, "metric": ["m"]},
            {
                "id": "orphan-view",
                "kind": "cross_section",
                "query_id": 7,
                "name": "Comparison",
            },
        ],
        "investigation": {
            "title": "Story",
            "blocks": [
                {"type": "view", "ref": "orphan-view"},
                {"type": "note", "ref": "q7-r1"},
            ],
        },
        "actions": [
            {"id": 0, "type": "home"},
            {"id": 4, "type": "table", "parent_id": 0, "args": {"config_id": "pinned"}},
        ],
    }


def test_legacy_state_migrates_without_merging_or_losing_refs(tmp_path):
    create_session("sample", app_dir=tmp_path)
    path = session_yaml_path("sample", app_dir=tmp_path)
    path.write_text(yaml.safe_dump(_legacy_data()))
    original = path.read_bytes()

    session = load_session("sample", app_dir=tmp_path)
    assert path.read_bytes() == original  # a read never writes back the migration
    note = session.notes["q7-r1"]
    assert note.text == "Edited note"
    assert note.view.id == "pinned" and note.view.query_id == 7
    assert note.view == session.notes["another"].view
    assert note.view is not session.notes["another"].view
    assert note.observation_cites()[0].series == ["edited-s"]
    assert note.observation_cites()[1].entity == "edited-e"
    assert session.notes["q7-r2"].observation_cites()[0].to == "2024-03-01"
    assert session.notes["orphan-view"].text.startswith("Unrelated")
    assert session.notes["orphan-view-2"].view.id == "orphan-view"
    assert session.investigation.blocks[0].ref == "orphan-view"
    assert session.to_investigation().actions[4].args["config_id"] == "pinned"
    assert session.queries[7].metric == ["m"]

    def adjust(s):
        s.notes["q7-r1"].view.metric.clear()
        del s.notes["q7-r2"]

    edit_session("sample", adjust, app_dir=tmp_path)
    durable = yaml.safe_load(path.read_text())
    assert "workspace" not in durable and "analytical_configs" not in durable
    assert durable["legacy"]["workspace"]["start_date"] == "2022-01-01"
    assert durable["legacy"]["workspace"]["series"] == ["legacy-s"]
    assert durable["legacy"]["workspace"]["taxonomy"] == "country"
    inline = next(n for n in durable["notes"] if n["id"] == "orphan-view-2")
    assert "text" not in inline and "analytical_config_id" not in inline
    loaded = load_session("sample", app_dir=tmp_path)
    assert (
        "q7-r2" not in loaded.notes
    )  # don't undo deletion by reimporting on every load
    assert loaded.notes["q7-r1"].view.metric == []
    assert loaded.notes["another"].view.metric == ["m"]
    assert loaded.to_investigation().workspace.taxonomy == "country"
    assert Session.from_dict(loaded.to_dict()).to_dict() == loaded.to_dict()


def test_clearing_inline_view_does_not_restore_it_from_compatibility_projection(
    tmp_path,
):
    create_session("sample", app_dir=tmp_path)
    path = session_yaml_path("sample", app_dir=tmp_path)
    path.write_text(yaml.safe_dump(_legacy_data()))
    edit_session(
        "sample",
        lambda s: setattr(s.notes["q7-r1"], "view", None),
        app_dir=tmp_path,
    )
    session = load_session("sample", app_dir=tmp_path)
    assert session.notes["q7-r1"].view is None
    assert session.notes["q7-r1"].analytical_config_id is None
    assert session.notes["another"].view.id == "pinned"


def test_edit_session_serializes_writers_and_skips_failed_or_noop_edits(tmp_path):
    create_session("sample", app_dir=tmp_path)
    entered, finish = Event(), Event()

    def first(session):
        entered.set()
        assert finish.wait(timeout=5)
        session.title = "Renamed"
        return "first-result"

    def second(session):
        assert session.title == "Renamed"
        session.description = "Second edit"
        return "second-result"

    with ThreadPoolExecutor(2) as pool:
        one = pool.submit(edit_session, "sample", first, app_dir=tmp_path)
        assert entered.wait(timeout=5)
        two = pool.submit(edit_session, "sample", second, app_dir=tmp_path)
        finish.set()
        assert one.result(timeout=5) == "first-result"
        assert two.result(timeout=5) == "second-result"

    path = session_yaml_path("sample", app_dir=tmp_path)
    backup = session_backup_path("sample", app_dir=tmp_path)
    before = path.read_bytes(), path.stat().st_ino, backup.read_bytes()
    assert (
        edit_session("sample", lambda s: s.description, app_dir=tmp_path)
        == "Second edit"
    )

    def fail(session):
        session.title = "Uncommitted"
        raise RuntimeError("callback failed")

    with pytest.raises(RuntimeError, match="callback failed"):
        edit_session("sample", fail, app_dir=tmp_path)
    assert (path.read_bytes(), path.stat().st_ino, backup.read_bytes()) == before


def test_guarded_undo_and_corrupt_recovery_preserve_good_backup(tmp_path):
    create_session("sample", title="First", app_dir=tmp_path)
    original, stale = load_session_snapshot("sample", app_dir=tmp_path)
    assert original.title == "First"

    def edit(session):
        session.title = "Second"
        session.query_sequence = 42
        session.note_sequence = 13

    result, revision = edit_session(
        "sample", edit, app_dir=tmp_path, with_revision=True
    )
    assert result is None and revision != stale
    assert revision == session_revision("sample", app_dir=tmp_path)
    assert edit_session(
        "sample", lambda current: current.title, app_dir=tmp_path, with_revision=True
    ) == ("Second", revision)
    with pytest.raises(InvestigationError, match="changed"):
        restore_session_from_backup("sample", app_dir=tmp_path, expected_current=stale)
    with pytest.raises(InvestigationError, match="not damaged"):
        restore_session_from_backup("sample", app_dir=tmp_path, recovery_only=True)
    restored = restore_session_from_backup(
        "sample", app_dir=tmp_path, expected_current=revision
    )
    assert (restored.title, restored.query_sequence, restored.note_sequence) == (
        "First",
        42,
        13,
    )

    path = session_yaml_path("sample", app_dir=tmp_path)
    backup = session_backup_path("sample", app_dir=tmp_path)
    good = backup.read_bytes()
    path.write_bytes(b"\xff")
    assert (
        restore_session_from_backup(
            "sample", app_dir=tmp_path, recovery_only=True
        ).title
        == "Second"
    )
    assert backup.read_bytes() == good
