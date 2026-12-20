"""Data landing page: entity, metric, and release tiles."""

from __future__ import annotations

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import ListItem, ListView, Static

from ..actions.pagination import page_fetch_limit, take_page
from ..actions.query_view import format_compact
from ..actions.screen import BaseScreen
from .latest_observations import format_age
from .ui_primitives import ActionButton

DataKind = Literal["entity", "metric", "release"]

CATALOG_LIMIT = 12
PREVIEW_LINES = 3
_INGESTED_SUFFIX = re.compile(r"\s*\(ingested\s+\d{4}-\d{2}-\d{2}\)\s*$", re.I)


@dataclass
class CatalogTile:
    """One catalog card."""

    kind: DataKind
    resource_id: str
    source: str
    when: str
    title: str
    subtitle: str
    lines: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class CatalogPage:
    """One catalog page and whether another page exists."""

    tiles: list[CatalogTile]
    has_more: bool
    offset: int


def _when(value: Any) -> str:
    text = format_age(value)
    return "" if text == "—" else text


def _headline(client: Any, **scope: Any) -> list[Any]:
    query = getattr(client, "query", None)
    if not callable(query):
        return []
    try:
        return list(
            query(
                tail=1,
                limit=PREVIEW_LINES,
                sort_by="release_timestamp",
                **scope,
            )
        )
    except Exception:  # noqa: BLE001
        return []


def _series_lines(series_rows: list[Any], *, label_of) -> tuple[str, list[tuple[str, str]]]:
    subtitle = ""
    lines: list[tuple[str, str]] = []
    for ts in series_rows:
        entity = ts.series.entities[0] if ts.series.entities else None
        if entity is not None and not subtitle:
            subtitle = entity.label or entity.id
        obs = None
        if ts.observations:
            obs = max(
                ts.observations,
                key=lambda item: item.release_timestamp or item.observation_timestamp,
            )
        value = format_compact(obs.value, units=ts.series.units) if obs else "—"
        lines.append((label_of(ts, entity), value))
    return subtitle, lines


def _release_title(release: Any) -> str:
    title = _INGESTED_SUFFIX.sub("", (release.label or "").strip()).strip()
    if not title or title == release.id:
        return release.source or "Release"
    return title


def _catalog_records(
    client: Any, kind: DataKind, *, limit: int, offset: int
) -> list[Any]:
    if kind == "entity":
        return list(
            client.search_entities(limit=limit, offset=offset, sort_by="last_updated")
        )
    if kind == "metric":
        return list(
            client.search_metrics(limit=limit, offset=offset, sort_by="last_updated")
        )
    if kind == "release":
        return list(client.list_releases(limit=limit, offset=offset, sort_order="desc"))
    raise ValueError(f"Unknown catalog kind: {kind}")


def catalog_page(
    client: Any,
    kind: DataKind,
    *,
    limit: int = CATALOG_LIMIT,
    offset: int = 0,
) -> CatalogPage:
    """Recent catalog tiles for one page, newest first, with a few latest values."""
    raw = _catalog_records(
        client, kind, limit=page_fetch_limit(limit), offset=offset
    )
    page_rows, has_more = take_page(raw, limit)
    records = [row for row in page_rows if getattr(row, "id", "")]
    if kind == "entity":
        scopes = [{"entity": [row.id]} for row in records]
    elif kind == "metric":
        scopes = [{"metric": [row.id]} for row in records]
    else:
        scopes = [{"release_id": [row.id]} for row in records]

    previews: list[list[Any]]
    if records:
        with ThreadPoolExecutor(max_workers=min(6, len(records))) as pool:
            previews = list(pool.map(lambda scope: _headline(client, **scope), scopes))
    else:
        previews = []

    tiles: list[CatalogTile] = []
    for record, series_rows in zip(records, previews):
        if kind == "entity":
            _subtitle, lines = _series_lines(
                series_rows,
                label_of=lambda ts, _entity: ts.series.label or ts.series.metric_id,
            )
            tiles.append(
                CatalogTile(
                    kind="entity",
                    resource_id=record.id,
                    source="Entity",
                    when=_when(record.last_updated),
                    title=record.label or record.id,
                    subtitle=record.id if record.label and record.label != record.id else "",
                    lines=lines,
                )
            )
        elif kind == "metric":
            variant = record.variants[0] if record.variants else None
            _subtitle, lines = _series_lines(
                series_rows,
                label_of=lambda _ts, entity: (
                    (entity.label or entity.id) if entity is not None else "—"
                ),
            )
            tiles.append(
                CatalogTile(
                    kind="metric",
                    resource_id=record.id,
                    source=(variant.source if variant and variant.source else "Metric"),
                    when=_when(record.last_updated),
                    title=record.name or record.id,
                    subtitle=(variant.units if variant and variant.units else ""),
                    lines=lines,
                )
            )
        else:
            subtitle, lines = _series_lines(
                series_rows,
                label_of=lambda ts, _entity: ts.series.label or ts.series.metric_id,
            )
            stamp = record.release_timestamp or record.release_date
            tiles.append(
                CatalogTile(
                    kind="release",
                    resource_id=record.id,
                    source=record.source or "Release",
                    when=_when(stamp),
                    title=_release_title(record),
                    subtitle=subtitle,
                    lines=lines,
                )
            )
    return CatalogPage(tiles=tiles, has_more=has_more, offset=offset)


