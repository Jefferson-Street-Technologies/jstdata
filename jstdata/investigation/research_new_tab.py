"""Research minor-tab picker: Table · Query · Note."""

from __future__ import annotations

from typing import Literal, Optional

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, Static

from .ui_primitives import ActionButton

ResearchKind = Literal["table", "query", "note"]


class ResearchNewTabModal(ModalScreen[Optional[ResearchKind]]):
    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("1", "pick_table", "Table", show=False),
        Binding("2", "pick_query", "Query", show=False),
        Binding("3", "pick_note", "Note", show=False),
        Binding("t", "pick_table", "Table", show=False),
        Binding("q", "pick_query", "Query", show=False),
        Binding("n", "pick_note", "Note", show=False),
    ]

    DEFAULT_CSS = """
    ResearchNewTabModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.45);
    }
    #research-new-box {
        width: 56;
        height: auto;
        border: thick #4ade80;
        background: #111111;
        padding: 1 2;
    }
    #research-new-title { color: #4ade80; text-style: bold; margin-bottom: 1; }
    #research-new-hint { color: #888; margin-bottom: 1; height: auto; }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="research-new-box"):
            yield Label("New Research tab", id="research-new-title")
            yield Static(
                "1 / t  Table (analytical)\n"
                "2 / q  Query (chart workbench)\n"
                "3 / n  Note",
                id="research-new-hint",
            )
            yield ActionButton(
                "Table", action_id="table", shortcut="1", id="research-new-table"
            )
            yield ActionButton(
                "Query", action_id="query", shortcut="2", id="research-new-query"
            )
            yield ActionButton(
                "Note", action_id="note", shortcut="3", id="research-new-note"
            )

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_pick_table(self) -> None:
        self.dismiss("table")

    def action_pick_query(self) -> None:
        self.dismiss("query")

    def action_pick_note(self) -> None:
        self.dismiss("note")

    @on(ActionButton.Pressed)
    def _btn(self, event: ActionButton.Pressed) -> None:
        if event.button_id in {"table", "query", "note"}:
            self.dismiss(event.button_id)  # type: ignore[arg-type]
