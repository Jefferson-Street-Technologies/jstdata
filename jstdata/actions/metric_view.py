"""Metric View — metadata plus entities that carry the metric.

No network until the user presses ``r`` (load). ``/`` searches entities.
j/k on the last row fetches the next page.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Input, Label, ListItem, ListView, Static

from ..client import JSTDataClient
from ..investigation.model import (
    ResearchContext,
    Workspace,
    focus_replace_context,
)
from ..investigation.latest_observations import LatestObservationsPanel
from ..investigation.ui_primitives import ActionButton
from ..models import Entity, Metric, MetricTaxonomy, MetricVariant, Release
from .associated_releases import collect_associated_releases
from .base import ActionBinding, ActionSpec, label_for, register, stage_ids
from .pagination import page_fetch_limit, take_page
from .screen import BaseScreen

ASSOCIATES_PAGE = 50
TAXONOMIES_PAGE = 100
RELEASES_PAGE = 40
SEARCH_DEBOUNCE_S = 0.3
METRIC_PANES = ("definition", "observations", "entities", "releases")


class EntityAssocRow(ListItem):
    """Multi-line entity card — label plus every field we have for the row."""

    def __init__(
        self,
        entity: Entity,
        *,
        frequency: str = "",
        units: str = "",
        source: str = "",
        series_count: int = 0,
    ) -> None:
        super().__init__()
        self.entity = entity
        self.frequency = frequency
        self.units = units
        self.source = source
        self.series_count = series_count

    def compose(self) -> ComposeResult:
        name = self.entity.label or self.entity.id
        yield Label(name, classes="assoc-name")
        bits: list[str] = []
        if self.frequency:
            bits.append(self.frequency)
        if self.units:
            bits.append(self.units)
        if self.source:
            bits.append(self.source)
        if self.series_count:
            bits.append(
                f"{self.series_count} series"
                if self.series_count != 1
                else "1 series"
            )
        if bits:
            yield Label(" · ".join(bits), classes="assoc-meta")
        yield Label(self.entity.id, classes="assoc-id")


class ReleaseAssocRow(ListItem):
    """Release card — label, date/source, id."""

    def __init__(self, release: Release) -> None:
        super().__init__()
        self.release = release

    def compose(self) -> ComposeResult:
        r = self.release
        yield Label(r.label or r.id, classes="assoc-name")
        bits: list[str] = []
        if r.release_date:
            bits.append(str(r.release_date))
        if r.source:
            bits.append(r.source)
        if bits:
            yield Label(" · ".join(bits), classes="assoc-meta")
        yield Label(r.id, classes="assoc-id")


class MetricScreen(BaseScreen):
    """Show metric focus plus covered entities — inverse of Entity view."""

    BINDINGS = [
        Binding("r", "load", "Load", key_display="r"),
        Binding("f", "focus_filter", "Search entities", key_display="f"),
        # Prefer in-context filter over the shell universal-search popup.
        Binding("slash", "focus_filter", "Search entities", show=False, priority=True),
        Binding("escape", "leave_filter", "Leave search", show=False),
        Binding("enter", "confirm", "Open chart", priority=True),
        Binding("j", "cursor_down", "Cursor Down", show=False),
        Binding("k", "cursor_up", "Cursor Up", show=False),
        Binding("tab", "cycle_pane", "Definition / observations / entities / releases", priority=True),
        Binding("d", "focus_definition", "Definition tab", show=False),
        Binding("o", "focus_observations", "Observations tab", show=False),
        Binding("e", "focus_entities", "Entities tab", show=False),
        Binding("L", "focus_releases", "Releases tab", show=False),
        Binding("space", "collect", "Collect highlighted entity", show=False),
        Binding("a", "collect_self", "Collect this metric", show=False),
    ]

    DEFAULT_CSS = """
    #metric-body {
        height: 1fr;
        padding: 0 1;
    }
    #metric-title {
        color: $foreground;
        text-style: bold;
        height: 1;
        margin-top: 1;
    }
    #metric-meta {
        color: $foreground-muted;
        height: 1;
    }
    #metric-add-query {
        width: auto;
        height: 1;
        margin: 1 0;
        color: $foreground;
        background: $boost;
        text-style: bold;
    }
    #metric-add-query:hover {
        background: $surface-active;
    }
    #metric-tabs {
        height: 1;
        margin: 1 0 0 0;
        background: $background;
    }
    #metric-tabs ActionButton.-tab {
        color: $foreground;
        background: $boost;
    }
    #metric-tabs ActionButton.-tab.-active {
        color: $foreground;
        background: $surface-active;
        text-style: bold;
    }
    #metric-status {
        color: $foreground-muted;
        height: 1;
    }
    #assoc-filter-wrap {
        height: 3;
        margin: 0 0 1 0;
        display: none;
        background: $surface;
    }
    #assoc-filter-wrap.-visible {
        display: block;
    }
    #assoc-filter-kicker {
        width: auto;
        color: $accent;
        text-style: bold;
        padding: 0 1;
        height: 3;
        content-align: left middle;
    }
    #assoc-filter {
        width: 1fr;
        height: 3;
        background: $surface;
        border: tall $border-blurred;
        padding: 0 1;
        color: $foreground;
    }
    #assoc-filter:focus {
        border: tall $accent;
    }
    #entities-list, #releases-list, #metric-observations {
        height: 1fr;
        background: $background;
        display: none;
    }
    ReleaseAssocRow {
        height: auto;
        min-height: 3;
        max-height: 5;
        padding: 1 1;
        border-left: solid $background;
        background: transparent;
        color: $foreground;
    }
    ReleaseAssocRow.--highlight {
        background: $surface-active;
        border-left: solid $accent;
    }
    .assoc-name {
        height: 1;
        color: $foreground;
        text-style: bold;
    }
    .assoc-meta {
        height: 1;
        color: $foreground-muted;
    }
    .assoc-id {
        height: 1;
        color: $foreground-muted;
    }
    #metric-definition {
        height: 1fr;
        color: $foreground;
        padding: 0 1;
    }
    #metric-def-desc-wrap {
        height: auto;
        max-height: 8;
        margin: 1 0 0 0;
    }
    #metric-def-desc {
        height: auto;
        color: $foreground;
    }
    #metric-variants-label, #metric-taxonomies-label {
        height: 1;
        color: $foreground;
        text-style: bold;
        margin-top: 1;
    }
    #metric-variants {
        height: auto;
        color: $foreground;
        background: $background;
        padding: 0 1;
    }
    #metric-taxonomies {
        height: 1fr;
        min-height: 5;
        background: $background;
    }
    DataTable > .datatable--header {
        background: $surface;
        color: $accent;
        text-style: bold;
    }
    DataTable > .datatable--cursor {
        background: $surface-active;
        color: $foreground;
    }
    EntityAssocRow {
        height: auto;
        min-height: 3;
        max-height: 5;
        padding: 1 1;
        border-left: solid $background;
        background: transparent;
        color: $foreground;
    }
    EntityAssocRow.--highlight {
        background: $surface-active;
        border-left: solid $accent;
    }
    .assoc-name {
        height: 1;
        color: $foreground;
        text-style: bold;
    }
    .assoc-meta {
        height: 1;
        color: $foreground-muted;
    }
    .assoc-id {
        height: 1;
        color: $foreground-muted;
    }
    ListView > ListItem,
    ListView > ListItem:hover {
        background: transparent;
        color: $foreground;
    }
    ListView > ListItem.--highlight {
        background: $surface-active;
    }
    """

    def __init__(
        self,
        client: JSTDataClient,
        workspace: Workspace,
        *,
        input_context: Optional[ResearchContext] = None,
        pane: str | None = None,
        **kwargs,
    ) -> None:
        super().__init__()
        self.client = client
        self.workspace = workspace
        self._input_context = input_context
        self._initial_pane = pane if pane in METRIC_PANES else "definition"
        self._metric_id: Optional[str] = None
        self._label: str = ""
        self._entities: list[Entity] = []
        self._loaded = False
        self._parent_overrides: Optional[ResearchContext] = None
        self._filter_query = ""
        self._taxonomy_filter: Optional[str] = None
        self._search_task: asyncio.Task | None = None
        self._metric_meta_loaded = False
        self._taxonomies: list[MetricTaxonomy] = []
        self._variants: list[MetricVariant] = []
        self._metric_obj: Optional[Metric] = None
        self._releases: list[Release] = []
        self._pane: str = self._initial_pane
        self.page_offset = 0
        self.has_more = False
        self.loading_more = False

    def _resolved_input_context(self) -> ResearchContext:
        if self._input_context is not None:
            return self._input_context
        app_ctx = getattr(self.app, "input_context", None)
        if isinstance(app_ctx, ResearchContext):
            return app_ctx
        return ResearchContext.from_workspace(self.workspace)

    def _labels(self) -> dict[str, str]:
        try:
            return getattr(self.app, "labels", {}) or {}
        except Exception:
            return {}

    def compose_body(self) -> ComposeResult:
        with Vertical(id="metric-body"):
            yield Label("", id="metric-title")
            yield Static("", id="metric-meta", markup=True)
            yield ActionButton(
                "Add to query",
                action_id="add_to_query",
                shortcut="a",
                variant="secondary",
                id="metric-add-query",
            )
            with Horizontal(id="metric-tabs"):
                yield ActionButton(
                    "Definition",
                    action_id="focus_definition",
                    shortcut="d",
                    variant="tab",
                    id="metric-tab-definition",
                )
                yield ActionButton(
                    "Observations",
                    action_id="focus_observations",
                    shortcut="o",
                    variant="tab",
                    id="metric-tab-observations",
                )
                yield ActionButton(
                    "Entities",
                    action_id="focus_entities",
                    shortcut="e",
                    variant="tab",
                    id="metric-tab-entities",
                )
                yield ActionButton(
                    "Releases",
                    action_id="focus_releases",
                    shortcut="L",
                    variant="tab",
                    id="metric-tab-releases",
                )
            yield Static(
                "Press [bold]r[/bold] to load",
                id="metric-status",
                markup=True,
            )
            with Horizontal(id="assoc-filter-wrap"):
                yield Label("/ ", id="assoc-filter-kicker")
                yield Input(
                    placeholder="Filter entities in this metric…",
                    id="assoc-filter",
                )
            yield ListView(id="entities-list")
            yield LatestObservationsPanel(
                self.client,
                kind="metric",
                id="metric-observations",
            )
            yield ListView(id="releases-list")
            with Vertical(id="metric-definition"):
                with VerticalScroll(id="metric-def-desc-wrap"):
                    yield Static("", id="metric-def-desc", markup=True)
                yield Label("Variants", id="metric-variants-label")
                yield Static("", id="metric-variants", markup=True)
                yield Label("Taxonomies", id="metric-taxonomies-label")
                yield DataTable(
                    id="metric-taxonomies",
                    cursor_type="row",
                    zebra_stripes=True,
                )

    def on_mount(self) -> None:
        super().on_mount()
        taxonomies = self.query_one("#metric-taxonomies", DataTable)
        taxonomies.add_columns("Taxonomy", "Entities", "Id")
        inv = getattr(self.app, "investigation", None)
        active = getattr(self.app, "active", None)
        if inv is not None and active is not None:
            try:
                self._parent_overrides = inv.get_action(active.action).context
            except Exception:
                self._parent_overrides = None
        ctx = self._resolved_input_context()
        if not ctx.metric:
            self.query_one("#metric-title", Label).update("No metric selected")
            self.query_one("#metric-meta", Static).update(
                "Search [/] and open a metric."
            )
            self.query_one("#metric-status", Static).update("")
            return
        self._metric_id = ctx.metric[0]
        self._label = label_for(self._labels(), self._metric_id)
        note = ""
        if len(ctx.metric) > 1:
            note = f" (+{len(ctx.metric) - 1} more in context)"
        self._render_fields(self._metric_id, self._label, note=note)
        self.query_one("#metric-observations", LatestObservationsPanel).bind_resource(
            self._metric_id
        )
        self._focus_pane(self._initial_pane)
        # Prefer disk cache on first open; explicit ``r`` refreshes from network.
        self.call_later(
            lambda: self.load_metric(reset=True, reset_meta=True, refresh=False)
        )

    def shell_breadcrumb(self) -> str:
        return self._label or self._metric_id or "Metric"

    def bug_report_snapshot(self) -> dict:
        from .pagination import page_fetch_limit

        query = self._filter_query.strip() or None
        fetch_limit = page_fetch_limit(ASSOCIATES_PAGE)
        metric_id = self._metric_id
        return {
            "kind": "metric",
            "metric_id": metric_id,
            "label": self._label,
            "loaded": self._loaded,
            "filter": query,
            "taxonomy_filter": self._taxonomy_filter,
            "page_offset": self.page_offset,
            "visible_entity_ids": [e.id for e in self._entities],
            "api": {
                "client.get_metric": {"id": metric_id},
                "client.get_metric_taxonomies": {
                    "metric_id": metric_id,
                    "limit": TAXONOMIES_PAGE,
                    "offset": 0,
                },
                "client.search_entities": {
                    "q": query,
                    "metric": metric_id,
                    "taxonomy": self._taxonomy_filter,
                    "limit": fetch_limit,
                    "offset": self.page_offset if self._loaded else 0,
                },
            },
        }

    def bug_report_summary(self) -> str:
        mid = self._metric_id or "—"
        return f"[dim]Metric[/] [bold]{mid}[/] [dim]→ get_metric + search_entities[/]"

    def _render_fields(
        self,
        metric_id: str,
        label: str,
        *,
        note: str = "",
        metric: Optional[Metric] = None,
        taxonomies: Optional[list[MetricTaxonomy]] = None,
    ) -> None:
        self._metric_obj = metric
        self.query_one("#metric-title", Label).update(label or metric_id)
        bits: list[str] = []
        if metric is not None and metric.variants:
            v0 = metric.variants[0]
            if v0.units:
                bits.append(v0.units)
            if v0.source:
                bits.append(v0.source)
            if v0.frequency:
                bits.append(v0.frequency)
        if note:
            bits.append(note.strip())
        self.query_one("#metric-meta", Static).update(
            " · ".join(bits) if bits else "Metric"
        )
        self._render_definition(metric=metric, taxonomies=taxonomies)
        self._refresh_tabs()

    def _render_definition(
        self,
        *,
        metric: Optional[Metric] = None,
        taxonomies: Optional[list[MetricTaxonomy]] = None,
    ) -> None:
        m = metric if metric is not None else self._metric_obj
        desc = (
            m.description.strip()
            if m is not None and m.description
            else "[dim]No description in catalog.[/]"
        )
        try:
            self.query_one("#metric-def-desc", Static).update(desc)
        except Exception:  # noqa: BLE001
            pass

        self._variants = list(m.variants) if m is not None else []
        tax = taxonomies if taxonomies is not None else self._taxonomies

        if self._variants:
            lines = [
                f"· {v.frequency or '?'} · {v.source or '—'} · "
                f"{v.seasonal_adjustment or '—'} · {v.units or '—'} · "
                f"{v.series_count} series"
                for v in self._variants
            ]
            variants_text = "\n".join(lines)
        else:
            variants_text = "[dim]No variants in catalog.[/]"
        try:
            self.query_one("#metric-variants", Static).update(variants_text)
        except Exception:  # noqa: BLE001
            pass

        tax_table = self.query_one("#metric-taxonomies", DataTable)
        tax_table.clear()
        for row in tax:
            tax_table.add_row(
                row.name or row.id,
                str(row.entity_count),
                row.id,
                key=row.id,
            )

    def _refresh_tabs(self) -> None:
        n = len(self._entities)
        n_rel = len(self._releases)
        extra = "+" if self.has_more else ""
        try:
            def_btn = self.query_one("#metric-tab-definition", ActionButton)
            obs_btn = self.query_one("#metric-tab-observations", ActionButton)
            ent_btn = self.query_one("#metric-tab-entities", ActionButton)
            rel_btn = self.query_one("#metric-tab-releases", ActionButton)
            def_btn.set_label("Definition", shortcut="d")
            obs_btn.set_label("Observations", shortcut="o")
            ent_btn.set_label(f"Entities ({n}{extra})", shortcut="e")
            rel_btn.set_label(f"Releases ({n_rel})", shortcut="L")
            def_btn.set_class(self._pane == "definition", "-active")
            obs_btn.set_class(self._pane == "observations", "-active")
            ent_btn.set_class(self._pane == "entities", "-active")
            rel_btn.set_class(self._pane == "releases", "-active")
        except Exception:  # noqa: BLE001
            pass

    def _observations_panel(self) -> LatestObservationsPanel:
        return self.query_one("#metric-observations", LatestObservationsPanel)

    def _remember_pane(self) -> None:
        tabs = getattr(self.app, "shell_tabs", None)
        if tabs is None or not self._metric_id:
            return
        tab = tabs.get(f"metric:{self._metric_id}", major="data")
        if tab is not None:
            tab.payload["pane"] = self._pane

    def _focus_pane(self, pane: str) -> None:
        self._pane = pane
        entities = pane == "entities"
        releases = pane == "releases"
        definition = pane == "definition"
        observations = pane == "observations"
        self.query_one("#entities-list", ListView).display = entities
        self.query_one("#releases-list", ListView).display = releases
        wrap = self.query_one("#assoc-filter-wrap")
        wrap.set_class(entities, "-visible")
        wrap.display = entities
        self.query_one("#metric-definition").display = definition
        panel = self._observations_panel()
        panel.display = observations
        self._refresh_tabs()
        self._remember_pane()
        if entities:
            self.query_one("#entities-list", ListView).focus()
        elif releases:
            self.query_one("#releases-list", ListView).focus()
        elif observations:
            panel.ensure_loaded()
            panel.focus_table()
        else:
            try:
                self.query_one("#metric-taxonomies", DataTable).focus()
            except Exception:  # noqa: BLE001
                pass
        self.refresh_footer()

    def action_shell_search(self) -> None:
        """``/`` focuses the in-context filter, not universal search."""
        self.action_focus_filter()

    def action_focus_definition(self) -> None:
        self._focus_pane("definition")

    def action_focus_observations(self) -> None:
        self._focus_pane("observations")

    def action_focus_entities(self) -> None:
        self._focus_pane("entities")

    def action_focus_releases(self) -> None:
        self._focus_pane("releases")

    def action_cycle_pane(self) -> None:
        if isinstance(self.focused, Input):
            self.action_leave_filter()
            return
        order = list(METRIC_PANES)
        idx = order.index(self._pane) if self._pane in order else 0
        self._focus_pane(order[(idx + 1) % len(order)])

    @on(ActionButton.Pressed)
    def _on_tab_pressed(self, event: ActionButton.Pressed) -> None:
        if event.button_id == "focus_definition":
            self.action_focus_definition()
        elif event.button_id == "focus_observations":
            self.action_focus_observations()
        elif event.button_id == "focus_entities":
            self.action_focus_entities()
        elif event.button_id == "focus_releases":
            self.action_focus_releases()
        elif event.button_id == "add_to_query":
            self.action_collect_self()

    def footer_action_keys(self) -> list[str]:
        keys: list[str] = []
        if self._loaded:
            keys.append("[bold]tab[/bold] def/obs/entities/releases")
            if self._pane == "entities":
                keys.append("[bold]/[/bold] filter")
                keys.append("[bold]enter[/bold] chart")
                keys.append("[bold]space[/bold] collect")
            elif self._pane == "observations":
                keys.append("[bold]o[/bold] observations")
            elif self._pane == "releases":
                keys.append("[bold]enter[/bold] open release")
            else:
                keys.append("[bold]enter[/bold] inspect row")
        else:
            keys.append("[bold]r[/bold] load")
        keys.append("[bold]a[/bold] add to query")
        return keys

    def coach_flags(self) -> set[str]:
        """State the onboarding coach can check (``loaded``)."""
        return {"loaded"} if self._loaded else set()

    def action_load(self) -> None:
        if not self._metric_id:
            self.notify("No metric in Input Context", severity="warning")
            return
        self._filter_query = ""
        self._taxonomy_filter = None
        self.query_one("#assoc-filter", Input).value = ""
        # ``r`` forces a network refresh; pagination / filter reuse disk cache.
        self.load_metric(reset=True, reset_meta=True, refresh=True)
        self._observations_panel().ensure_loaded(refresh=True)

    def action_focus_filter(self) -> None:
        if not self._loaded:
            self.notify("Press r to load first", severity="warning")
            return
        self._focus_pane("entities")
        self.query_one("#assoc-filter", Input).focus()

    def action_leave_filter(self) -> None:
        filt = self.query_one("#assoc-filter", Input)
        if self.focused is filt:
            entities = self.query_one("#entities-list", ListView)
            entities.focus()
            # Highlight the top match so space collects it (instead of a warning).
            if entities.index is None and len(entities.children):
                entities.index = 0
            return
        # The screen binding replaces shell Esc; continue one level back.
        self.action_shell_escape()

    def action_cursor_down(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self._pane == "definition":
            table = self.query_one("#metric-taxonomies", DataTable)
            table.action_cursor_down()
            return
        if self._pane == "observations":
            self.query_one("#latest-obs-table", DataTable).action_cursor_down()
            return
        lv_id = "#releases-list" if self._pane == "releases" else "#entities-list"
        lv = self.query_one(lv_id, ListView)
        if hasattr(lv, "action_cursor_down"):
            lv.action_cursor_down()

    def action_cursor_up(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self._pane == "definition":
            table = self.query_one("#metric-taxonomies", DataTable)
            table.action_cursor_up()
            return
        if self._pane == "observations":
            self.query_one("#latest-obs-table", DataTable).action_cursor_up()
            return
        lv_id = "#releases-list" if self._pane == "releases" else "#entities-list"
        lv = self.query_one(lv_id, ListView)
        if hasattr(lv, "action_cursor_up"):
            lv.action_cursor_up()

    def _highlighted_entity(self) -> Optional[Entity]:
        child = self.query_one("#entities-list", ListView).highlighted_child
        if isinstance(child, EntityAssocRow):
            return child.entity
        return None

    def _highlighted_release(self) -> Optional[Release]:
        child = self.query_one("#releases-list", ListView).highlighted_child
        if isinstance(child, ReleaseAssocRow):
            return child.release
        return None

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "collect" and isinstance(self.focused, Input):
            return False
        return super().check_action(action, parameters)

    def action_collect_self(self) -> None:
        """Add this metric to a query, picking or creating the query."""
        if not self._metric_id:
            self.notify("No metric in Input Context", severity="warning")
            return
        if hasattr(self.app, "remember_label"):
            self.app.remember_label(self._metric_id, self._label or self._metric_id)
        add = getattr(self.app, "add_resource_to_query", None)
        if not callable(add):
            self.notify("Host cannot add this metric to a query", severity="error")
            return
        add("metric", self._metric_id)

    def action_collect(self) -> None:
        """Stage the highlighted entity associate."""
        if isinstance(self.focused, Input):
            return
        if self._pane != "entities":
            return
        entity = self._highlighted_entity() if self._loaded else None
        if entity is None:
            self.notify(
                "Highlight an entity, or press a to add this metric",
                severity="warning",
            )
            return
        added = stage_ids(
            self.workspace,
            self.app,
            entity=entity.id,
            labels={entity.id: entity.label or entity.id},
        )
        if not added:
            self.notify(f"{entity.id} already collected", severity="warning")
            return
        self.notify(f"Collected entity {entity.label or entity.id}")

    def action_confirm(self) -> None:
        if isinstance(self.focused, Input):
            self.action_leave_filter()
            return
        if self._pane == "definition":
            self._inspect_definition_row()
            return
        if self._pane == "observations":
            return
        if not self._loaded:
            self.notify("Press r to load entities first", severity="warning")
            return
        open_fn = getattr(self.app, "open_child_view", None)
        if self._pane == "releases":
            release = self._highlighted_release()
            if release is None:
                self.notify("No release highlighted", severity="warning")
                return
            if open_fn is None:
                self.notify("Host cannot open child views", severity="error")
                return
            if hasattr(self.app, "remember_label"):
                self.app.remember_label(release.id, release.label or release.id)
            open_fn(
                "release",
                context=focus_replace_context(
                    self._parent_overrides, release=[release.id]
                ),
                description=release.label or release.id,
            )
            return
        entity = self._highlighted_entity()
        if entity is None:
            self.notify("No entity highlighted", severity="warning")
            return
        if open_fn is None:
            self.notify("Host cannot open child views", severity="error")
            return
        open_fn(
            "entity",
            context=focus_replace_context(
                self._parent_overrides, entity=[entity.id]
            ),
            description=f"Entity {entity.label or entity.id}",
        )

    def _inspect_definition_row(self) -> None:
        focused = self.focused
        if not isinstance(focused, DataTable) or focused.id != "metric-taxonomies":
            return
        try:
            row_key = focused.coordinate_to_cell_key(
                focused.cursor_coordinate
            ).row_key
        except Exception:  # noqa: BLE001
            return
        self._open_taxonomy(row_key)

    def _open_taxonomy(self, row_key) -> None:  # noqa: ANN001
        tax_id = str(getattr(row_key, "value", row_key) or "")
        if not tax_id:
            return
        tax = next((t for t in self._taxonomies if t.id == tax_id), None)
        label = (tax.name if tax else None) or tax_id
        self._taxonomy_filter = tax_id
        self._filter_query = ""
        self.query_one("#assoc-filter", Input).value = ""
        self._focus_pane("entities")
        self.notify(f"Entities in {label}")
        self.load_metric(reset=True, reset_meta=False, refresh=False)

    @on(DataTable.RowSelected, "#metric-taxonomies")
    def on_taxonomy_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self._open_taxonomy(event.row_key)

    @on(ListView.Selected, "#entities-list")
    def on_entity_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, EntityAssocRow):
            self.action_confirm()

    @on(ListView.Selected, "#releases-list")
    def on_release_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, ReleaseAssocRow):
            self._pane = "releases"
            self.action_confirm()

    @on(ListView.Highlighted, "#entities-list")
    def on_entity_highlighted(self, event: ListView.Highlighted) -> None:
        if self.loading_more or not self.has_more:
            return
        list_view = self.query_one("#entities-list", ListView)
        if event.item is None:
            return
        index = list_view.index
        if index is None or index < len(self._entities) - 1:
            return
        self.loading_more = True
        self.page_offset = len(self._entities)
        self.load_metric(reset=False)

    @on(Input.Changed, "#assoc-filter")
    def on_filter_changed(self, event: Input.Changed) -> None:
        if not self._loaded:
            return
        self._filter_query = event.value
        if self._search_task:
            self._search_task.cancel()
        self._search_task = asyncio.create_task(self._debounced_search())

    @on(Input.Submitted, "#assoc-filter")
    def on_filter_submit(self) -> None:
        self.action_leave_filter()

    async def _debounced_search(self) -> None:
        try:
            await asyncio.sleep(SEARCH_DEBOUNCE_S)
            self.load_metric(reset=True, reset_meta=False)
        except asyncio.CancelledError:
            pass

    def _append_entities(self, entities: list[Entity]) -> None:
        list_view = self.query_one("#entities-list", ListView)
        freq = ""
        units = ""
        source = ""
        if self._metric_obj and self._metric_obj.variants:
            v = self._metric_obj.variants[0]
            freq = v.frequency or ""
            units = v.units or ""
            source = v.source or ""
        for ent in entities:
            if hasattr(self.app, "remember_label"):
                self.app.remember_label(ent.id, ent.label or ent.id)
            list_view.append(
                EntityAssocRow(
                    ent,
                    frequency=freq,
                    units=units,
                    source=source,
                )
            )

    def _show_releases(self, releases: list[Release]) -> None:
        self._releases = list(releases)
        rel_list = self.query_one("#releases-list", ListView)
        rel_list.clear()
        if not releases:
            rel_list.append(
                ListItem(
                    Label(
                        "[dim](no releases on recent observations)[/]",
                        markup=True,
                    )
                )
            )
        else:
            for release in releases:
                if hasattr(self.app, "remember_label"):
                    self.app.remember_label(
                        release.id, release.label or release.id
                    )
                rel_list.append(ReleaseAssocRow(release))
        self._refresh_tabs()

    def _update_status(self, query: str | None) -> None:
        status = self.query_one("#metric-status", Static)
        extra = "+" if self.has_more else ""
        bits: list[str] = []
        if self._taxonomy_filter:
            tax = next(
                (t for t in self._taxonomies if t.id == self._taxonomy_filter),
                None,
            )
            bits.append(f"taxonomy {tax.name if tax else self._taxonomy_filter}")
        if query:
            bits.append(f"“{query}”")
        qbit = (" · " + " · ".join(bits)) if bits else ""
        rel_bit = f" · {len(self._releases)} releases"
        if self._entities:
            status.update(
                f"{len(self._entities)}{extra} "
                f"entit{'y' if len(self._entities) == 1 else 'ies'}{qbit}{rel_bit}"
            )
        else:
            status.update(f"No entities{qbit}{rel_bit}")
        self._refresh_tabs()

    def _with_client_cache(self, refresh: bool, fn, /, *args, **kwargs):
        if refresh and hasattr(self.client, "uncached"):
            with self.client.uncached():
                return fn(*args, **kwargs)
        return fn(*args, **kwargs)

    @work(exclusive=True, group="metric-view")
    async def load_metric(
        self,
        *,
        reset: bool = True,
        reset_meta: bool = False,
        refresh: bool = False,
    ) -> None:
        metric_id = self._metric_id
        if not metric_id:
            self.loading_more = False
            return
        if reset:
            self.page_offset = 0
            self.has_more = False
            self.loading_more = False
        status = self.query_one("#metric-status", Static)
        status.update("Loading…" if reset or not self._loaded else "Loading more…")
        query = self._filter_query.strip() or None
        fetch_limit = page_fetch_limit(ASSOCIATES_PAGE)
        try:
            if reset_meta or not self._metric_meta_loaded:
                metric, raw, taxonomies, releases = await asyncio.gather(
                    asyncio.to_thread(
                        self._with_client_cache,
                        refresh,
                        self.client.get_metric,
                        metric_id,
                    ),
                    asyncio.to_thread(
                        self._with_client_cache,
                        refresh,
                        self.client.search_entities,
                        query,
                        metric=metric_id,
                        taxonomy=self._taxonomy_filter,
                        limit=fetch_limit,
                        offset=self.page_offset,
                    ),
                    asyncio.to_thread(
                        self._with_client_cache,
                        refresh,
                        self.client.get_metric_taxonomies,
                        metric_id,
                        TAXONOMIES_PAGE,
                        0,
                    ),
                    asyncio.to_thread(
                        self._with_client_cache,
                        refresh,
                        collect_associated_releases,
                        self.client,
                        metric=[metric_id],
                        limit=RELEASES_PAGE,
                    ),
                )
                if metric_id != self._metric_id:
                    self.loading_more = False
                    return
                label = metric.name or metric.id
                self._label = label
                self._taxonomies = list(taxonomies)
                if hasattr(self.app, "remember_label"):
                    self.app.remember_label(metric_id, label)
                note = ""
                ctx = self._resolved_input_context()
                if len(ctx.metric) > 1:
                    note = (
                        f"(+{len(ctx.metric) - 1} more metrics in Input Context; "
                        "showing first)"
                    )
                self._render_fields(
                    metric_id,
                    label,
                    note=note,
                    metric=metric,
                    taxonomies=self._taxonomies,
                )
                self._show_releases(list(releases or []))
                self._metric_meta_loaded = True
            else:
                raw = await asyncio.to_thread(
                    self._with_client_cache,
                    refresh,
                    self.client.search_entities,
                    query,
                    metric=metric_id,
                    taxonomy=self._taxonomy_filter,
                    limit=fetch_limit,
                    offset=self.page_offset,
                )
                if metric_id != self._metric_id:
                    self.loading_more = False
                    return
            entities, has_more = take_page(raw, ASSOCIATES_PAGE)
        except Exception as exc:
            status.update(f"Could not load metric: {exc}")
            self.loading_more = False
            return

        if reset:
            self._entities = []
            self.query_one("#entities-list", ListView).clear()
        self._entities.extend(entities)
        self.has_more = has_more
        self._loaded = True
        self.loading_more = False
        self._append_entities(entities)
        self._update_status(query)
        self.refresh_footer()


def create_metric_screen(client, workspace, input_context=None, pane=None, **kwargs):
    return MetricScreen(client, workspace, input_context=input_context, pane=pane)


METRIC_VIEW = register(
    ActionSpec(
        id="metric",
        name="Metric",
        description=(
            "Inspect a focused metric (description, variants, taxonomies, "
            "covered entities, and releases). Idle until load (r); / searches "
            "entities; j/k loads more at the end of the list."
        ),
        create_screen=create_metric_screen,
        arguments=(),
        bindings=(
            ActionBinding(
                "r",
                "load",
                "Load metric details, covered entities, and releases",
            ),
            ActionBinding("/", "focus_filter", "Search entities for this metric"),
            ActionBinding(
                "tab",
                "cycle_pane",
                "Switch definition / observations / entities / releases",
            ),
            ActionBinding("j / k", "cursor", "Move in the active list"),
            ActionBinding(
                "enter",
                "confirm",
                "Open chart for entity, or open highlighted release",
            ),
            ActionBinding(
                "a",
                "collect_self",
                "Add this metric to a query",
            ),
            ActionBinding(
                "space",
                "collect",
                "Collect the highlighted entity",
            ),
        ),
        example=":add metric",
    )
)
