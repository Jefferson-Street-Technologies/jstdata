"""Reactive Research tables, plus the legacy workspace table action."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from datetime import date
from math import isfinite
from typing import Literal, Optional

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import (
    Button,
    DataTable,
    Input,
    Select,
    Static,
)
from textual.worker import get_current_worker

from ..client import JSTDataClient
from ..investigation.analytical import (
    AnalyticalConfig,
    AnalyticalKind,
    evaluate_table,
)
from ..investigation.model import (
    Query,
    ResearchContext,
    Workspace,
    focus_replace_context,
)
from .base import (
    ActionArgument,
    ActionBinding,
    ActionSpec,
    label_for,
    register,
)
from .chart import format_compact
from .drill import DrillDownModal, DrillOption
from .screen import BaseScreen

COL_WIDTH = 8  # short headers; full metric name lives in the focus strip

FocusMode = Literal["row", "column"]
_LAYOUTS = [
    ("Cross-section", "cross_section"),
    ("Time series", "time_series"),
    ("Multi-metric", "multi_metric"),
]
_NO_SELECTION = getattr(Select, "NULL", Select.BLANK)


@dataclass
class TableRow:
    entity_id: str
    entity_label: str
    values: dict[str, Optional[float]] = field(default_factory=dict)
    series_by_metric: dict[str, str] = field(default_factory=dict)
    release_by_metric: dict[str, str] = field(default_factory=dict)


class TableScreen(BaseScreen):
    """Query comparison that keeps view edits separate from the named query."""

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
    #research-controls, #research-values {
        height: 3;
        background: $boost;
    }
    #research-controls Select, #research-values Select {
        min-width: 10;
        width: 1fr;
    }
    #research-controls Input { width: 14; }
    #research-values Input { width: 8; }
    #research-controls Button, #research-values Button {
        min-width: 0;
        width: auto;
        padding: 0 1;
    }
    #research-chart, #research-grid { height: 1fr; }
    #research-chart { display: none; }
    #research-chart-text { padding: 0 1; }
    #research-result {
        height: auto;
        max-height: 4;
        padding: 0 1;
        color: $text-muted;
    }
    #focus-strip {
        color: #e0e0e0;
        padding: 0 1;
        height: 1;
        background: #111;
        border-left: tall #4ade80;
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
        config: Optional[AnalyticalConfig] = None,
        **kwargs,
    ) -> None:
        super().__init__()
        self.client = client
        self.workspace = workspace
        self._input_context = input_context
        self.sort_by = sort_by if sort_by in (None, "id", "value") else None
        self._view_config = replace(config) if config is not None else None
        self.config_id = config.id if config is not None else config_id
        self.kind: AnalyticalKind = (
            config.kind
            if config is not None
            else (
                kind
                if kind in {"cross_section", "time_series", "multi_metric"}
                else "cross_section"
            )
        )  # type: ignore[assignment]
        self.query_id = (
            config.query_id
            if config is not None
            else (int(query_id) if query_id is not None else None)
        )
        self._research = config is not None or query_id is not None or bool(config_id)
        self._result: dict = {}
        self._loading = False
        self._generation = 0
        self._bounds_error = ""
        self._value_options: list[tuple[str, str]] = []
        self._rows: list[TableRow] = []
        self._metric_ids: list[str] = []  # column ids (metrics or entities)
        self._row_axis: str = "entity"  # entity | period
        self._col_axis: str = "metric"  # metric | entity
        self._loaded = False
        self._parent_overrides: Optional[ResearchContext] = None
        self._focus_mode: FocusMode = "row"
        self._col_index: int = 0

    def _analytical_config(self) -> Optional[AnalyticalConfig]:
        """Resolve Session AnalyticalConfig when the host exposes one."""
        if self._view_config is not None:
            return self._view_config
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
        qid = self.query_id
        fn = getattr(self.app, "analytical_query_for_table", None)
        if callable(fn) and qid is not None:
            try:
                q = fn(qid)
            except Exception:
                q = None
            if isinstance(q, Query):
                return q
        return None

    def _resolved_input_context(self) -> ResearchContext:
        """Only legacy actions use the host's Input Context."""
        if self._input_context is not None:
            return self._input_context
        app_ctx = getattr(self.app, "input_context", None)
        if isinstance(app_ctx, ResearchContext):
            return app_ctx
        return ResearchContext.from_workspace(self.workspace)

    def _legacy_view(self) -> tuple[AnalyticalConfig, Query]:
        ctx = self._resolved_input_context()
        query = Query(
            id=0,
            name="Workspace",
            metric=ctx.metric,
            entity=ctx.entity,
            series=ctx.series,
            taxonomy=ctx.taxonomy,
        )
        return (
            AnalyticalConfig.from_query(
                "workspace", query, kind=self.kind, sort_by=self.sort_by
            ),
            query,
        )

    def _labels(self) -> dict[str, str]:
        try:
            return getattr(self.app, "labels", {}) or {}
        except Exception:
            return {}

    def _compose_research_controls(self) -> ComposeResult:
        with Horizontal(id="research-controls"):
            yield Select(
                _LAYOUTS, allow_blank=False, value=self.kind, id="research-layout"
            )
            yield Select([], prompt="Metric / entity", id="research-focal")
            yield Select(
                [("Latest", "latest"), ("Latest common", "latest_common")],
                allow_blank=False,
                value=self._view_config.observation if self._view_config else "latest",
                id="research-observation",
            )
            yield Input(placeholder="YYYY-MM-DD", id="research-period")
            yield Button("Reload", id="research-load")
        with Horizontal(id="research-values"):
            yield Select([], prompt="Metric", id="research-value-column")
            yield Button("Sort", id="research-sort")
            yield Input(placeholder="Min", type="number", id="research-min")
            yield Input(placeholder="Max", type="number", id="research-max")
            yield Button("Transpose", id="research-transpose")
            yield Button("Chart", id="research-toggle-chart")
            yield Button(
                "Save note", id="research-save-note", variant="success", disabled=True
            )

    def _mount_research(self) -> None:
        cfg = self._analytical_config()
        query = self._bound_query()
        if cfg is not None:
            self._view_config = replace(cfg)
        elif query is not None:
            cfg = AnalyticalConfig.from_query(
                f"query:{query.id}", query, kind=self.kind, sort_by=self.sort_by
            )
            self._view_config = replace(
                cfg,
                metric=cfg.metric if cfg.kind == "time_series" else [],
                entity=cfg.entity if cfg.kind == "multi_metric" else [],
                series=[],
                frequency=None,
            )
        self._sync_research_controls(query)
        # Initial loads are immediate. Only edits to typed controls debounce.
        self._request_load()
        grid = self.query_one("#research-grid", DataTable)
        if grid.display:
            grid.focus()

    def _sync_research_controls(self, query: Optional[Query] = None) -> None:
        cfg = self._view_config
        if cfg is None:
            return
        cross = cfg.kind == "cross_section"
        compare = cross and not cfg.transpose
        with self.prevent(Select.Changed, Input.Changed):
            self.query_one("#research-layout", Select).value = cfg.kind
            focal = self.query_one("#research-focal", Select)
            focal.display = not cross
            if not cross:
                scope = "metric" if cfg.kind == "time_series" else "entity"
                members = list(dict.fromkeys(getattr(query, scope))) if query else []
                selected = getattr(cfg, scope)
                labels = self._labels()
                focal.set_options([(label_for(labels, key), key) for key in members])
                focal.value = (
                    selected[0]
                    if selected and selected[0] in members
                    else (members[0] if len(members) == 1 else _NO_SELECTION)
                )
                focal.prompt = f"Choose {scope}"
                focal.disabled = not members
            obs = self.query_one("#research-observation", Select)
            obs.display = cross
            obs.value = cfg.observation
            period = self.query_one("#research-period", Input)
            period.display = cross
            period.value = cfg.from_ if cfg.from_ and cfg.from_ == cfg.to else ""
            for name in ("min", "max"):
                field = self.query_one(f"#research-{name}", Input)
                field.display = compare
                value = getattr(cfg, f"{name}_value")
                field.value = "" if value is None else str(value)
        for field in ("value-column", "sort", "toggle-chart"):
            self.query_one(f"#research-{field}").display = compare
        self.query_one("#research-sort", Button).label = (
            ("Sort ↑" if cfg.sort_direction == "asc" else "Sort ↓")
            if cfg.sort_by == "value"
            else "Sort"
        )
        self.query_one("#research-transpose", Button).label = (
            "Transpose ✓" if cfg.transpose else "Transpose"
        )
        self._sync_value_column(query)

    def _sync_value_column(self, query: Optional[Query]) -> None:
        cfg = self._view_config
        if cfg is None or cfg.kind != "cross_section" or cfg.transpose:
            return
        result_cols = self._result.get("columns", [])
        options = [col["id"] for col in result_cols]
        if not options and query is not None:
            options = list(dict.fromkeys(cfg.metric or query.metric))
        column = self.query_one("#research-value-column", Select)
        labels = self._labels()
        choices = [(label_for(labels, key), key) for key in options]
        with self.prevent(Select.Changed):
            if choices != self._value_options:
                column.set_options(choices)
                self._value_options = choices
            value = cfg.value_column or (options[0] if options else None)
            column.value = value if value in options else _NO_SELECTION
            column.disabled = not options

    def _remember_view(self, cfg: AnalyticalConfig) -> None:
        self._view_config = cfg
        self.kind = cfg.kind
        remember = getattr(self.app, "remember_research_table_config", None)
        if callable(remember):
            remember(cfg)

    def _change_layout(self, kind: AnalyticalKind) -> None:
        cfg, query = self._view_config, self._bound_query()
        if cfg is None or query is None or cfg.kind == kind:
            return
        self._remember_view(
            replace(
                cfg,
                kind=kind,
                metric=query.metric[:1] if kind == "time_series" else [],
                entity=query.entity[:1] if kind == "multi_metric" else [],
                value_column=None,
                min_value=None,
                max_value=None,
                sort_by=None,
                chart=False,
                transpose=False,
                from_=None,
                to=None,
            )
        )
        self._bounds_error = ""
        self._result = {}
        self._sync_research_controls(query)
        self._request_load()

    @on(Select.Changed)
    def _research_select_changed(self, event: Select.Changed) -> None:
        cfg = self._view_config
        if (
            cfg is None
            or event.value is _NO_SELECTION
            or event.value != event.select.value
        ):
            return
        key, value = event.select.id, str(event.value)
        if key == "research-layout":
            self._change_layout(value)  # type: ignore[arg-type]
            return
        if key == "research-focal":
            field = "metric" if cfg.kind == "time_series" else "entity"
            if getattr(cfg, field) == [value]:
                return
            cfg = replace(cfg, **{field: [value]})
        elif key == "research-observation":
            if value == cfg.observation:
                return
            cfg = replace(cfg, observation=value)  # type: ignore[arg-type]
        elif key == "research-value-column":
            if value == (
                cfg.value_column
                or self._result.get("provenance", {}).get("value_column")
            ):
                return
            cfg = replace(cfg, value_column=value)
        else:
            return
        self._remember_view(cfg)
        self._request_load()

    @on(Input.Submitted, "#research-period")
    def _research_period_submitted(self, event: Input.Submitted) -> None:
        self._apply_research_period(event.value, report_error=True)

    @on(Input.Changed, "#research-period")
    def _research_period_changed(self, event: Input.Changed) -> None:
        if event.input.has_focus and event.value == event.input.value:
            self._apply_research_period(event.value)

    def _apply_research_period(self, value: str, *, report_error: bool = False) -> None:
        try:
            text = value.strip()
            selected = date.fromisoformat(text).isoformat() if text else None
        except ValueError:
            if report_error:
                self.notify(
                    "Enter an observation date as YYYY-MM-DD.", severity="warning"
                )
            return
        cfg = self._view_config
        if cfg is not None and (selected, selected) != (cfg.from_, cfg.to):
            self._remember_view(replace(cfg, from_=selected, to=selected))
            self._request_load(delay=0 if report_error else 0.2)

    @on(Input.Changed, "#research-min, #research-max")
    def _research_bounds_changed(self) -> None:
        cfg = self._view_config
        if cfg is None or cfg.kind != "cross_section" or cfg.transpose:
            return
        previous_error = self._bounds_error
        changed = False
        try:
            values = [
                self.query_one(f"#research-{name}", Input).value.strip()
                for name in ("min", "max")
            ]
            lower, upper = [float(value) if value else None for value in values]
            if any(
                value is not None and not isfinite(value) for value in (lower, upper)
            ):
                raise ValueError()
        except ValueError:
            self._bounds_error = "Min and max must be numbers."
        else:
            if lower is not None and upper is not None and lower > upper:
                self._bounds_error = "Min cannot be greater than max."
            else:
                self._bounds_error = ""
                if (cfg.min_value, cfg.max_value) != (lower, upper):
                    self._remember_view(replace(cfg, min_value=lower, max_value=upper))
                    changed = True
        if changed or previous_error != self._bounds_error:
            self._request_load(delay=0.2)

    @on(Button.Pressed)
    def _research_button_clicked(self, event: Button.Pressed) -> None:
        key = event.button.id
        if key == "research-load":
            if self._loading:
                self._cancel_load()
            else:
                self._request_load()
            return
        cfg = self._view_config
        if cfg is None:
            return
        if key == "research-sort":
            if cfg.sort_by != "value":
                cfg = replace(cfg, sort_by="value", sort_direction="desc")
            elif cfg.sort_direction == "desc":
                cfg = replace(cfg, sort_direction="asc")
            else:
                cfg = replace(cfg, sort_by=None)
        elif key == "research-transpose":
            if (
                cfg.min_value is not None
                or cfg.max_value is not None
                or self._bounds_error
            ):
                self.notify("Clear min and max before transposing.", severity="warning")
                return
            cfg = replace(cfg, transpose=not cfg.transpose, chart=False)
        elif key == "research-toggle-chart":
            self._remember_view(replace(cfg, chart=not cfg.chart))
            self._paint_research_surface()
            return
        elif key == "research-save-note":
            save = getattr(self.app, "save_current_view_as_note", None)
            if callable(save) and self._can_save_note():
                save(cfg)
            return
        else:
            return
        self._remember_view(cfg)
        self._sync_research_controls(self._bound_query())
        self._request_load()

    def _invalidate_load(self) -> int:
        self._generation += 1
        if self._loading:
            self.app.workers.cancel_group(self, "table")
        grid = self.query_one("#research-grid", DataTable)
        if grid.columns:
            grid.clear(columns=True)
            self.query_one("#focus-strip", Static).update("")
        self._loaded = False
        self._result = {}
        self._rows = []
        self._metric_ids = []
        return self._generation

    def _request_load(self, *, delay: float = 0) -> None:
        generation = self._invalidate_load()
        if self._bounds_error:
            self._set_status(self._bounds_error)
            return
        self._set_status("Loading values…", running=True)
        self.load_table(generation, delay)

    def _cancel_load(self) -> None:
        self._invalidate_load()
        self._set_status("Load cancelled. Press r to reload.")

    def _can_save_note(self) -> bool:
        # A note saves the view specification, independently of its latest run.
        return (
            self._view_config is not None
            and not self._bounds_error
            and self._bound_query() is not None
        )

    def _set_status(self, message: str, *, running: bool = False) -> None:
        self._loading = running
        self.query_one("#research-result", Static).update(message)
        if self._research:
            self.query_one("#research-load", Button).label = (
                "Cancel" if running else "Reload"
            )
            self.query_one("#research-save-note", Button).disabled = (
                not self._can_save_note()
            )
            self._paint_research_surface()
        self.refresh_footer()

    @work(exclusive=True, group="table")
    async def load_table(
        self, generation: Optional[int] = None, delay: float = 0
    ) -> None:
        generation = self._generation if generation is None else generation
        worker = get_current_worker()
        cfg, query = (
            (self._view_config, self._bound_query())
            if self._research
            else self._legacy_view()
        )
        if cfg is None or query is None:
            self._set_status("Open a named query in Research to load a table.")
            return
        if delay:
            await asyncio.sleep(delay)
        try:
            evaluator = (
                getattr(self.app, "evaluate_research_table", None)
                if self._research
                else None
            )
            if callable(evaluator):
                result = await asyncio.to_thread(
                    evaluator, cfg, should_cancel=lambda: worker.is_cancelled
                )
            else:
                result = await asyncio.to_thread(
                    evaluate_table,
                    self.client,
                    query,
                    cfg,
                    should_cancel=lambda: worker.is_cancelled,
                )
        except Exception as exc:
            if (
                generation == self._generation
                and self.is_mounted
                and not worker.is_cancelled
            ):
                self._set_status(f"Error loading values: {exc}")
            return
        if generation != self._generation or not self.is_mounted or worker.is_cancelled:
            return
        self._result = result
        self._row_axis = result["row_axis"]
        self._col_axis = result["column_axis"]
        self._metric_ids = [column["id"] for column in result["columns"]]
        self._rows = [
            TableRow(row["id"], row["label"], row["values"]) for row in result["rows"]
        ]
        self._loaded = not result["blocked"]
        self._col_index = 0
        self._focus_mode = "row"
        if self._research:
            self._sync_value_column(query)
        self._paint_grid()
        issues = [item["message"] for item in result["issues"]]
        if len(issues) > 2:
            issues = [*issues[:2], f"{len(issues) - 2} more issues"]
        name = query.name or f"Query {query.id}"
        rows, columns = len(self._rows), len(self._metric_ids)
        details = f"{name} · {rows} row{'' if rows == 1 else 's'} · {columns} column{'' if columns == 1 else 's'}"
        common = result["provenance"].get("common_period")
        if common:
            details += f" · {common}"
        self._set_status(" · ".join([details, *issues]))

    def _paint_grid(self) -> None:
        grid = self.query_one("#research-grid", DataTable)
        if grid.columns:
            grid.clear(columns=True)
        if not self._loaded or not self._metric_ids:
            return
        grid.cursor_type = "row"
        grid.add_column(self._row_axis.title(), key="row-header")
        for column in self._result["columns"]:
            key = column["id"]
            label = self._axis_label(self._col_axis, key, column["label"])
            if not self._research and self._col_axis == "metric":
                label = self._short_metric_header(label)
            if column["units"]:
                label += f" ({column['units']})"
            grid.add_column(label, key=f"value:{key}")
        for row in self._rows:
            text = self._axis_label(self._row_axis, row.entity_id, row.entity_label)
            grid.add_row(
                text,
                *(
                    (
                        format_compact(value)
                        if (value := row.values[key]) is not None
                        else "—"
                    )
                    for key in self._metric_ids
                ),
                key=row.entity_id,
            )
        self._refresh_focus_chrome()

    def _axis_label(self, axis: str, key: str, fallback: Optional[str] = None) -> str:
        if axis != "period":
            return self._labels().get(key) or fallback or key
        return key

    def _paint_research_surface(self) -> None:
        cfg = self._view_config
        charting = bool(
            cfg and cfg.kind == "cross_section" and not cfg.transpose and cfg.chart
        )
        grid = self.query_one("#research-grid", DataTable)
        chart = self.query_one("#research-chart", VerticalScroll)
        grid.display = not charting
        chart.display = charting
        self.query_one("#focus-strip", Static).display = not charting
        self.query_one("#research-toggle-chart", Button).label = (
            "Table" if charting else "Chart"
        )
        if not charting:
            return
        text = self.query_one("#research-chart-text", Static)
        column = self._result.get("provenance", {}).get("value_column")
        values = [
            (row.entity_label, row.values[column])
            for row in self._rows
            if column is not None and row.values.get(column) is not None
        ]
        if not values:
            text.update("No values to chart." if not self._loading else "")
            return
        metadata = next(col for col in self._result["columns"] if col["id"] == column)
        heading = self._axis_label("metric", column, metadata["label"])
        if metadata["units"]:
            heading += f" ({metadata['units']})"
        scale = max(abs(value) for _, value in values) or 1
        signed = any(value < 0 for _, value in values)
        width = 12 if signed else 24
        lines = [heading, ""]
        for label, value in values:
            bar = "█" * round(width * abs(value) / scale)
            if signed:
                left, right = (bar, "") if value < 0 else ("", bar)
                bar = f"{left:>{width}}│{right:<{width}}"
            else:
                bar = f"{bar:<{width}}"
            lines.append(f"{label[:20]:20} {bar} {format_compact(value)}")
        text.update("\n".join(lines))

    def compose_body(self) -> ComposeResult:
        if self._research:
            yield from self._compose_research_controls()
        status = "" if self._research else "Workspace · press r to load"
        yield Static(status, id="research-result", markup=False)
        yield Static("", id="focus-strip", markup=False)
        yield DataTable(id="research-grid", cursor_type="row", zebra_stripes=True)
        if self._research:
            with VerticalScroll(id="research-chart"):
                yield Static("", id="research-chart-text", markup=False)

    def on_mount(self) -> None:
        super().on_mount()
        if self._research:
            self._mount_research()
            return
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
        self.query_one("#research-grid", DataTable).focus()

    def action_load(self) -> None:
        self._request_load()

    def _switch_kind(self, kind: AnalyticalKind) -> None:
        if self._research:
            self._change_layout(kind)

    def action_kind_cs(self) -> None:
        self._switch_kind("cross_section")

    def action_kind_ts(self) -> None:
        self._switch_kind("time_series")

    def action_kind_mm(self) -> None:
        self._switch_kind("multi_metric")

    def footer_action_keys(self) -> list[str]:
        if self._research:
            keys = ["[bold]r[/bold] reload"]
            if self._loading:
                keys.append("[bold]Esc[/bold] cancel load")
            elif self._loaded and self._view_config and not self._view_config.chart:
                keys.extend(["[bold]tab[/bold] row/col", "[bold]enter[/bold] drill"])
            return keys
        keys = ["[bold]r[/bold] load values"]
        if self._loaded:
            keys.append("[bold]tab[/bold] row/col")
            keys.append("[bold]enter[/bold] drill")
            keys.append("[bold]space[/bold] collect")
        return keys

    def _active_metric_id(self) -> Optional[str]:
        if not self._metric_ids:
            return None
        if self._col_index < 0 or self._col_index >= len(self._metric_ids):
            return None
        return self._metric_ids[self._col_index]

    def _short_metric_header(self, metric_id: str) -> str:
        return metric_id[:COL_WIDTH].rjust(COL_WIDTH)

    def _refresh_focus_chrome(self) -> None:
        if not self._loaded:
            return
        row, col = self._highlighted_row(), self._active_metric_id()
        strip = self.query_one("#focus-strip", Static)
        if self._focus_mode == "column" and col is not None:
            strip.update(
                f"{self._col_axis.title()}: {self._axis_label(self._col_axis, col)}"
            )
        elif row is not None:
            strip.update(
                f"{self._row_axis.title()}: {self._axis_label(self._row_axis, row.entity_id, row.entity_label)}"
            )
        else:
            strip.update("")

    def _highlighted_row(self) -> Optional[TableRow]:
        index = self.query_one("#research-grid", DataTable).cursor_row
        return self._rows[index] if 0 <= index < len(self._rows) else None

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
            context=focus_replace_context(self._parent_overrides, metric=[metric_id]),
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
        """Use displayed cell provenance for drill targets in both entry modes."""
        row, column = self._highlighted_row(), self._active_metric_id()
        if not self._research and self._focus_mode == "row" and row is None:
            return []
        row_id = row.entity_id if row else None
        cell = (
            self._result.get("provenance", {})
            .get("cells", {})
            .get(row_id, {})
            .get(column, {})
        )
        axes = {self._col_axis: column, self._row_axis: row_id}
        entity_id = cell.get("entity_id") or axes.get("entity")
        metric_id = cell.get("metric_id") or axes.get("metric")
        release_id = cell.get("release_id") or (
            row.release_by_metric.get(column) if row else None
        )
        entity_name = (
            self._axis_label(
                "entity",
                entity_id,
                row.entity_label if row and row_id == entity_id else None,
            )
            if entity_id is not None
            else None
        )
        options = []
        if entity_id is not None and (self._research or self._focus_mode == "row"):
            options.append(self._entity_drill_option(TableRow(entity_id, entity_name)))
        if metric_id is not None:
            options.append(self._metric_drill_option(metric_id))
        if release_id and entity_id and metric_id:
            value = cell.get("value") if cell else row.values.get(column)
            display = TableRow(entity_id, entity_name, {metric_id: value})
            options.append(self._release_drill_option(display, metric_id, release_id))
        if self._focus_mode == "column":
            options.sort(key=lambda option: option.action_type != self._col_axis)
        return options

    def action_collect(self) -> None:
        row, column = self._highlighted_row(), self._active_metric_id()
        if self._focus_mode == "column":
            axis, member = self._col_axis, column
        else:
            axis, member = self._row_axis, row.entity_id if row else None
        collect = getattr(self.app, "_collect_resource", None)
        if not callable(collect):
            self.notify("Cannot collect onto query", severity="warning")
            return
        if axis not in {"metric", "entity"} or member is None:
            return
        remember = getattr(self.app, "remember_label", None)
        if callable(remember):
            remember(
                member,
                self._axis_label(
                    axis,
                    member,
                    row.entity_label if row and row.entity_id == member else None,
                ),
            )
        collect(axis, member)
        if (
            not self._research
            and axis == "entity"
            and self._focus_mode == "row"
            and column
        ):
            collect("metric", column)

    def action_confirm(self) -> None:
        # Assistant proposal pending — Enter means accept, not drill.
        accept = getattr(self, "action_assistant_accept", None)
        if (
            callable(accept)
            and getattr(self, "_assistant_has_pending", lambda: False)()
        ):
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
        heading = "DRILL · column" if self._focus_mode == "column" else "DRILL · row"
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
        if self._loaded:
            self._focus_mode = "column" if self._focus_mode == "row" else "row"
            self._paint_cursor()

    def action_cycle_focus_reverse(self) -> None:
        self.action_cycle_focus()

    def _paint_cursor(self) -> None:
        grid = self.query_one("#research-grid", DataTable)
        grid.cursor_type = self._focus_mode
        grid.move_cursor(column=self._col_index + 1)
        self._refresh_focus_chrome()

    def _move_column(self, delta: int) -> None:
        if self._metric_ids:
            self._col_index = (self._col_index + delta) % len(self._metric_ids)
            self._paint_cursor()

    def action_cursor_down(self) -> None:
        if self._focus_mode == "column":
            self._move_column(+1)
        else:
            self.query_one("#research-grid", DataTable).action_cursor_down()

    def action_cursor_up(self) -> None:
        if self._focus_mode == "column":
            self._move_column(-1)
        else:
            self.query_one("#research-grid", DataTable).action_cursor_up()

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

    @on(DataTable.RowHighlighted, "#research-grid")
    def _on_research_row_highlighted(self) -> None:
        self._refresh_focus_chrome()

    @on(DataTable.ColumnHighlighted, "#research-grid")
    def _on_research_column_highlighted(
        self, event: DataTable.ColumnHighlighted
    ) -> None:
        if self._metric_ids:
            self._col_index = max(
                0, min(event.cursor_column - 1, len(self._metric_ids) - 1)
            )
            self._refresh_focus_chrome()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if self._research:
            if action == "cycle_focus_reverse":
                return False
            if action in {
                "confirm",
                "cycle_focus",
                "cursor_down",
                "cursor_up",
                "cursor_left",
                "cursor_right",
                "collect",
            } and not isinstance(self.focused, DataTable):
                return False
            if isinstance(self.focused, (Input, Select)) and action in {
                "load",
                "kind_cs",
                "kind_ts",
                "kind_mm",
            }:
                return False
        return super().check_action(action, parameters)

    def action_shell_escape(self) -> None:
        if self._loading:
            if self.cancel_assistant() or self.cancel_bug_report():
                return
            self._cancel_load()
            return
        super().action_shell_escape()


def create_table_screen(
    client,
    workspace,
    input_context=None,
    sort_by=None,
    config_id=None,
    kind=None,
    query_id=None,
    config=None,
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
        config=config,
    )


TABLE = register(
    ActionSpec(
        id="table",
        name="Table",
        description=(
            "Analytical table over a named query (cross_section, time_series, "
            "or multi_metric). Hard-blocks mixed frequency/units."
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
            ActionBinding("r", "load", "Reload values for the bound query"),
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
                "Collect the focused entity or metric onto a query",
            ),
        ),
        example=':add table --args \'{"sort_by":"value"}\'',
    )
)
