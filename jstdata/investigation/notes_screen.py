"""Research Notes — remark-like Session notes with observation cites."""

from __future__ import annotations

from typing import Optional, Sequence

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, ListItem, ListView, Static, TextArea

from ..actions.screen import BaseScreen
from .analytical import ObservationCite
from .session import Note
from .ui_primitives import ActionButton


def _cite_summary(note: Note) -> str:
    cites = note.observation_cites()
    if not cites:
        return ""
    parts: list[str] = []
    for cite in cites[:2]:
        bits: list[str] = []
        if cite.series:
            bits.append(",".join(cite.series[:2]))
        if cite.metric:
            bits.append(f"m:{cite.metric}")
        if cite.entity:
            bits.append(f"e:{cite.entity}")
        if cite.from_ or cite.to:
            bits.append(f"{cite.from_ or '…'}→{cite.to or '…'}")
        if bits:
            parts.append(" ".join(bits))
    extra = f" +{len(cites) - 2}" if len(cites) > 2 else ""
    return ("cite: " + " · ".join(parts) + extra) if parts else ""


def _pin_summary(note: Note) -> str:
    pin = (note.analytical_config_id or "").strip()
    return f"pin: {pin}" if pin else ""


def _parse_series_field(raw: str) -> list[str]:
    text = (raw or "").strip()
    if not text:
        return []
    if "," in text:
        return [p.strip() for p in text.split(",") if p.strip()]
    return [p.strip() for p in text.split() if p.strip()]


class NoteEditModal(ModalScreen[Optional[Note]]):
    """Create or edit a Session Note (optional cite + analytical pin)."""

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
        max-height: 30;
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
        height: 7;
        margin-bottom: 1;
        background: #0a0a0a;
        border: tall #333;
    }
    #note-edit-series,
    #note-edit-from,
    #note-edit-to,
    #note-edit-pin {
        margin-bottom: 1;
        background: #0a0a0a;
        border: tall #333;
    }
    #note-edit-hint { color: #888; }
    """

    def __init__(
        self,
        note: Optional[Note] = None,
        *,
        config_choices: Optional[Sequence[tuple[str, str]]] = None,
    ) -> None:
        super().__init__()
        self._note = note
        # (config_id, label) for pin helper text
        self._config_choices = list(config_choices or [])

    def compose(self) -> ComposeResult:
        series_value = ""
        from_value = ""
        to_value = ""
        pin_value = ""
        if self._note is not None:
            series_value = " ".join(self._note.series)
            from_value = self._note.from_ or ""
            to_value = self._note.to or ""
            pin_value = self._note.analytical_config_id or ""
        pin_hint = "Pin analytical_config id (clear to unpin)"
        if self._config_choices:
            sample = ", ".join(
                f"{cid}" for cid, _ in self._config_choices[:4]
            )
            more = (
                f" +{len(self._config_choices) - 4}"
                if len(self._config_choices) > 4
                else ""
            )
            pin_hint = f"Pin config id — available: {sample}{more}"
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
            yield Input(
                value=series_value,
                placeholder="Cite series ids (space/comma separated)",
                id="note-edit-series",
            )
            yield Input(
                value=from_value,
                placeholder="Cite from (YYYY-MM-DD, optional)",
                id="note-edit-from",
            )
            yield Input(
                value=to_value,
                placeholder="Cite to (YYYY-MM-DD, optional)",
                id="note-edit-to",
            )
            yield Input(
                value=pin_value,
                placeholder=pin_hint,
                id="note-edit-pin",
            )
            yield Label(
                "Ctrl+S save · Esc cancel · pin opens Research table on Enter",
                id="note-edit-hint",
            )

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
        series = _parse_series_field(
            self.query_one("#note-edit-series", Input).value
        )
        start = self.query_one("#note-edit-from", Input).value.strip() or None
        end = self.query_one("#note-edit-to", Input).value.strip() or None
        pin = self.query_one("#note-edit-pin", Input).value.strip() or None
        if pin and self._config_choices:
            known = {cid for cid, _ in self._config_choices}
            if pin not in known:
                self.notify(
                    f"Unknown config {pin!r} — pick from Session configs",
                    severity="warning",
                )
                return
        citations: list[ObservationCite] = []
        if self._note is not None:
            citations = list(self._note.citations)
        if self._note is None:
            note = Note(
                id="pending",
                title=title,
                text=text,
                series=series,
                from_=start,
                to=end,
                citations=citations,
                analytical_config_id=pin,
            )
        else:
            note = Note(
                id=self._note.id,
                title=title,
                text=text,
                query_id=self._note.query_id,
                analytical_config_id=pin,
                series=series,
                from_=start,
                to=end,
                citations=citations,
                source=self._note.source,
            )
        self.dismiss(note)


class NotesScreen(BaseScreen):
    """List Session notes; n new, Enter opens pin (or edit), e edit."""

    BINDINGS = [
        Binding("n", "new_note", "New", show=False),
        Binding("enter", "open_or_edit", "Open/Edit", show=False),
        Binding("e", "edit_note", "Edit", show=False),
        Binding("o", "open_pin", "Open pin", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("up", "cursor_up", "Up", show=False),
    ]

    FOOTER_CHROME: tuple[str, ...] = (
        "[bold]n[/bold] new",
        "[bold]Enter[/bold] open pin / edit",
        "[bold]e[/bold] edit",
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
            meta_bits = [b for b in (_pin_summary(note), _cite_summary(note)) if b]
            second = preview or "(empty)"
            if meta_bits:
                second = f"{' · '.join(meta_bits)}\n{second}"
            listing.append(
                ListItem(
                    Label(
                        f"[bold]{title}[/]\n[dim]{second}[/]",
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

    def action_open_pin(self) -> None:
        idx = self._selected_index()
        if idx is None:
            return
        note = self._notes[idx]
        pin = (note.analytical_config_id or "").strip()
        if not pin:
            self.notify("Note has no pinned analytical config", severity="warning")
            return
        fn = getattr(self.app, "open_note_analytical_pin", None)
        if callable(fn):
            fn(note.id)
            return
        open_fn = getattr(self.app, "open_research_table_tab", None)
        if callable(open_fn):
            open_fn(config_id=pin)

    def action_open_or_edit(self) -> None:
        idx = self._selected_index()
        if idx is None:
            return
        note = self._notes[idx]
        if (note.analytical_config_id or "").strip():
            self.action_open_pin()
            return
        self.action_edit_note()
