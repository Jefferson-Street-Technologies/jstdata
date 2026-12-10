"""Data major tab hub — opens entity / metric / release via universal ``/`` search."""

from __future__ import annotations

from typing import Literal

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Static

from ..actions.screen import BaseScreen
from .ui_primitives import ActionButton

DataKind = Literal["entity", "metric", "release"]


class DataHubScreen(BaseScreen):
    """Landing surface for the Data major tab."""

    BINDINGS = [
        Binding("n", "new_tab", "New tab", show=False),
        Binding("e", "open_entity", "Entity", show=False),
        Binding("m", "open_metric", "Metric", show=False),
        # Avoid Shift+R — reserved for Research major tab.
        Binding("l", "open_release", "Release", show=False),
        Binding("slash", "shell_search", "Search", show=False),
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
                'Press "/" to search, or e / m / l to scope the same search. '
                "n / + opens a new Data tab from search.",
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
        # Same modal as ``/``, pre-scoped; inspect opens a Data minor tab.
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
