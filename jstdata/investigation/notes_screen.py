"""Research Notes — remark-like Session notes (thin Milestone 4)."""

from __future__ import annotations

from typing import Optional

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, ListItem, ListView, Static, TextArea

from ..actions.screen import BaseScreen
from .session import Note
from .ui_primitives import ActionButton


class NoteEditModal(ModalScreen[Optional[Note]]):
    """Create or edit a Session Note."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("ctrl+s", "save", "Save", show=False),
    ]

    DEFAULT_CSS = """
    NoteEditModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.45);
    }
    #note-edit-box {
        width: 72;
        height: auto;
        max-height: 24;
        border: thick #4ade80;
        background: #111111;
        padding: 1 2;
    }
    #note-edit-title { color: #4ade80; text-style: bold; margin-bottom: 1; }
    #note-edit-name {
        margin-bottom: 1;
        background: #0a0a0a;
        border: tall #333;
    }
    #note-edit-body {
        height: 8;
        margin-bottom: 1;
        background: #0a0a0a;
        border: tall #333;
    }
    #note-edit-hint { color: #888; }
    """

    def __init__(self, note: Optional[Note] = None) -> None:
        super().__init__()
        self._note = note

    def compose(self) -> ComposeResult:
        with Vertical(id="note-edit-box"):
            yield Label(
                "Edit note" if self._note else "New note",
                id="note-edit-title",
            )
            yield Input(
                value=(self._note.title or "") if self._note else "",
                placeholder="Title (optional)",
                id="note-edit-name",
            )
            yield TextArea(
                (self._note.text if self._note else ""),
                id="note-edit-body",
            )
            yield Label("Ctrl+S save · Esc cancel", id="note-edit-hint")

    def on_mount(self) -> None:
        self.query_one("#note-edit-body", TextArea).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_save(self) -> None:
        title = self.query_one("#note-edit-name", Input).value.strip() or None
        text = self.query_one("#note-edit-body", TextArea).text.strip()
        if not text:
            self.notify("Note needs text", severity="warning")
            return
        if self._note is None:
            note = Note(id="pending", title=title, text=text)
        else:
            note = Note(
                id=self._note.id,
                title=title,
                text=text,
                query_id=self._note.query_id,
                series=list(self._note.series),
                from_=self._note.from_,
                to=self._note.to,
                source=self._note.source,
            )
        self.dismiss(note)


class NotesScreen(BaseScreen):
    """List Session notes; n new, Enter edit."""

    BINDINGS = [
        Binding("n", "new_note", "New", show=False),
        Binding("enter", "edit_note", "Edit", show=False),
        Binding("e", "edit_note", "Edit", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("up", "cursor_up", "Up", show=False),
    ]

    FOOTER_CHROME: tuple[str, ...] = (
        "[bold]n[/bold] new",
        "[bold]Enter[/bold] edit",
        "[bold]Esc[/bold] Back",
    )

    DEFAULT_CSS = """
    #notes-body {
        height: 1fr;
        padding: 1 2;
    }
    #notes-title {
        color: #f5f5f5;
        text-style: bold;
        height: 1;
        margin-bottom: 1;
    }
    #notes-list {
        height: 1fr;
        border: none;
        background: transparent;
    }
    """

    def __init__(self, notes: Optional[list[Note]] = None) -> None:
        super().__init__()
        self._notes: list[Note] = list(notes or [])

    def compose_body(self) -> ComposeResult:
        with Vertical(id="notes-body"):
            yield Static("Notes", id="notes-title")
            yield ActionButton(
                "New note",
                action_id="new",
                shortcut="n",
                id="notes-new",
            )
            yield ListView(id="notes-list")

    def on_mount(self) -> None:
        super().on_mount()
        self.reload_notes()

    def set_notes(self, notes: list[Note]) -> None:
        self._notes = list(notes)
        if self.is_mounted:
            self.reload_notes()

    def reload_notes(self) -> None:
        listing = self.query_one("#notes-list", ListView)
        listing.clear()
        if not self._notes:
            listing.append(ListItem(Label("(no notes yet — press n)")))
            return
        for note in self._notes:
            title = note.title or note.id
            preview = (note.text or "").strip().replace("\n", " ")
            if len(preview) > 72:
                preview = preview[:71] + "…"
            listing.append(
                ListItem(
                    Label(
                        f"[bold]{title}[/]\n[dim]{preview or '(empty)'}[/]",
                        markup=True,
                    )
                )
            )

    def _selected_index(self) -> Optional[int]:
        listing = self.query_one("#notes-list", ListView)
        idx = listing.index
        if idx is None or not self._notes:
            return None
        if idx < 0 or idx >= len(self._notes):
            return None
        return idx

    def action_cursor_down(self) -> None:
        self.query_one("#notes-list", ListView).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one("#notes-list", ListView).action_cursor_up()

    def action_new_note(self) -> None:
        fn = getattr(self.app, "create_session_note", None)
        if callable(fn):
            fn()

    def action_edit_note(self) -> None:
        idx = self._selected_index()
        if idx is None:
            return
        fn = getattr(self.app, "edit_session_note", None)
        if callable(fn):
            fn(self._notes[idx].id)

    @on(ActionButton.Pressed)
    def _btn(self, event: ActionButton.Pressed) -> None:
        if event.button_id == "new":
            self.action_new_note()

    @on(ListView.Selected, "#notes-list")
    def _selected(self, event: ListView.Selected) -> None:
        del event
        self.action_edit_note()
