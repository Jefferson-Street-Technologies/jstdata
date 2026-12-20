"""Latest-observations table for a catalog entity, metric, or release."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Optional, Sequence

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import DataTable, Static

from ..actions.query_view import format_compact
from ..actions.screen import BaseScreen
from ..models import TimeSeries


@dataclass(frozen=True)
class ObservationRow:
    """One latest observation shown in the catalog detail table."""

    entity: str
    metric: str
    value: str
    age: str
    value_num: Optional[float] = None
    age_key: str = ""


def format_age(value: datetime | date | str | None) -> str:
    """Date or timestamp for the Age column. Never a relative age."""
    if value is None or value == "":
        return "—"
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.replace(tzinfo=None)
        if value.hour or value.minute or value.second:
            return value.strftime("%Y-%m-%d %H:%M")
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text or "—"


def rows_from_timeseries(results: Sequence[TimeSeries]) -> list[ObservationRow]:
    """One row per series, using that series' latest observation."""
    rows: list[ObservationRow] = []
    for ts in results:
        series = ts.series
        obs = None
        if ts.observations:
            obs = max(
                ts.observations,
                key=lambda item: item.release_timestamp or item.observation_timestamp,
            )
        entity = series.entities[0] if series.entities else None
        stamp = None
        if obs is not None:
            stamp = obs.release_timestamp or obs.observation_timestamp
        age = format_age(stamp)
        rows.append(
            ObservationRow(
                entity=(entity.label or entity.id) if entity is not None else "—",
                metric=series.label or series.metric_id or series.id,
                value=format_compact(obs.value, units=series.units) if obs else "—",
                age=age,
                value_num=obs.value if obs is not None else None,
                age_key=age if age != "—" else "",
            )
        )
    return rows


class LatestObservationsPanel(Vertical):
    """Sortable Entity / Metric / Value / Age table for one resource."""

    DEFAULT_CSS = """
    LatestObservationsPanel {
        height: 1fr;
    }
    LatestObservationsPanel #latest-obs-status {
        color: $foreground-muted;
        height: 1;
    }
    LatestObservationsPanel #latest-obs-table {
        height: 1fr;
    }
    """

    def __init__(
        self,
        client: Any,
        *,
        kind: str,
        resource_id: str = "",
        placeholder_rows: Sequence[ObservationRow] | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.client = client
        self.kind = kind
        self.resource_id = resource_id
        self._rows = list(placeholder_rows or [])
        self._sort_column = "age"
        self._sort_reverse = True
        self._loaded = bool(self._rows)
        self._loading = False

    def compose(self) -> ComposeResult:
        yield Static("", id="latest-obs-status", markup=False)
        yield DataTable(id="latest-obs-table", cursor_type="row", zebra_stripes=True)

    def on_mount(self) -> None:
        table = self.query_one("#latest-obs-table", DataTable)
        table.add_column("Entity", key="entity")
        table.add_column("Metric", key="metric")
        table.add_column("Value", key="value")
        table.add_column("Age", key="age")
        if self._rows:
            self._render_rows()

    def bind_resource(self, resource_id: str) -> None:
        if resource_id != self.resource_id:
            self.resource_id = resource_id
            self._loaded = False
            self._rows = []

    def ensure_loaded(self, *, refresh: bool = False) -> None:
        if refresh:
            self._loaded = False
        if self._loaded or self._loading:
            if self._rows:
                self._render_rows()
            return
        if self._rows:
            self._loaded = True
            self._render_rows()
            return
        self.query_one("#latest-obs-status", Static).update("Loading…")
        self._load()

    def focus_table(self) -> None:
        self.query_one("#latest-obs-table", DataTable).focus()

    @work(exclusive=True, group="latest-observations")
    async def _load(self) -> None:
        query = getattr(self.client, "query", None)
        if not callable(query):
            self.query_one("#latest-obs-status", Static).update(
                "Observations are unavailable."
            )
            return
        if not self.resource_id:
            self.query_one("#latest-obs-status", Static).update("No resource selected.")
            return
        kwargs: dict[str, Any] = {
            "tail": 1,
            "limit": 50,
            "sort_by": "release_timestamp",
        }
        if self.kind == "entity":
            kwargs["entity"] = [self.resource_id]
        elif self.kind == "metric":
            kwargs["metric"] = [self.resource_id]
        elif self.kind == "release":
            kwargs["release_id"] = [self.resource_id]
        else:
            self.query_one("#latest-obs-status", Static).update("Unknown catalog item.")
            return
        self._loading = True
        try:
            results = await asyncio.to_thread(query, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self.query_one("#latest-obs-status", Static).update(
                f"Could not load observations: {exc}"
            )
            self._loading = False
            return
        self._rows = rows_from_timeseries(results)
        self._loaded = True
        self._loading = False
        self.query_one("#latest-obs-status", Static).update(
            "" if self._rows else "No observations."
        )
        self._render_rows()

    def _sorted_rows(self) -> list[ObservationRow]:
        column = self._sort_column

        def key(row: ObservationRow) -> Any:
            if column == "value":
                return (row.value_num is None, row.value_num or 0.0)
            if column == "age":
                return row.age_key
            return getattr(row, column).lower()

        return sorted(self._rows, key=key, reverse=self._sort_reverse)

    def _render_rows(self) -> None:
        table = self.query_one("#latest-obs-table", DataTable)
        table.clear()
        for row in self._sorted_rows():
            table.add_row(row.entity, row.metric, row.value, row.age)

    @on(DataTable.HeaderSelected, "#latest-obs-table")
    def _sort_by_header(self, event: DataTable.HeaderSelected) -> None:
        column = str(event.column_key.value or "")
        if column not in {"entity", "metric", "value", "age"}:
            return
        if column == self._sort_column:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_column = column
            self._sort_reverse = column in {"value", "age"}
        self._render_rows()
        event.stop()


class LatestObservationsScreen(BaseScreen):
    """Entity / Metric / Value / Age table for one catalog tile."""

    DEFAULT_CSS = """
    #obs-body { height: 1fr; padding: 1 2; }
    #obs-title { color: $foreground; text-style: bold; height: 1; }
    #obs-scope { color: $secondary; height: 1; margin-bottom: 1; }
    """

    def __init__(
        self,
        client: Any,
        *,
        kind: str,
        resource_id: str,
        label: str,
        placeholder_rows: Sequence[ObservationRow] | None = None,
    ) -> None:
        super().__init__()
        self.client = client
        self.kind = kind
        self.resource_id = resource_id
        self.label = label
        self._placeholder_rows = placeholder_rows

    def compose_body(self) -> ComposeResult:
        with Vertical(id="obs-body"):
            yield Static("Latest observations", id="obs-title")
            yield Static(self.label or "Catalog", id="obs-scope", markup=False)
            yield LatestObservationsPanel(
                self.client,
                kind=self.kind,
                resource_id=self.resource_id,
                placeholder_rows=self._placeholder_rows,
                id="obs-panel",
            )

    def on_mount(self) -> None:
        super().on_mount()
        panel = self.query_one("#obs-panel", LatestObservationsPanel)
        panel.ensure_loaded()
        panel.focus_table()

    def shell_breadcrumb(self) -> str:
        return self.label or "Latest observations"