def catalog_tiles(
    client: Any,
    kind: DataKind,
    *,
    limit: int = CATALOG_LIMIT,
    offset: int = 0,
) -> list[CatalogTile]:
    """Recent catalog tiles, newest first, with a few latest values."""
    return catalog_page(client, kind, limit=limit, offset=offset).tiles


class CatalogTileItem(ListItem):
    """Release-style card: source and time, title, then a few values."""

    def __init__(self, tile: CatalogTile) -> None:
        super().__init__()
        self.tile = tile

    def compose(self) -> ComposeResult:
        tile = self.tile
        with Vertical(classes="catalog-tile"):
            with Horizontal(classes="catalog-tile-top"):
                yield Static(tile.source or "—", classes="catalog-tile-source", markup=False)
                yield Static(tile.when or "—", classes="catalog-tile-when", markup=False)
            yield Static(tile.title, classes="catalog-tile-title", markup=False)
            if tile.subtitle:
                yield Static(tile.subtitle, classes="catalog-tile-sub", markup=False)
            for name, value in tile.lines:
                with Horizontal(classes="catalog-tile-line"):
                    yield Static(name, classes="catalog-tile-name", markup=False)
                    yield Static(value, classes="catalog-tile-value", markup=False)


class DataHubScreen(BaseScreen):
    """Landing surface for the Data major tab."""

    BINDINGS = [
        Binding("n", "new_tab", "New tab", show=False),
        Binding("e", "show_entities", "Entities", show=False),
        Binding("m", "show_metrics", "Metrics", show=False),
        Binding("l", "show_releases", "Releases", show=False),
        Binding("enter", "open_tile", "Open", show=False),
        Binding("slash", "shell_search", "Search", show=False),
        Binding("[", "prev_page", "Previous page", show=False),
        Binding("]", "next_page", "Next page", show=False),
    ]

    DEFAULT_CSS = """
    #data-hub-body { height: 1fr; padding: 1 2 0 2; }
    #data-hub-tabs { height: 1; margin-bottom: 1; }
    #data-hub-note { color: $secondary; height: auto; margin-bottom: 1; }
    #data-hub-scroll { height: 1fr; }
    #data-hub-list { height: auto; background: $background; }
    #data-hub-pager { height: 1; margin-top: 1; }
    #data-hub-page { width: 1fr; color: $secondary; content-align: center middle; }
    CatalogTileItem {
        height: auto;
        margin: 0 0 1 0;
        padding: 0 1;
        background: $surface;
        border: solid $border-blurred;
    }
    CatalogTileItem.--highlight {
        background: $surface-active;
        border: solid $accent;
    }
    .catalog-tile { height: auto; width: 100%; padding: 1 1; }
    .catalog-tile-top { height: 1; width: 100%; }
    .catalog-tile-source { width: 1fr; color: $secondary; }
    .catalog-tile-when { width: auto; color: $secondary; }
    .catalog-tile-title { height: 1; color: $foreground; text-style: bold; }
    .catalog-tile-sub { height: 1; color: $secondary; }
    .catalog-tile-line { height: 1; width: 100%; }
    .catalog-tile-name { width: 1fr; color: $foreground; }
    .catalog-tile-value { width: auto; color: $foreground; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._kind: DataKind = "entity"
        self._tiles: list[CatalogTile] = []
        self._offsets: dict[DataKind, int] = {"entity": 0, "metric": 0, "release": 0}
        self._has_more: dict[DataKind, bool] = {
            "entity": False,
            "metric": False,
            "release": False,
        }
        self._loading = False

    def compose_body(self) -> ComposeResult:
        with Vertical(id="data-hub-body"):
            with Horizontal(id="data-hub-tabs"):
                yield ActionButton(
                    "Entities", action_id="entity", variant="tab", id="data-hub-entity"
                )
                yield ActionButton(
                    "Metrics", action_id="metric", variant="tab", id="data-hub-metric"
                )
                yield ActionButton(
                    "Releases", action_id="release", variant="tab", id="data-hub-release"
                )
            yield Static("", id="data-hub-note", markup=False)
            with VerticalScroll(id="data-hub-scroll"):
                yield ListView(id="data-hub-list")
            with Horizontal(id="data-hub-pager"):
                yield ActionButton(
                    "Previous",
                    action_id="prev_page",
                    variant="secondary",
                    id="data-hub-prev",
                    disabled=True,
                )
                yield Static("", id="data-hub-page", markup=False)
                yield ActionButton(
                    "Next",
                    action_id="next_page",
                    variant="secondary",
                    id="data-hub-next",
                    disabled=True,
                )

    def on_mount(self) -> None:
        super().on_mount()
        self._sync_tabs()
        self._load_tiles()

    def shell_breadcrumb(self) -> str:
        return "Catalog"

    def action_new_tab(self) -> None:
        fn = getattr(self.app, "action_new_minor_tab", None)
        if callable(fn):
            fn()

    def action_show_entities(self) -> None:
        self._select_kind("entity")

    def action_show_metrics(self) -> None:
        self._select_kind("metric")

    def action_show_releases(self) -> None:
        self._select_kind("release")

    def action_open_tile(self) -> None:
        item = self.query_one("#data-hub-list", ListView).highlighted_child
        if isinstance(item, CatalogTileItem):
            self._open_tile(item.tile)

    def action_prev_page(self) -> None:
        self._turn_page(-1)

    def action_next_page(self) -> None:
        self._turn_page(1)

    @on(ActionButton.Pressed)
    def _tab_pressed(self, event: ActionButton.Pressed) -> None:
        if event.button_id in {"entity", "metric", "release"}:
            self._select_kind(event.button_id)  # type: ignore[arg-type]
            event.stop()
        elif event.button_id == "prev_page":
            self.action_prev_page()
            event.stop()
        elif event.button_id == "next_page":
            self.action_next_page()
            event.stop()

    @on(ListView.Selected, "#data-hub-list")
    def _tile_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, CatalogTileItem):
            self._open_tile(event.item.tile)
            event.stop()

    def _select_kind(self, kind: DataKind) -> None:
        if kind == self._kind and self._tiles:
            return
        self._kind = kind
        self._sync_tabs()
        self._scroll_catalog_home()
        self._load_tiles()

    def _sync_tabs(self) -> None:
        for kind in ("entity", "metric", "release"):
            button = self.query_one(f"#data-hub-{kind}", ActionButton)
            button.set_class(kind == self._kind, "-active")

    def _set_pager_button(self, button_id: str, enabled: bool) -> None:
        button = self.query_one(button_id, ActionButton)
        button.disabled = not enabled
        button.set_class(not enabled, "-disabled")

    def _sync_pager(self) -> None:
        offset = self._offsets[self._kind]
        count = len(self._tiles)
        can_prev = (not self._loading) and offset > 0
        can_next = (not self._loading) and self._has_more[self._kind]
        self._set_pager_button("#data-hub-prev", can_prev)
        self._set_pager_button("#data-hub-next", can_next)
        label = self.query_one("#data-hub-page", Static)
        if count:
            label.update(f"{offset + 1}–{offset + count}")
        else:
            label.update("")

    def _scroll_catalog_home(self) -> None:
        listing = self.query_one("#data-hub-list", ListView)
        listing.scroll_home(animate=False, immediate=True)
        wrapper = self.query_one("#data-hub-scroll", VerticalScroll)
        wrapper.scroll_home(animate=False, immediate=True)

    def _turn_page(self, direction: int) -> None:
        if self._loading:
            return
        offset = self._offsets[self._kind]
        if direction < 0:
            if offset <= 0:
                return
            self._offsets[self._kind] = max(0, offset - CATALOG_LIMIT)
        else:
            if not self._has_more[self._kind]:
                return
            self._offsets[self._kind] = offset + CATALOG_LIMIT
        self._scroll_catalog_home()
        self._load_tiles()

    def _open_tile(self, tile: CatalogTile) -> None:
        open_fn = getattr(self.app, "open_catalog_tile", None)
        if not callable(open_fn):
            open_fn = getattr(self.app, "open_latest_observations", None)
        if not callable(open_fn):
            return
        open_fn(
            kind=tile.kind,
            resource_id=tile.resource_id,
            label=tile.title,
        )

    @work(exclusive=True, group="data-hub-tiles")
    async def _load_tiles(self) -> None:
        kind = self._kind
        offset = self._offsets[kind]
        note = self.query_one("#data-hub-note", Static)
        client = getattr(self.app, "client", None)
        tiles: list[CatalogTile] = []
        has_more = False
        self._loading = True
        self._sync_pager()
        if client is None:
            note.update("Catalog is unavailable.")
            note.display = True
        else:
            note.update("Loading…")
            note.display = True
            try:
                while True:
                    page = await asyncio.to_thread(
                        catalog_page, client, kind, offset=offset
                    )
                    if kind != self._kind or offset != self._offsets[kind]:
                        return
                    if offset > 0 and not page.tiles:
                        offset = max(0, offset - CATALOG_LIMIT)
                        self._offsets[kind] = offset
                        self._has_more[kind] = False
                        continue
                    tiles = page.tiles
                    has_more = page.has_more
                    break
            except Exception as exc:  # noqa: BLE001
                tiles = []
                has_more = False
                note.update(f"Could not load the catalog: {exc}")
                note.display = True
            else:
                if tiles:
                    note.update("")
                    note.display = False
                else:
                    note.update("No catalog items.")
                    note.display = True
        if kind != self._kind or offset != self._offsets[kind]:
            return
        self._loading = False
        self._tiles = tiles
        self._has_more[kind] = has_more
        listing = self.query_one("#data-hub-list", ListView)
        await listing.clear()
        for tile in tiles:
            await listing.append(CatalogTileItem(tile))
        if tiles:
            listing.index = 0
            listing.focus()
        self._scroll_catalog_home()
        self.call_after_refresh(self._scroll_catalog_home)
        self._sync_pager()
