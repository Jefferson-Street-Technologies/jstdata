"""Research analytical tabs + Session notes."""

from __future__ import annotations

from pathlib import Path

from jstdata.investigation import create_investigation, load_session
from jstdata.investigation.session import Note
from jstdata.investigation.session_store import save_session
from jstdata.investigation.shell.tabs import ShellTabState


def test_research_overview_is_default_landing():
    state = ShellTabState()
    overview = state.ensure_research_overview()
    assert overview.kind == "overview"
    assert state.active_id("research") == "research-overview"
    # Analytical tables are added per config, not as a sticky empty Table.
    assert not any(t.kind == "table" for t in state.list_minors("research"))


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
