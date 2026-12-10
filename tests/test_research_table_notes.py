"""Thin Milestone 4: research table tab + Session notes."""

from __future__ import annotations

from pathlib import Path

from jstdata.investigation import create_investigation, load_session
from jstdata.investigation.session import Note
from jstdata.investigation.session_store import save_session
from jstdata.investigation.shell.tabs import ShellTabState


def test_research_table_is_default_landing():
    state = ShellTabState()
    state.ensure_research_overview()
    table = state.ensure_research_table()
    assert table.kind == "table"
    assert state.active_id("research") == "research-table"
    order, labels, active = state.pane_order_labels() if False else (
        [t.id for t in state.list_minors("research")],
        {t.id: t.label for t in state.list_minors("research")},
        state.active_id("research"),
    )
    assert "research-table" in order
    assert labels["research-table"] == "Table"
    assert active == "research-table"


def test_session_note_round_trip(tmp_path: Path):
    create_investigation(
        "note-demo",
        title="Note demo",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    session = load_session("note-demo", app_dir=tmp_path)
    nid = session.next_note_id()
    session.notes[nid] = Note(
        id=nid,
        title="Thesis",
        text="Oil sensitivity is the story.",
        source="manual",
    )
    save_session(session, app_dir=tmp_path)
    again = load_session("note-demo", app_dir=tmp_path)
    assert nid in again.notes
    assert again.notes[nid].title == "Thesis"
    assert "Oil" in again.notes[nid].text
