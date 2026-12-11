"""Data landing page: entry points into the same read-only catalog search."""

from __future__ import annotations

from typing import Literal

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from ..actions.screen import BaseScreen
from .ui_primitives import ActionButton

DataKind = Literal["all", "entity", "metric", "release"]
_CATALOG_ENTRIES: tuple[tuple[DataKind, str, str, str], ...] = (
    ("all", "Search catalog", "/", "Find entities, metrics, and releases"),
    ("entity", "Entities", "e", "Companies, countries, and other subjects"),
    ("metric", "Metrics", "m", "Economic indicators and financial measures"),
    ("release", "Releases", "l", "Filings and other source releases"),
)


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
        "[bold]/[/bold] Search catalog",
        "[bold]e[/bold] Entities · [bold]m[/bold] Metrics · [bold]l[/bold] Releases",
    )

    DEFAULT_CSS = """
    #data-hub-body {
        height: 1fr;
        padding: 1 2;
    }
    #data-hub-title {
        color: $foreground;
        text-style: bold;
        height: 1;
    }
    #data-hub-copy {
        color: $secondary;
        height: auto;
        margin-bottom: 1;
    }
    .data-hub-row {
        height: 1;
    }
    .data-hub-row ActionButton {
        width: 20;
        max-width: 100%;
        color: $primary;
        background: $surface;
    }
    .data-hub-row ActionButton:hover, .data-hub-row ActionButton:focus {
        background: $surface-active;
    }
    .data-hub-description {
        height: 1;
        width: 1fr;
        overflow: hidden;
        color: $secondary;
    }
    """

    def compose_body(self) -> ComposeResult:
        with Vertical(id="data-hub-body"):
            yield Static("Catalog", id="data-hub-title")
            yield Static(
                "Browse data and follow links to its sources.",
                id="data-hub-copy",
            )
            for kind, title, key, description in _CATALOG_ENTRIES:
                with Horizontal(classes="data-hub-row"):
                    yield ActionButton(
                        title, action_id=kind, shortcut=key, id=f"data-hub-{kind}"
                    )
                    yield Static(
                        description, classes="data-hub-description", markup=False
                    )

    def shell_breadcrumb(self) -> str:
        return "Catalog"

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
        for kind, *_ in _CATALOG_ENTRIES:
            if event.button_id == kind:
                self._open_picker(kind)
                event.stop()
                return
