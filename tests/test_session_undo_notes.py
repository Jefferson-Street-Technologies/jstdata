"""Shared Note operations and one-level Session undo."""

from __future__ import annotations

from pathlib import Path

from jstdata.investigation.session_store import create_session, load_session
from jstdata.ops.session_commands import execute


def test_note_add_edit_and_undo(tmp_path: Path):
    create_session("undo-demo", title="Undo demo", app_dir=tmp_path)
    target = {"session_id": "undo-demo", "app_dir": tmp_path}
    add = execute(
        "note.add",
        {"title": "First", "text": "alpha", "series": ["s1"], "from": "2020-01-01"},
        **target,
    )
    assert add.status == "success"
    note_id = add.data["note_id"]
    session = load_session("undo-demo", app_dir=tmp_path)
    assert note_id in session.notes
    assert session.notes[note_id].series == ["s1"]

    edit = execute(
        "note.edit",
        {"note_id": note_id, "title": "Second", "text": "beta", "series": ["s2"]},
        **target,
    )
    assert edit.status == "success"
    session = load_session("undo-demo", app_dir=tmp_path)
    assert session.notes[note_id].text == "beta"
    assert session.notes[note_id].series == ["s2"]

    undo = execute("session.undo", {"revision": edit.data["revision"]}, **target)
    assert undo.status == "success"
    session = load_session("undo-demo", app_dir=tmp_path)
    assert session.notes[note_id].text == "alpha"
    assert session.notes[note_id].series == ["s1"]
