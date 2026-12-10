"""Milestone 5 thin: note ops + one-level Session undo."""

from __future__ import annotations

from pathlib import Path

from jstdata.investigation import create_investigation, load_session
from jstdata.ops.session_ops import note_add, note_edit, session_undo


def test_note_add_edit_and_undo(tmp_path: Path):
    create_investigation(
        "undo-demo",
        title="Undo demo",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    add = note_add(
        title="First",
        text="alpha",
        series=["s1"],
        from_="2020-01-01",
        investigation="undo-demo",
        app_dir=tmp_path,
    )
    assert add.status == "success"
    note_id = add.data["note_id"]
    session = load_session("undo-demo", app_dir=tmp_path)
    assert note_id in session.notes
    assert session.notes[note_id].series == ["s1"]

    edit = note_edit(
        note_id,
        title="Second",
        text="beta",
        series=["s2"],
        investigation="undo-demo",
        app_dir=tmp_path,
    )
    assert edit.status == "success"
    session = load_session("undo-demo", app_dir=tmp_path)
    assert session.notes[note_id].text == "beta"
    assert session.notes[note_id].series == ["s2"]

    undo = session_undo(investigation="undo-demo", app_dir=tmp_path)
    assert undo.status == "success"
    session = load_session("undo-demo", app_dir=tmp_path)
    assert session.notes[note_id].text == "alpha"
    assert session.notes[note_id].series == ["s1"]
