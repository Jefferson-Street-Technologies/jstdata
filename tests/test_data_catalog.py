"""Data catalog tiles and the latest-observations table."""

from __future__ import annotations

import asyncio
from datetime import datetime

from textual.app import App

from jstdata.investigation.data_hub import CATALOG_LIMIT, DataHubScreen, catalog_page, catalog_tiles
from jstdata.investigation.latest_observations import (
    LatestObservationsScreen,
    ObservationRow,
    format_age,
    rows_from_timeseries,
)
from jstdata.models import Entity, Metric, MetricVariant, Observation, Release, Series, TimeSeries


def _series(label: str, entity: Entity, value: float, stamp: datetime) -> TimeSeries:
    return TimeSeries(
        series=Series(
            id="s1",
            label=label,
            frequency="Monthly",
            source="BLS",
            units="Percent",
            seasonal_adjustment="",
            last_updated=stamp,
            metric_id="cpi",
            entities=[entity],
        ),
        observations=[
            Observation(
                series_id="s1",
                observation_timestamp=datetime(2026, 11, 1),
                release_timestamp=stamp,
                value=value,
            )
        ],
    )


class _CatalogClient:
    def search_entities(self, limit, sort_by, offset=0):
        assert sort_by == "last_updated"
        assert limit == CATALOG_LIMIT + 1
        assert offset == 0
        return [
            Entity("united-states", "United States", datetime(2026, 12, 19, 16, 0)),
            Entity("united-kingdom", "United Kingdom", datetime(2026, 12, 18, 9, 0)),
        ]

    def search_metrics(self, limit, sort_by, offset=0):
        assert sort_by == "last_updated"
        assert offset == 0
        return [
            Metric(
                id="cpi",
                name="CPI",
                variants=[
                    MetricVariant("Monthly", "BLS", "NSA", "Percent", 4),
                ],
                last_updated=datetime(2026, 12, 19, 16, 0),
            )
        ]

    def list_releases(self, limit, offset, sort_order):
        assert sort_order == "desc"
        assert offset == 0
        return [
            Release(
                "rel-new",
                "CPI — November (ingested 2026-12-19)",
                datetime(2026, 12, 19).date(),
                "BLS",
                datetime(2026, 12, 19, 8, 30),
            ),
            Release(
                "rel-old",
                "Policy decision",
                datetime(2026, 12, 18).date(),
                "BoE",
                datetime(2026, 12, 18, 13, 0),
            ),
        ]

    def query(self, **kwargs):
        assert kwargs["sort_by"] == "release_timestamp"
        assert kwargs["tail"] == 1
        assert kwargs["limit"] == 3
        entity = Entity("united-states", "United States")
        return [_series("CPI", entity, 2.8, datetime(2026, 12, 19, 8, 30))]


def test_catalog_tiles_use_recency_and_query_values():
    client = _CatalogClient()
    entities = catalog_tiles(client, "entity")
    assert [tile.resource_id for tile in entities] == ["united-states", "united-kingdom"]
    assert entities[0].when == "2026-12-19 16:00"
    assert entities[0].lines[0] == ("CPI", "2.8%")

    metrics = catalog_tiles(client, "metric")
    assert metrics[0].resource_id == "cpi"
    assert metrics[0].source == "BLS"
    assert metrics[0].lines[0][0] == "United States"

    releases = catalog_tiles(client, "release")
    assert [tile.resource_id for tile in releases] == ["rel-new", "rel-old"]
    assert releases[0].title == "CPI — November"
    assert releases[0].when == "2026-12-19 08:30"
    assert releases[0].subtitle == "United States"
    assert releases[0].lines[0][0] == "CPI"


class _PagingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, int]] = []
        self.entities = [Entity(f"entity-{i}", f"Entity {i}") for i in range(20)]
        self.metrics = [
            Metric(id=f"metric-{i}", name=f"Metric {i}", variants=[], last_updated=None)
            for i in range(15)
        ]
        self.releases = [
            Release(
                f"rel-{i}",
                f"Release {i}",
                datetime(2026, 12, 19).date(),
                "BLS",
                datetime(2026, 12, 19, 8, 30),
            )
            for i in range(14)
        ]

    def search_entities(self, limit, offset=0, sort_by=None):
        assert sort_by == "last_updated"
        self.calls.append(("entity", limit, offset))
        return self.entities[offset : offset + limit]

    def search_metrics(self, limit, offset=0, sort_by=None):
        assert sort_by == "last_updated"
        self.calls.append(("metric", limit, offset))
        return self.metrics[offset : offset + limit]

    def list_releases(self, limit, offset, sort_order):
        assert sort_order == "desc"
        self.calls.append(("release", limit, offset))
        return self.releases[offset : offset + limit]

    def query(self, **kwargs):
        return []


def test_catalog_page_uses_offset_and_reports_more():
    client = _PagingClient()
    first = catalog_page(client, "entity")
    assert [tile.resource_id for tile in first.tiles] == [f"entity-{i}" for i in range(12)]
    assert first.has_more is True
    assert first.offset == 0
    assert client.calls[-1] == ("entity", CATALOG_LIMIT + 1, 0)

    second = catalog_page(client, "entity", offset=CATALOG_LIMIT)
    assert [tile.resource_id for tile in second.tiles] == [f"entity-{i}" for i in range(12, 20)]
    assert second.has_more is False
    assert client.calls[-1] == ("entity", CATALOG_LIMIT + 1, CATALOG_LIMIT)

    metrics = catalog_page(client, "metric", offset=CATALOG_LIMIT)
    assert [tile.resource_id for tile in metrics.tiles] == ["metric-12", "metric-13", "metric-14"]
    assert metrics.has_more is False

    releases = catalog_page(client, "release")
    assert len(releases.tiles) == 12
    assert releases.has_more is True


