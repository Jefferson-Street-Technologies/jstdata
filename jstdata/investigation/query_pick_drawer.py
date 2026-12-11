"""Left drawer: pick a query (or create one) when collecting from Data."""

from __future__ import annotations

from typing import Any, Literal, Optional, Union

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, ListItem, ListView

QueryPickResult = Union[int, Literal["new"], None]


class _QueryPickRow(ListItem):
    """One existing query, or the '+ New query' sentinel."""

    def __init__(
        self,
        *,
        query_id: Optional[int],
        name: str,
        detail: str = "",
        is_new: bool = False,
    ) -> None:
        super().__init__()
        self.query_id = query_id
        self.is_new = is_new
        self._name = name
        self._detail = detail

    def compose(self) -> ComposeResult:
        kind = "NEW" if self.is_new else "QUERY"
        yield Label(kind, classes="qpick-row-kind")
        yield Label(self._name, classes="qpick-row-label")
        if self._detail:
            yield Label(self._detail, classes="qpick-row-id")


class QueryPickDrawer(ModalScreen[QueryPickResult]):
    """Non-dimming left drawer — choose which query gets the collected id."""

    DEFAULT_CSS = """
    QueryPickDrawer {
        align: left middle;
        background: transparent;
    }

    #qpick-panel {
        width: 42;
        height: 100%;
        background: #0e0e0e;
        border-right: solid #2a2a2a;
        padding: 1 1;
    }

    #qpick-title {
        text-style: bold;
        color: #e5e5e5;
        height: 1;
        margin-bottom: 0;
    }

    #qpick-subtitle {
        color: #737373;
        height: 2;
        margin-bottom: 1;
    }

    #qpick-list {
        height: 1fr;
        background: transparent;
        border: none;
    }

    _QueryPickRow {
        height: 4;
        min-height: 4;
        max-height: 4;
        width: 100%;
        padding: 1 1;
        overflow: hidden;
        border-left: solid #111111;
    }

    _QueryPickRow:hover,
    _QueryPickRow.-highlighted,
    _QueryPickRow.--highlight {
        background: #161616;
        border-left: solid #86efac;
    }

    .qpick-row-kind {
        width: 100%;
        height: 1;
        color: #888;
        text-style: bold;
    }

    .qpick-row-label {
        width: 100%;
        height: 1;
        color: #f0f0f0;
        text-style: bold;
        overflow: hidden;
    }

    .qpick-row-id {
        width: 100%;
        height: 1;
        color: #666;
        overflow: hidden;
    }

    ListView > ListItem {
        height: 4;
        min-height: 4;
        max-height: 4;
    }

    #qpick-hint {
        color: #888;
        height: 1;
        margin-top: 1;
    }
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("enter", "choose", "Choose", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("n", "choose_new", "New query", show=False),
    ]

    def __init__(
        self,
        queries: list[dict[str, Any]],
        *,
        resource_type: str,
        resource_id: str,
        resource_label: str = "",
    ) -> None:
        super().__init__()
        self.queries = list(queries)
        self.resource_type = resource_type
        self.resource_id = resource_id
        self.resource_label = resource_label or resource_id

    def compose(self) -> ComposeResult:
        with Vertical(id="qpick-panel"):
            yield Label("ADD TO QUERY", id="qpick-title")
            yield Label("", id="qpick-subtitle")
            yield ListView(id="qpick-list")
            yield Label(
                "[bold]Enter[/bold] choose  ·  [bold]n[/bold] new  ·  "
                "[bold]esc[/bold] cancel",
                id="qpick-hint",
                markup=True,
            )

    def on_mount(self) -> None:
        kind = self.resource_type.upper()
        label = self.resource_label
        self.query_one("#qpick-subtitle", Label).update(
            f"{kind}  ·  {label}\nPick a query, or create a new one."
        )
        self._rebuild()
        self.query_one("#qpick-list", ListView).focus()

    def _rebuild(self) -> None:
        list_view = self.query_one("#qpick-list", ListView)
        list_view.clear()
        list_view.append(
            _QueryPickRow(
                query_id=None,
                name="New query",
                detail="Create a saved query with this resource",
                is_new=True,
            )
        )
        drafts = [q for q in self.queries if not q.get("in_report")]
        saved = [q for q in self.queries if q.get("in_report")]
        for q in drafts + saved:
            qid = int(q["id"])
            name = (q.get("name") or "").strip() or f"Query {qid}"
            bits: list[str] = []
            if not q.get("in_report"):
                bits.append("draft")
            n_e = len(q.get("entities") or q.get("entity") or [])
            n_m = len(q.get("metrics") or q.get("metric") or [])
            n_s = len(q.get("series") or [])
            counts = []
            if n_m:
                counts.append(f"{n_m} metric" + ("s" if n_m != 1 else ""))
            if n_e:
                counts.append(f"{n_e} entit" + ("ies" if n_e != 1 else "y"))
            if n_s:
                counts.append(f"{n_s} series")
            if counts:
                bits.append(", ".join(counts))
            elif q.get("empty"):
                bits.append("empty")
            detail = " · ".join(bits) if bits else f"id {qid}"
            list_view.append(
                _QueryPickRow(query_id=qid, name=name, detail=detail)
            )

    def _highlighted(self) -> _QueryPickRow | None:
        child = self.query_one("#qpick-list", ListView).highlighted_child
        return child if isinstance(child, _QueryPickRow) else None

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_choose_new(self) -> None:
        self.dismiss("new")

    def action_choose(self) -> None:
        row = self._highlighted()
        if row is None:
            return
        if row.is_new:
            self.dismiss("new")
            return
        if row.query_id is not None:
            self.dismiss(int(row.query_id))

    @on(ListView.Selected, "#qpick-list")
    def on_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, _QueryPickRow):
            if event.item.is_new:
                self.dismiss("new")
            elif event.item.query_id is not None:
                self.dismiss(int(event.item.query_id))

    def action_cursor_down(self) -> None:
        self.query_one("#qpick-list", ListView).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one("#qpick-list", ListView).action_cursor_up()
