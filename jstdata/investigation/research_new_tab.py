"""Research minor-tab pickers: Table kinds · Query · Note · named query."""

from __future__ import annotations

from typing import Literal, Optional, Sequence

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, ListItem, ListView, Static

from .analytical import AnalyticalKind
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
                "1 / t  Table (analytical — pick kind + query)\n"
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


class AnalyticalKindModal(ModalScreen[Optional[AnalyticalKind]]):
    """Pick cross_section / time_series / multi_metric."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("1", "pick_cs", "Cross-section", show=False),
        Binding("2", "pick_ts", "Time series", show=False),
        Binding("3", "pick_mm", "Multi-metric", show=False),
    ]

    DEFAULT_CSS = """
    AnalyticalKindModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.45);
    }
    #akind-box {
        width: 64;
        height: auto;
        border: thick #4ade80;
        background: #111111;
        padding: 1 2;
    }
    #akind-title { color: #4ade80; text-style: bold; margin-bottom: 1; }
    #akind-hint { color: #888; margin-bottom: 1; height: auto; }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="akind-box"):
            yield Label("Analytical table kind", id="akind-title")
            yield Static(
                "1  Cross-section — entities × metrics (latest)\n"
                "2  Time series — periods × entities (one metric)\n"
                "3  Multi-metric — periods × metrics (one entity)",
                id="akind-hint",
            )
            yield ActionButton(
                "Cross-section",
                action_id="cross_section",
                shortcut="1",
                id="akind-cs",
            )
            yield ActionButton(
                "Time series",
                action_id="time_series",
                shortcut="2",
                id="akind-ts",
            )
            yield ActionButton(
                "Multi-metric",
                action_id="multi_metric",
                shortcut="3",
                id="akind-mm",
            )

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_pick_cs(self) -> None:
        self.dismiss("cross_section")

    def action_pick_ts(self) -> None:
        self.dismiss("time_series")

    def action_pick_mm(self) -> None:
        self.dismiss("multi_metric")

    @on(ActionButton.Pressed)
    def _btn(self, event: ActionButton.Pressed) -> None:
        if event.button_id in {
            "cross_section",
            "time_series",
            "multi_metric",
        }:
            self.dismiss(event.button_id)  # type: ignore[arg-type]


class QueryPickModal(ModalScreen[Optional[int]]):
    """Pick a named Session query as the analytical population source."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("enter", "accept", "Open", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("up", "cursor_up", "Up", show=False),
    ]

    DEFAULT_CSS = """
    QueryPickModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.45);
    }
    #qpick-box {
        width: 64;
        height: auto;
        max-height: 24;
        border: thick #4ade80;
        background: #111111;
        padding: 1 2;
    }
    #qpick-title { color: #4ade80; text-style: bold; margin-bottom: 1; }
    #qpick-hint { color: #888; margin-bottom: 1; height: auto; }
    #qpick-list {
        height: 12;
        border: solid #222;
        background: #0a0a0a;
    }
    """

    def __init__(
        self,
        queries: Sequence[tuple[int, str, str]],
        *,
        kind_label: str = "table",
    ) -> None:
        """``queries`` is ``(id, name, summary)``."""
        super().__init__()
        self._queries = list(queries)
        self._kind_label = kind_label

    def compose(self) -> ComposeResult:
        with Vertical(id="qpick-box"):
            yield Label(
                f"Named query for {self._kind_label}",
                id="qpick-title",
            )
            yield Static(
                "Metrics/entities must already be on the query. "
                "Enter selects · Esc cancels.",
                id="qpick-hint",
            )
            yield ListView(id="qpick-list")

    def on_mount(self) -> None:
        listing = self.query_one("#qpick-list", ListView)
        if not self._queries:
            listing.append(
                ListItem(
                    Label(
                        "[dim]No named queries — create one under Research "
                        "(Query) and add metrics/entities first.[/]",
                        markup=True,
                    )
                )
            )
            return
        for qid, name, summary in self._queries:
            listing.append(
                ListItem(
                    Label(
                        f"[bold]{name}[/]  [dim]#{qid}[/]\n[dim]{summary}[/]",
                        markup=True,
                    )
                )
            )
        listing.index = 0
        listing.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_cursor_down(self) -> None:
        self.query_one("#qpick-list", ListView).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one("#qpick-list", ListView).action_cursor_up()

    def action_accept(self) -> None:
        if not self._queries:
            self.notify(
                "Create a named query and add metrics/entities first",
                severity="warning",
            )
            return
        listing = self.query_one("#qpick-list", ListView)
        idx = listing.index if listing.index is not None else 0
        if idx < 0 or idx >= len(self._queries):
            return
        self.dismiss(self._queries[idx][0])

    @on(ListView.Selected, "#qpick-list")
    def _selected(self, event: ListView.Selected) -> None:
        del event
        self.action_accept()