def test_catalog_pager_moves_entities_metrics_and_releases():
    client = _PagingClient()

    class CatalogApp(App):
        def on_mount(self):
            self.client = client
            self.push_screen(DataHubScreen())

    async def wait_for(pilot, predicate):
        for _ in range(40):
            await pilot.pause()
            if predicate():
                return
        raise AssertionError("catalog page did not settle")

    def first_id(screen):
        listing = screen.query_one("#data-hub-list")
        if not listing.children:
            return None
        item = listing.children[0]
        return getattr(getattr(item, "tile", None), "resource_id", None)

    async def drive():
        app = CatalogApp()
        async with app.run_test(size=(90, 28)) as pilot:
            screen = app.screen
            await wait_for(pilot, lambda: first_id(screen) == "entity-0")
            assert str(screen.query_one("#data-hub-page").content) == "1–12"
            assert screen.query_one("#data-hub-prev").disabled is True
            assert screen.query_one("#data-hub-next").disabled is False

            await pilot.click("#data-hub-next")
            await wait_for(pilot, lambda: first_id(screen) == "entity-12")
            assert str(screen.query_one("#data-hub-page").content) == "13–20"
            assert screen.query_one("#data-hub-prev").disabled is False
            assert screen.query_one("#data-hub-next").disabled is True

            await pilot.press("m")
            await wait_for(pilot, lambda: first_id(screen) == "metric-0")
            await pilot.press("]")
            await wait_for(pilot, lambda: first_id(screen) == "metric-12")
            assert str(screen.query_one("#data-hub-page").content) == "13–15"

            await pilot.press("e")
            await wait_for(pilot, lambda: first_id(screen) == "entity-12")

            await pilot.press("l")
            await wait_for(pilot, lambda: first_id(screen) == "rel-0")
            await pilot.click("#data-hub-next")
            await wait_for(pilot, lambda: first_id(screen) == "rel-12")
            await pilot.press("[")
            await wait_for(pilot, lambda: first_id(screen) == "rel-0")

    asyncio.run(drive())


def test_catalog_next_page_scrolls_back_to_top():
    client = _PagingClient()

    class CatalogApp(App):
        def on_mount(self):
            self.client = client
            self.push_screen(DataHubScreen())

    async def wait_for(pilot, predicate):
        for _ in range(40):
            await pilot.pause()
            if predicate():
                return
        raise AssertionError("catalog page did not settle")

    def first_id(screen):
        listing = screen.query_one("#data-hub-list")
        if not listing.children:
            return None
        item = listing.children[0]
        return getattr(getattr(item, "tile", None), "resource_id", None)

    async def drive():
        app = CatalogApp()
        async with app.run_test(size=(90, 24)) as pilot:
            screen = app.screen
            await wait_for(pilot, lambda: first_id(screen) == "entity-0")
            listing = screen.query_one("#data-hub-list")
            wrapper = screen.query_one("#data-hub-scroll")
            listing.scroll_end(animate=False)
            wrapper.scroll_end(animate=False)
            await pilot.pause()
            assert listing.scroll_y > 0 or wrapper.scroll_y > 0
            await pilot.click("#data-hub-next")
            await wait_for(pilot, lambda: first_id(screen) == "entity-12")
            await pilot.pause()
            listing = screen.query_one("#data-hub-list")
            wrapper = screen.query_one("#data-hub-scroll")
            assert listing.scroll_y == 0
            assert wrapper.scroll_y == 0

    asyncio.run(drive())


def test_age_is_a_timestamp_not_a_relative_age():
    assert format_age(datetime(2026, 12, 19, 14, 5)) == "2026-12-19 14:05"
    assert "h" not in format_age(datetime(2026, 12, 19, 14, 5))


def test_observation_rows_use_release_timestamp():
    rows = rows_from_timeseries(
        [_series("CPI", Entity("us", "United States"), 2.8, datetime(2026, 12, 19, 8, 30))]
    )
    assert rows[0].entity == "United States"
    assert rows[0].age == "2026-12-19 08:30"


def test_clicking_a_heading_sorts_the_observations_table():
    rows = [
        ObservationRow("Japan", "CPI", "0.3%", "2026-12-17 09:00", 0.3, "2026-12-17 09:00"),
        ObservationRow("United States", "CPI", "2.8%", "2026-12-19 08:30", 2.8, "2026-12-19 08:30"),
    ]

    class ObsApp(App):
        def on_mount(self):
            self.push_screen(
                LatestObservationsScreen(
                    None,
                    kind="metric",
                    resource_id="cpi",
                    label="CPI",
                    placeholder_rows=rows,
                )
            )

    async def drive():
        app = ObsApp()
        async with app.run_test(size=(90, 24)) as pilot:
            await pilot.pause()
            screen = app.screen
            table = screen.query_one("#latest-obs-table")
            assert table.get_row_at(0)[0] == "United States"
            assert table.get_row_at(0)[3] == "2026-12-19 08:30"
            await pilot.click("#latest-obs-table", offset=(4, 0))
            await pilot.pause()
            assert table.get_row_at(0)[0] == "Japan"
            await pilot.click("#latest-obs-table", offset=(4, 0))
            await pilot.pause()
            assert table.get_row_at(0)[0] == "United States"

    asyncio.run(drive())
