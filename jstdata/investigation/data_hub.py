"""Data major tab hub + new-tab picker for entity / metric / release."""

from __future__ import annotations

from typing import Literal, Optional

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, ListItem, ListView, Static

from ..actions.screen import BaseScreen
from .ui_primitives import ActionButton

DataKind = Literal["entity", "metric", "release"]


class DataNewTabModal(ModalScreen[Optional[tuple[DataKind, str, str]]]):
    """Pick entity / metric / release, then search and open as a Data minor tab."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("1", "pick_entity", "Entity", show=False),
        Binding("2", "pick_metric", "Metric", show=False),
        Binding("3", "pick_release", "Release", show=False),
    ]

    DEFAULT_CSS = """
    DataNewTabModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.45);
    }
    #data-new-box {
        width: 72;
        height: auto;
        max-height: 28;
        border: thick #4ade80;
        background: #111111;
        padding: 1 2;
    }
    #data-new-title { color: #4ade80; text-style: bold; margin-bottom: 1; }
    #data-new-hint { color: #888; height: auto; margin-bottom: 1; }
    #data-new-search {
        margin-bottom: 1;
        background: #0a0a0a;
        border: tall #333;
    }
    #data-new-results { height: 12; border: solid #222; }
    """

    def __init__(self, client, *, kind: Optional[DataKind] = None) -> None:
        super().__init__()
        self.client = client
        self.kind: Optional[DataKind] = kind
        self._rows: list[tuple[str, str]] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="data-new-box"):
            yield Label("New Data tab", id="data-new-title")
            yield Static(
                "1 entity · 2 metric · 3 release — then type to search, Enter to open",
                id="data-new-hint",
            )
            yield Input(placeholder="Search…", id="data-new-search")
            yield ListView(id="data-new-results")

    def on_mount(self) -> None:
        if self.kind is None:
            self.query_one("#data-new-hint", Static).update(
                "Press 1 entity · 2 metric · 3 release"
            )
        else:
            self._set_kind(self.kind)
        self.query_one("#data-new-search", Input).focus()

    def _set_kind(self, kind: DataKind) -> None:
        self.kind = kind
        self.query_one("#data-new-hint", Static).update(
            f"Searching {kind}s — type a query, Enter opens a tab"
        )
        self._search("")

    def action_pick_entity(self) -> None:
        self._set_kind("entity")

    def action_pick_metric(self) -> None:
        self._set_kind("metric")

    def action_pick_release(self) -> None:
        self._set_kind("release")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Changed, "#data-new-search")
    def _on_search(self, event: Input.Changed) -> None:
        if self.kind is None:
            return
        self._search(event.value.strip())

    def _search(self, query: str) -> None:
        listing = self.query_one("#data-new-results", ListView)
        listing.clear()
        self._rows = []
        if self.kind is None:
            return
        try:
            if self.kind == "entity":
                rows = self.client.search_entities(query or None, limit=20)
                self._rows = [(r.id, r.label or r.id) for r in rows]
            elif self.kind == "metric":
                rows = self.client.search_metrics(query or None, limit=20)
                self._rows = [(r.id, r.name or r.id) for r in rows]
            else:
                # Releases: list recent when query empty; filter client-side.
                rows = self.client.list_releases(limit=40)
                self._rows = []
                q = (query or "").lower()
                for r in rows:
                    label = (r.label or r.id or "").strip()
                    if q and q not in label.lower() and q not in (r.id or "").lower():
                        continue
                    self._rows.append((r.id, label or r.id))
                self._rows = self._rows[:20]
        except Exception as exc:  # noqa: BLE001
            listing.append(ListItem(Label(f"[red]{exc}[/]", markup=True)))
            return
        if not self._rows:
            listing.append(ListItem(Label("(no matches)")))
            return
        for rid, label in self._rows:
            listing.append(
                ListItem(Label(f"{label}\n[dim]{rid}[/]", markup=True))
            )

    @on(ListView.Selected, "#data-new-results")
    def _on_select(self, event: ListView.Selected) -> None:
        self._accept_index(event.list_view.index)

    @on(Input.Submitted, "#data-new-search")
    def _on_submit(self, event: Input.Submitted) -> None:
        del event
        listing = self.query_one("#data-new-results", ListView)
        self._accept_index(listing.index if listing.index is not None else 0)

    def _accept_index(self, index: Optional[int]) -> None:
        if self.kind is None or index is None:
            return
        if index < 0 or index >= len(self._rows):
            return
        rid, label = self._rows[index]
        self.dismiss((self.kind, rid, label))


class DataHubScreen(BaseScreen):
    """Landing surface for the Data major tab."""

    BINDINGS = [
        Binding("n", "new_tab", "New tab", show=False),
        Binding("e", "open_entity", "Entity", show=False),
        Binding("m", "open_metric", "Metric", show=False),
        # Avoid Shift+R — reserved for Research major tab.
        Binding("l", "open_release", "Release", show=False),
    ]

    FOOTER_CHROME: tuple[str, ...] = (
        "[bold]n[/bold]/[bold]+[/bold] new tab",
        "[bold]e[/bold] entity",
        "[bold]m[/bold] metric",
        "[bold]l[/bold] release",
        "[bold]/[/bold] Search",
        "[bold]Esc[/bold] Back",
    )

    DEFAULT_CSS = """
    #data-hub-body {
        height: 1fr;
        padding: 2 3;
    }
    #data-hub-title {
        color: #f5f5f5;
        text-style: bold;
        height: 1;
        margin-bottom: 1;
    }
    #data-hub-copy {
        color: #a8a8a8;
        height: auto;
        margin-bottom: 2;
    }
    #data-hub-actions {
        height: auto;
        layout: horizontal;
    }
    """

    def compose_body(self) -> ComposeResult:
        with Vertical(id="data-hub-body"):
            yield Static("Data", id="data-hub-title")
            yield Static(
                "Inspect entities, metrics, and releases. "
                "Open a new minor tab with n / +, or press 1 / 2 / 3.",
                id="data-hub-copy",
            )
            with Vertical(id="data-hub-actions"):
                yield ActionButton(
                    "Entity",
                    action_id="entity",
                    shortcut="e",
                    id="data-hub-entity",
                )
                yield ActionButton(
                    "Metric",
                    action_id="metric",
                    shortcut="m",
                    id="data-hub-metric",
                )
                yield ActionButton(
                    "Release",
                    action_id="release",
                    shortcut="l",
                    id="data-hub-release",
                )

    def action_new_tab(self) -> None:
        fn = getattr(self.app, "action_new_minor_tab", None)
        if callable(fn):
            fn()

    def action_open_entity(self) -> None:
        self._open_picker("entity")

    def action_open_metric(self) -> None:
        self._open_picker("metric")

    def action_open_release(self) -> None:
        self._open_picker("release")

    def _open_picker(self, kind: DataKind) -> None:
        open_fn = getattr(self.app, "open_data_new_tab", None)
        if callable(open_fn):
            open_fn(kind=kind)

    @on(ActionButton.Pressed)
    def _btn(self, event: ActionButton.Pressed) -> None:
        # ActionButton.Pressed has no Textual ``control`` — match on action_id.
        if event.button_id == "entity":
            self.action_open_entity()
        elif event.button_id == "metric":
            self.action_open_metric()
        elif event.button_id == "release":
            self.action_open_release()
