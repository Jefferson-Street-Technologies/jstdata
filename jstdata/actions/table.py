"""Table View — latest-value comparison over Input Context.

Idle until an explicit load (``r``). Tab toggles row vs column focus; Enter
drills into the focused entity (row mode) or metric (column mode).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Literal, Optional

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Label, ListItem, ListView, Static

from ..client import JSTDataClient
from ..investigation.analytical import (
    AnalyticalConfig,
    AnalyticalKind,
    Population,
    build_period_matrix,
    check_series_compatibility,
    explain_block,
    resolve_population,
)
from ..investigation.model import (
    Query,
    ResearchContext,
    Workspace,
    focus_replace_context,
)
from ..models import PreviewRow, TimeSeries
from .base import (
    ActionArgument,
    ActionBinding,
    ActionSpec,
    label_for,
    register,
)
from ..investigation.ui_primitives import ActionButton
from .chart import (
    format_compact,
    last_observation_release_id,
    last_observation_value,
    pick_entity,
)
from .drill import DrillDownModal, DrillOption
from .screen import BaseScreen

NAME_WIDTH = 20
COL_WIDTH = 8  # short headers; full metric name lives in the focus strip

FocusMode = Literal["row", "column"]


@dataclass
class TableRow:
    entity_id: str
    entity_label: str
    values: dict[str, Optional[float]] = field(default_factory=dict)
    series_by_metric: dict[str, str] = field(default_factory=dict)
    release_by_metric: dict[str, str] = field(default_factory=dict)


class EntityTableRow(ListItem):
    """One entity row as discrete cells so a column can be painted."""

    def __init__(
        self,
        row: TableRow,
        metric_ids: list[str],
        *,
        name_width: int,
        col_width: int,
        focus_mode: FocusMode,
        col_index: int,
    ) -> None:
        super().__init__()
        self.row = row
        self.metric_ids = metric_ids
        self.name_width = name_width
        self.col_width = col_width
        self.focus_mode = focus_mode
        self.col_index = col_index

    def compose(self) -> ComposeResult:
        name = (self.row.entity_label or self.row.entity_id)[: self.name_width]
        with Horizontal(classes="table-row"):
            yield Label(f"{name:<{self.name_width}}", classes="cell cell-entity")
            for i, mid in enumerate(self.metric_ids):
                val = self.row.values.get(mid)
                raw = format_compact(val) if val is not None else "—"
                classes = "cell cell-metric"
                if self.focus_mode == "column" and i == self.col_index:
                    classes += " col-focus"
                yield Label(raw.rjust(self.col_width), classes=classes)


class TableScreen(BaseScreen):
    """Latest comparison table. No query until the user loads."""

    BINDINGS = [
        Binding("r", "load", "Load", key_display="r"),
        Binding("enter", "confirm", "Drill down", priority=True),
        Binding("tab", "cycle_focus", "Row/column focus", priority=True),
        Binding(
            "shift+tab",
            "cycle_focus_reverse",
            "Focus reverse",
            show=False,
            priority=True,
        ),
        Binding("j", "cursor_down", "Down / next metric", show=False),
        Binding("k", "cursor_up", "Up / prev metric", show=False),
        Binding("h", "cursor_left", "Prev metric", show=False),
        Binding("l", "cursor_right", "Next metric", show=False),
        Binding("left", "cursor_left", "Prev metric", show=False),
        Binding("right", "cursor_right", "Next metric", show=False),
        Binding("space", "collect", "Collect onto query", show=False),
        Binding("1", "kind_cs", "CS", show=False),
        Binding("2", "kind_ts", "TS", show=False),
        Binding("3", "kind_mm", "MM", show=False),
    ]

    DEFAULT_CSS = """
    #table-body {
        height: 1fr;
    }
    .pane-container {
        border: solid #222;
        background: #0f0f0f;
        height: 1fr;
    }
    .pane-header {
        background: #1a1a1a;
        color: #4ade80;
        padding: 0 1;
        text-style: bold;
        height: 1;
    }
    #kind-tabs {
        height: 1;
        padding: 0 1;
        background: #111;
        border-bottom: solid #333;
    }
    #table-meta {
        color: #888;
        padding: 0 1;
        height: 1;
    }
    #table-status {
        color: #888;
        padding: 0 1;
        height: 1;
    }
    #focus-strip {
        color: #e0e0e0;
        padding: 0 1;
        height: 1;
        background: #111;
        border-left: tall #4ade80;
    }
    #col-header-row {
        height: 1;
        background: #1a1a1a;
        border-bottom: solid #333;
        padding: 0 0;
        width: 100%;
    }
    .table-row {
        height: 1;
        width: 100%;
        layout: horizontal;
    }
    .cell {
        height: 1;
        padding: 0 1;
        color: #e0e0e0;
    }
    .cell-entity {
        width: 22;
        color: #c0c0c0;
    }
    .cell-metric {
        width: 10;
        text-align: right;
        color: #a3a3a3;
    }
    .cell-head {
        color: #888;
        text-style: bold;
    }
    .col-focus {
        background: #4ade80;
        color: #0a0a0a;
        text-style: bold;
    }
    .cell-head.col-focus {
        background: #4ade80;
        color: #0a0a0a;
        text-style: bold;
    }
    #table-list {
        height: 1fr;
        background: #0f0f0f;
    }
    ListView > ListItem,
    ListView > ListItem:hover {
        background: transparent;
        color: #e0e0e0;
        padding: 0;
    }
    /* Row mode: whole-row highlight. Column mode: mute it so the green column wins. */
    ListView > ListItem.--highlight {
        background: #1a3a2a;
    }
    TableScreen.-focus-column ListView > ListItem.--highlight {
        background: #121212;
    }
    TableScreen.-focus-column ListView > ListItem.--highlight .cell-entity {
        color: #888;
    }
    TableScreen.-focus-column #focus-strip {
        background: #163324;
    }
    """

    def __init__(
        self,
        client: JSTDataClient,
        workspace: Workspace,
        *,
        input_context: Optional[ResearchContext] = None,
        sort_by: Optional[str] = None,
        config_id: Optional[str] = None,
        kind: Optional[str] = None,
        query_id: Optional[int] = None,
        **kwargs,
    ) -> None:
        super().__init__()
        self.client = client
        self.workspace = workspace
        self._input_context = input_context
        self.sort_by = sort_by if sort_by in (None, "id", "value") else None
        self.config_id = config_id
        self.kind: AnalyticalKind = (
            kind
            if kind in {"cross_section", "time_series", "multi_metric"}
            else "cross_section"
        )  # type: ignore[assignment]
        self.query_id = int(query_id) if query_id is not None else None
        self._rows: list[TableRow] = []
        self._metric_ids: list[str] = []  # column ids (metrics or entities)
        self._row_axis: str = "entity"  # entity | period
        self._col_axis: str = "metric"  # metric | entity
        self._loaded = False
        self._blocked: bool = False
        self._block_message: str = ""
        self._parent_overrides: Optional[ResearchContext] = None
        self._focus_mode: FocusMode = "row"
        self._col_index: int = 0
        # (metric_id, entity_id) → PreviewRow from cheap /preview (cached).
        self._preview: dict[tuple[str, str], PreviewRow] = {}
        self._preview_loaded = False
        self._preview_error: Optional[str] = None

    def _analytical_config(self) -> Optional[AnalyticalConfig]:
        """Resolve Session AnalyticalConfig when the host exposes one."""
        fn = getattr(self.app, "analytical_config_for_table", None)
        if callable(fn):
            try:
                cfg = fn(self.config_id)
            except Exception:
                cfg = None
            if isinstance(cfg, AnalyticalConfig):
                self.kind = cfg.kind
                self.query_id = cfg.query_id
                return cfg
        return None

    def _bound_query(self) -> Optional[Query]:
        cfg = self._analytical_config()
        qid = self.query_id or (cfg.query_id if cfg else None)
        fn = getattr(self.app, "analytical_query_for_table", None)
        if callable(fn) and qid is not None:
            try:
                q = fn(qid)
            except Exception:
                q = None
            if isinstance(q, Query):
                return q
        return None

    def _population(self) -> Optional[Population]:
        cfg = self._analytical_config()
        query = self._bound_query()
        if cfg is not None and query is not None:
            try:
                return resolve_population(cfg, query)
            except Exception:
                return None
        return None

    def _resolved_input_context(self) -> ResearchContext:
        # Prefer named-query population; fall back to Input Context / workspace.
        pop = self._population()
        if pop is not None and not pop.is_empty():
            return pop.to_research_context()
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

    def _header_title(self) -> str:
        titles = {
            "cross_section": "TABLE // CROSS-SECTION (LATEST)",
            "time_series": "TABLE // TIME SERIES",
            "multi_metric": "TABLE // MULTI-METRIC",
        }
        return titles.get(self.kind, "TABLE")

    def compose_body(self) -> ComposeResult:
        with Vertical(id="table-body"):
            with Vertical(classes="pane-container"):
                yield Label(
                    self._header_title(),
                    classes="pane-header",
                    id="table-header",
                )
                with Horizontal(id="kind-tabs"):
                    yield ActionButton(
                        "Cross-section",
                        action_id="cross_section",
                        shortcut="1",
                        variant="tab",
                        id="kind-cs",
                    )
                    yield ActionButton(
                        "Time series",
                        action_id="time_series",
                        shortcut="2",
                        variant="tab",
                        id="kind-ts",
                    )
                    yield ActionButton(
                        "Multi-metric",
                        action_id="multi_metric",
                        shortcut="3",
                        variant="tab",
                        id="kind-mm",
                    )
                yield Static("", id="table-meta")
                yield Static(
                    "Idle — press [bold]r[/bold] to load",
                    id="table-status",
                    markup=True,
                )
                yield Static("", id="focus-strip", markup=True)
                yield Horizontal(id="col-header-row")
                yield ListView(id="table-list")

    def on_mount(self) -> None:
        super().on_mount()
        cfg = self._analytical_config()
        if cfg is not None:
            self.kind = cfg.kind
            self.query_id = cfg.query_id
        try:
            self.query_one("#table-header", Label).update(self._header_title())
        except Exception:
            pass
        self._paint_kind_tabs()
        action = None
        inv = getattr(self.app, "investigation", None)
        active = getattr(self.app, "active", None)
        if inv is not None and active is not None:
            try:
                action = inv.get_action(active.action)
            except Exception:
                action = None
        if action is not None:
            self._parent_overrides = action.context
        self._render_idle_chrome()
        self.query_one("#table-list", ListView).focus()
        # Cheap coverage only — never auto-run /query.
        self.load_preview()

    def _paint_kind_tabs(self) -> None:
        mapping = {
            "cross_section": "#kind-cs",
            "time_series": "#kind-ts",
            "multi_metric": "#kind-mm",
        }
        for kind, selector in mapping.items():
            try:
                btn = self.query_one(selector, ActionButton)
            except Exception:
                continue
            btn.set_class(kind == self.kind, "-active")

    def _switch_kind(self, kind: AnalyticalKind) -> None:
        if kind == self.kind:
            return
        fn = getattr(self.app, "switch_research_table_kind", None)
        if not callable(fn):
            self.notify("Cannot switch analytical kind", severity="warning")
            return
        fn(kind, query_id=self.query_id, config_id=self.config_id)

    def action_kind_cs(self) -> None:
        self._switch_kind("cross_section")

    def action_kind_ts(self) -> None:
        self._switch_kind("time_series")

    def action_kind_mm(self) -> None:
        self._switch_kind("multi_metric")

    @on(ActionButton.Pressed)
    def _kind_tab_pressed(self, event: ActionButton.Pressed) -> None:
        if event.button_id not in {
            "cross_section",
            "time_series",
            "multi_metric",
        }:
            return
        event.stop()
        self._switch_kind(event.button_id)  # type: ignore[arg-type]

    def footer_action_keys(self) -> list[str]:
        keys = ["[bold]r[/bold] load values"]
        if self._loaded:
            keys.append("[bold]tab[/bold] row/col")
            keys.append("[bold]enter[/bold] drill")
            keys.append("[bold]space[/bold] collect")
        return keys

    def _coverage_summary(self, ctx: ResearchContext) -> str:
        if self._preview_error:
            return f"preview error: {self._preview_error}"
        if not self._preview_loaded:
            return "coverage pending…"
        if not ctx.metric or not ctx.entity:
            return "coverage n/a (need metric + entity)"
        total = len(ctx.metric) * len(ctx.entity)
        hit = len(self._preview)
        return f"coverage {hit}/{total} pairs have series"

    def _render_idle_chrome(self) -> None:
        ctx = self._resolved_input_context()
        bits = [self.kind.replace("_", "-")]
        if self.query_id is not None:
            bits.append(f"query #{self.query_id}")
        if ctx.entity:
            bits.append(f"{len(ctx.entity)} ent")
        if ctx.metric:
            bits.append(f"{len(ctx.metric)} met")
        if ctx.series:
            bits.append(f"{len(ctx.series)} ser")
        if ctx.taxonomy:
            bits.append(f"tax {ctx.taxonomy}")
        self.query_one("#table-meta", Static).update(" · ".join(bits))
        if not self._loaded:
            if self._bound_query() is None and self.config_id:
                self.query_one("#table-status", Static).update(
                    "No named query bound — open Table from Research + "
                    "and pick a query"
                )
            else:
                cover = self._coverage_summary(ctx)
                self.query_one("#table-status", Static).update(
                    f"Idle — press [bold]r[/bold] to load · {cover}",
                )
            self.query_one("#focus-strip", Static).update("")
            self._clear_header_row()

    def action_load(self) -> None:
        self.load_table()

    @work(exclusive=True, group="table-preview")
    async def load_preview(self) -> None:
        """Hydrate metric×entity coverage via /preview (no /query)."""
        ctx = self._resolved_input_context()
        if not ctx.metric or not ctx.entity:
            self._preview = {}
            self._preview_loaded = True
            self._preview_error = None
            if not self._loaded:
                self._render_idle_chrome()
            return
        try:
            rows = await asyncio.to_thread(
                self.client.preview,
                metric=list(ctx.metric),
                entity=list(ctx.entity),
                limit=min(50, max(1, len(ctx.metric) * len(ctx.entity))),
                offset=0,
            )
        except Exception as exc:
            self._preview = {}
            self._preview_loaded = True
            self._preview_error = str(exc)
            if not self._loaded:
                self._render_idle_chrome()
            return
        self._preview = {(r.metric_id, r.entity_id): r for r in rows}
        self._preview_loaded = True
        self._preview_error = None
        if not self._loaded:
            self._render_idle_chrome()

    def _clear_blocked_state(self) -> None:
        self._blocked = False
        self._block_message = ""
        self._rows = []
        self._metric_ids = []
        self._loaded = False

    def _show_blocked(self, message: str) -> None:
        self._blocked = True
        self._block_message = message
        self._rows = []
        self._metric_ids = []
        self._loaded = False
        self._col_index = 0
        self._focus_mode = "row"
        self._clear_header_row()
        listing = self.query_one("#table-list", ListView)
        listing.clear()
        for line in message.splitlines() or [message]:
            listing.append(ListItem(Label(line)))
        status = self.query_one("#table-status", Static)
        status.update("Blocked — resolve frequency/units, then press r")
        self.refresh_footer()

    @work(exclusive=True, group="table")
    async def load_table(self) -> None:
        cfg = self._analytical_config()
        if cfg is not None:
            self.kind = cfg.kind
            self.query_id = cfg.query_id
        ctx = self._resolved_input_context()
        status = self.query_one("#table-status", Static)
        if self.config_id and self._bound_query() is None:
            status.update(
                "Named query required — add metrics/entities to a query first"
            )
            return
        if ctx.is_empty() and not ctx.taxonomy:
            status.update(
                "Nothing to query — add metrics/entities to the named query"
            )
            return
        if self.kind == "time_series" and not ctx.metric:
            status.update("Time series needs one metric on the query")
            return
        if self.kind == "multi_metric" and not ctx.entity:
            status.update("Multi-metric needs one entity on the query")
            return

        status.update("Loading values…")
        tail = 1
        if self.kind in {"time_series", "multi_metric"}:
            tail = cfg.history_tail if cfg else 24
        kwargs: dict = {"tail": tail}
        if ctx.metric:
            kwargs["metric"] = (
                list(ctx.metric[:1])
                if self.kind == "time_series"
                else list(ctx.metric)
            )
        if ctx.entity:
            kwargs["entity"] = (
                list(ctx.entity[:1])
                if self.kind == "multi_metric"
                else list(ctx.entity)
            )
        if ctx.series:
            kwargs["series"] = list(ctx.series)
        if ctx.taxonomy:
            kwargs["taxonomy"] = ctx.taxonomy
        # Frequency lives on AnalyticalConfig / Query — not ResearchContext.
        freq = None
        if cfg is not None and cfg.frequency and cfg.frequency != "?":
            freq = cfg.frequency
        else:
            query = self._bound_query()
            if (
                query is not None
                and query.frequency
                and query.frequency != "?"
            ):
                freq = query.frequency
        if freq:
            kwargs["frequency"] = freq
        if self.sort_by and self.kind == "cross_section":
            kwargs["sort_by"] = self.sort_by
        try:
            series_list = await asyncio.to_thread(self.client.query, **kwargs)
        except Exception as exc:
            status.update(f"Error: {exc}")
            return
        report = check_series_compatibility(series_list, config=cfg)
        if report.blocked:
            self._show_blocked(explain_block(report))
            return
        self._clear_blocked_state()
        if self.kind == "cross_section":
            self._row_axis = "entity"
            self._col_axis = "metric"
            self._rows, self._metric_ids = self._build_rows(series_list, ctx)
        elif self.kind == "time_series":
            self._row_axis = "period"
            self._col_axis = "entity"
            self._rows, self._metric_ids = self._build_period_rows(
                series_list,
                column_ids=list(ctx.entity),
                column_mode="entity",
                max_periods=tail,
            )
        else:
            self._row_axis = "period"
            self._col_axis = "metric"
            self._rows, self._metric_ids = self._build_period_rows(
                series_list,
                column_ids=list(ctx.metric),
                column_mode="metric",
                max_periods=tail,
            )
        self._loaded = True
        self._col_index = 0
        self._focus_mode = "row"
        try:
            self.query_one("#table-header", Label).update(self._header_title())
        except Exception:
            pass
        self._rebuild_list()
        self._refresh_focus_chrome()
        cover = self._coverage_summary(ctx)
        status.update(
            f"{len(self._rows)} rows · {len(self._metric_ids)} cols · {cover}"
        )
        self.refresh_footer()

    def _build_period_rows(
        self,
        series_list: list[TimeSeries],
        *,
        column_ids: list[str],
        column_mode: str,
        max_periods: int,
    ) -> tuple[list[TableRow], list[str]]:
        labels = self._labels()
        periods, values = build_period_matrix(
            series_list,
            column_ids=column_ids,
            column_mode=column_mode,  # type: ignore[arg-type]
            max_periods=max_periods,
        )
        cols = list(column_ids) if column_ids else []
        if not cols:
            # Discover columns from values.
            seen: list[str] = []
            for bucket in values.values():
                for cid in bucket:
                    if cid not in seen:
                        seen.append(cid)
            cols = seen
        rows: list[TableRow] = []
        for period in periods:
            bucket = values.get(period, {})
            row = TableRow(
                entity_id=period,
                entity_label=period,
                values={c: bucket.get(c) for c in cols},
            )
            rows.append(row)
            if column_mode == "entity":
                for c in cols:
                    if c not in labels and hasattr(self.app, "remember_label"):
                        pass
        return rows, cols

    def _build_rows(
        self, series_list: list[TimeSeries], ctx: ResearchContext
    ) -> tuple[list[TableRow], list[str]]:
        labels = self._labels()
        metric_order = list(ctx.metric) if ctx.metric else []
        seen_metrics: list[str] = list(metric_order)
        by_entity: dict[str, TableRow] = {}

        prefer = set(ctx.entity) if ctx.entity else None
        for ts in series_list:
            mid = ts.series.metric_id or ""
            if mid and mid not in seen_metrics:
                seen_metrics.append(mid)
            entity = pick_entity(ts.series.entities, prefer)
            if entity is None:
                continue
            eid = entity.id
            if eid not in by_entity:
                by_entity[eid] = TableRow(
                    entity_id=eid,
                    entity_label=labels.get(eid) or entity.label or eid,
                )
            row = by_entity[eid]
            if mid:
                row.values[mid] = last_observation_value(ts)
                row.series_by_metric[mid] = ts.series.id
                rid = last_observation_release_id(ts)
                if rid:
                    row.release_by_metric[mid] = rid
            if hasattr(self.app, "remember_label"):
                self.app.remember_label(eid, row.entity_label)

        if ctx.entity:
            ordered = [by_entity[e] for e in ctx.entity if e in by_entity]
            for eid, row in by_entity.items():
                if eid not in ctx.entity:
                    ordered.append(row)
        else:
            ordered = list(by_entity.values())

        if self.sort_by == "value" and seen_metrics:
            key_metric = seen_metrics[0]

            def sort_key(r: TableRow) -> float:
                v = r.values.get(key_metric)
                return float("-inf") if v is None else v

            ordered.sort(key=sort_key, reverse=True)

        return ordered, seen_metrics

    def _active_metric_id(self) -> Optional[str]:
        if not self._metric_ids:
            return None
        if self._col_index < 0 or self._col_index >= len(self._metric_ids):
            return None
        return self._metric_ids[self._col_index]

    def _short_metric_header(self, metric_id: str) -> str:
        return metric_id[:COL_WIDTH].rjust(COL_WIDTH)

    def _clear_header_row(self) -> None:
        header = self.query_one("#col-header-row", Horizontal)
        header.remove_children()

    def _rebuild_header_row(self) -> None:
        header = self.query_one("#col-header-row", Horizontal)
        header.remove_children()
        row_label = "PERIOD" if self._row_axis == "period" else "ENTITY"
        header.mount(
            Label(
                f"{row_label:<{NAME_WIDTH}}",
                classes="cell cell-entity cell-head",
            )
        )
        for i, mid in enumerate(self._metric_ids):
            classes = "cell cell-metric cell-head"
            if self._focus_mode == "column" and i == self._col_index:
                classes += " col-focus"
            header.mount(
                Label(self._short_metric_header(mid), classes=classes)
            )

    def _apply_focus_mode_class(self) -> None:
        self.set_class(self._focus_mode == "column", "-focus-column")
        self.set_class(self._focus_mode == "row", "-focus-row")

    def _refresh_focus_chrome(self) -> None:
        if not self._loaded:
            return
        self._apply_focus_mode_class()
        n = len(self._rows)
        m = len(self._metric_ids)
        mode = self._focus_mode.upper()
        self.query_one("#table-header", Label).update(f"TABLE // {mode}")
        self.query_one("#table-status", Static).update(
            f"{n} rows · {m} metrics · focus={self._focus_mode} · tail=1"
        )
        strip = self.query_one("#focus-strip", Static)
        if self._focus_mode == "row":
            row = self._highlighted_row()
            if row is None:
                strip.update("[bold]row[/bold]  —")
            else:
                strip.update(
                    f"[bold]row[/bold]  {row.entity_label or row.entity_id}  "
                    f"[dim]{row.entity_id}[/dim]"
                )
        else:
            mid = self._active_metric_id()
            if mid is None:
                strip.update("[bold]column[/bold]  —")
            else:
                label = label_for(self._labels(), mid)
                if label and label != mid:
                    strip.update(
                        f"[bold]column[/bold]  {mid}  [dim]{label}[/dim]"
                    )
                else:
                    strip.update(f"[bold]column[/bold]  {mid}")
        self._rebuild_header_row()

    def _rebuild_list(self) -> None:
        list_view = self.query_one("#table-list", ListView)
        prev_index = list_view.index
        list_view.clear()
        for row in self._rows:
            list_view.append(
                EntityTableRow(
                    row,
                    self._metric_ids,
                    name_width=NAME_WIDTH,
                    col_width=COL_WIDTH,
                    focus_mode=self._focus_mode,
                    col_index=self._col_index,
                )
            )
        if self._rows and prev_index is not None:
            list_view.index = min(prev_index, len(self._rows) - 1)
        self._refresh_focus_chrome()

    def _highlighted_row(self) -> Optional[TableRow]:
        child = self.query_one("#table-list", ListView).highlighted_child
        if isinstance(child, EntityTableRow):
            return child.row
        return None

    def _entity_drill_option(self, row: TableRow) -> DrillOption:
        return DrillOption(
            title=f"Entity · {row.entity_label or row.entity_id}",
            detail="Metadata and relationships",
            action_type="entity",
            context=focus_replace_context(
                self._parent_overrides, entity=[row.entity_id]
            ),
            description=f"Entity {row.entity_label or row.entity_id}",
        )

    def _metric_drill_option(self, metric_id: str) -> DrillOption:
        labels = self._labels()
        mlabel = labels.get(metric_id) or metric_id
        return DrillOption(
            title=f"Metric · {mlabel}",
            detail=metric_id,
            action_type="metric",
            context=focus_replace_context(
                self._parent_overrides, metric=[metric_id]
            ),
            description=f"Metric {mlabel}",
        )

    def _release_drill_option(
        self, row: TableRow, metric_id: str, release_id: str
    ) -> DrillOption:
        labels = self._labels()
        mlabel = labels.get(metric_id) or metric_id
        value = row.values.get(metric_id)
        detail = f"{row.entity_label or row.entity_id} · {mlabel}"
        if value is not None:
            detail = f"{detail} · {format_compact(value)}"
        return DrillOption(
            title=f"Release · {release_id}",
            detail=detail,
            action_type="release",
            context=focus_replace_context(
                self._parent_overrides,
                entity=[row.entity_id],
                metric=[metric_id],
                release=[release_id],
            ),
            description=f"Release {release_id}",
        )

    def _drill_options(self) -> list[DrillOption]:
        """Entity / metric / release options for the focused cell."""
        row = self._highlighted_row()
        mid = self._active_metric_id()
        options: list[DrillOption] = []
        if self._focus_mode == "column":
            if mid is not None:
                options.append(self._metric_drill_option(mid))
            if row is not None and mid is not None:
                rid = row.release_by_metric.get(mid)
                if rid:
                    options.append(self._release_drill_option(row, mid, rid))
            return options
        if row is None:
            return []
        options.append(self._entity_drill_option(row))
        if mid is not None:
            options.append(self._metric_drill_option(mid))
            rid = row.release_by_metric.get(mid)
            if rid:
                options.append(self._release_drill_option(row, mid, rid))
        return options

    def action_collect(self) -> None:
        row = self._highlighted_row()
        mid = self._active_metric_id()
        entity_id = None
        metric_id = None
        remember = getattr(self.app, "remember_label", None)
        if row is not None:
            entity_id = row.entity_id
            if callable(remember):
                remember(entity_id, row.entity_label or entity_id)
        if mid is not None:
            metric_id = mid
            if callable(remember):
                remember(mid, label_for(self._labels(), mid))
        if self._focus_mode == "column":
            if metric_id is None:
                self.notify("No metric column to collect", severity="warning")
                return
        elif entity_id is None:
            self.notify("No row to collect", severity="warning")
            return
        collect = getattr(self.app, "_collect_resource", None)
        if not callable(collect):
            self.notify("Cannot collect onto query", severity="warning")
            return
        if self._focus_mode == "column" and metric_id is not None:
            collect("metric", metric_id)
        elif entity_id is not None:
            collect("entity", entity_id)
        if (
            self._focus_mode != "column"
            and metric_id is not None
            and callable(collect)
        ):
            collect("metric", metric_id)

    def action_confirm(self) -> None:
        # Assistant proposal pending — Enter means accept, not drill.
        accept = getattr(self, "action_assistant_accept", None)
        if callable(accept) and getattr(self, "_assistant_has_pending", lambda: False)():
            accept()
            return
        if not self._loaded:
            self.notify("Press r to load before drilling down", severity="warning")
            return
        options = self._drill_options()
        if not options:
            if self._focus_mode == "column":
                self.notify("No metric column to drill into", severity="warning")
            else:
                self.notify("No row highlighted", severity="warning")
            return
        if len(options) == 1:
            self._open_drill_option(options[0])
            return
        heading = (
            "DRILL · column"
            if self._focus_mode == "column"
            else "DRILL · row"
        )
        self.app.push_screen(
            DrillDownModal(options, heading=heading),
            self._on_drill_chosen,
        )

    def _on_drill_chosen(self, option: DrillOption | None) -> None:
        if option is None:
            return
        self.app.call_later(self._open_drill_option, option)

    def _open_drill_option(self, option: DrillOption) -> None:
        open_fn = getattr(self.app, "open_child_view", None)
        if open_fn is None:
            self.notify("Host cannot open child views", severity="error")
            return
        open_fn(
            option.action_type,
            context=option.context,
            args=dict(option.args),
            description=option.description,
        )

    def action_cycle_focus(self) -> None:
        if not self._loaded:
            return
        self._focus_mode = "column" if self._focus_mode == "row" else "row"
        self._rebuild_list()
        self.refresh_footer()

    def action_cycle_focus_reverse(self) -> None:
        self.action_cycle_focus()

    def _move_column(self, delta: int) -> None:
        if not self._metric_ids:
            return
        self._col_index = (self._col_index + delta) % len(self._metric_ids)
        self._rebuild_list()

    def action_cursor_down(self) -> None:
        if self._focus_mode == "column":
            self._move_column(+1)
            return
        lv = self.query_one("#table-list", ListView)
        if hasattr(lv, "action_cursor_down"):
            lv.action_cursor_down()
        self._refresh_focus_chrome()

    def action_cursor_up(self) -> None:
        if self._focus_mode == "column":
            self._move_column(-1)
            return
        lv = self.query_one("#table-list", ListView)
        if hasattr(lv, "action_cursor_up"):
            lv.action_cursor_up()
        self._refresh_focus_chrome()

    def action_cursor_left(self) -> None:
        if not self._loaded or not self._metric_ids:
            return
        if self._focus_mode != "column":
            self._focus_mode = "column"
        self._move_column(-1)
        self.refresh_footer()

    def action_cursor_right(self) -> None:
        if not self._loaded or not self._metric_ids:
            return
        if self._focus_mode != "column":
            self._focus_mode = "column"
        self._move_column(+1)
        self.refresh_footer()

    @on(ListView.Highlighted, "#table-list")
    def on_row_highlighted(self, event: ListView.Highlighted) -> None:
        if self._loaded and self._focus_mode == "row":
            self._refresh_focus_chrome()


def create_table_screen(
    client,
    workspace,
    input_context=None,
    sort_by=None,
    config_id=None,
    kind=None,
    query_id=None,
    **kwargs,
):
    return TableScreen(
        client,
        workspace,
        input_context=input_context,
        sort_by=sort_by,
        config_id=config_id,
        kind=kind,
        query_id=query_id,
    )


TABLE = register(
    ActionSpec(
        id="table",
        name="Table",
        description=(
            "Analytical table over a named query (cross_section, time_series, "
            "or multi_metric). Hard-blocks mixed frequency/units. Press r to load."
        ),
        create_screen=create_table_screen,
        arguments=(
            ActionArgument(
                name="sort_by",
                type="string",
                description="Query sort: id (default) or value (rank-like)",
                choices=("id", "value"),
            ),
            ActionArgument(
                name="config_id",
                type="string",
                description="Session AnalyticalConfig id",
            ),
            ActionArgument(
                name="kind",
                type="string",
                description="cross_section | time_series | multi_metric",
                choices=("cross_section", "time_series", "multi_metric"),
            ),
            ActionArgument(
                name="query_id",
                type="integer",
                description="Named query id (population source)",
            ),
        ),
        bindings=(
            ActionBinding("r", "load", "Load values for the bound named query"),
            ActionBinding("tab", "cycle_focus", "Toggle row vs column focus"),
            ActionBinding(
                "h / l · ←/→ · j/k",
                "columns",
                "Move metric column (column mode; j/k also move columns)",
            ),
            ActionBinding(
                "enter",
                "confirm",
                "Drill into entity, metric, or release for the focused cell",
            ),
            ActionBinding(
                "space",
                "collect",
                "Collect focused entity and metric into the workspace",
            ),
        ),
        example=':add table --args \'{"sort_by":"value"}\'',
    )
)
