from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest
from textual.app import App
from textual.widgets import Button, DataTable, Input, Select, Static

from jstdata.actions.series_view import SeriesScreen
from jstdata.actions.table import TableScreen
from jstdata.investigation.analytical import (
    MAX_TABLE_SERIES,
    AnalyticalConfig,
    evaluate_table,
)
from jstdata.investigation.model import Query, Workspace


def observation(day, value, release=None, release_id="filing"):
    return SimpleNamespace(
        observation_timestamp=day,
        release_timestamp=release or day,
        release_id=release_id,
        value=value,
    )


def series(sid, entity, *obs, metric="gdp", frequency="annual", units="USD"):
    return SimpleNamespace(
        series=SimpleNamespace(
            id=sid,
            metric_id=metric,
            entities=[SimpleNamespace(id=entity, label=entity.upper())],
            frequency=frequency,
            units=units,
        ),
        observations=list(obs),
    )


class TableClient:
    def __init__(self, *rows):
        self.rows = rows
        self.requests = []
        self.histories = []

    def query(self, *, limit, offset, **kwargs):
        self.requests.append({"offset": offset, "limit": limit, **kwargs})
        return list(self.rows[offset : offset + limit])

    def get_series_observations(self, series_id, **kwargs):
        self.histories.append((series_id, kwargs))
        observations = next(
            ts.observations for ts in self.rows if ts.series.id == series_id
        )
        offset, limit = kwargs["offset"], kwargs["limit"]
        return observations[offset : offset + limit]


def test_cross_section_ranks_filters_and_cites_the_exact_displayed_vintage():
    client = TableClient(
        series("s-b", "b", observation("2025-01-01", 20)),
        series("s-a", "a", observation("2025-01-01", 10)),
        series("s-c", "c", observation("2025-01-01", 40)),
    )
    query = Query(
        1, metric=["gdp"], entity=["b", "a", "missing", "c"], as_of="2025-12-31"
    )
    cfg = AnalyticalConfig(
        "view",
        "cross_section",
        1,
        sort_by="value",
        sort_direction="asc",
        min_value=10.0,
        max_value=20.0,
        value_column="gdp",
        chart=True,
    )
    original = query.to_dict()
    result = evaluate_table(client, query, cfg)
    assert not result["blocked"]
    assert result["columns"] == [{"id": "gdp", "label": "gdp", "units": "USD"}]
    assert [(row["id"], row["values"]["gdp"]) for row in result["rows"]] == [
        ("a", 10),
        ("b", 20),
    ]
    assert result["provenance"]["series_ids"] == ["s-a", "s-b"]
    assert result["provenance"]["cells"]["a"]["gdp"]["release_id"] == "filing"
    assert client.requests[0]["as_of"] == query.as_of
    assert client.requests[0]["sort_by"] == "id"
    assert query.to_dict() == original
    assert AnalyticalConfig.from_dict(cfg.to_dict()) == cfg
    json.dumps(result, allow_nan=False)


def test_latest_common_and_dated_cross_section_are_not_latest_per_series():
    client = TableClient(
        series(
            "s-a", "a", observation("2025-01-01", 11), observation("2024-01-01", 10)
        ),
        series("s-b", "b", observation("2024-01-01", 20)),
    )
    query = Query(1, metric=["gdp"], entity=["a", "b"])
    cfg = AnalyticalConfig("view", "cross_section", 1, observation="latest_common")
    common = evaluate_table(client, query, cfg)
    assert common["provenance"]["common_period"] == "2024-01-01"
    assert [row["values"]["gdp"] for row in common["rows"]] == [10, 20]
    assert client.requests[0]["tail"] == cfg.history_tail
    dated = evaluate_table(
        client,
        query,
        replace(
            cfg,
            observation="latest",
            from_="2025-01-01",
            to="2025-01-01",
        ),
    )
    assert dated["provenance"]["series_ids"] == ["s-a"]
    assert [row["values"]["gdp"] for row in dated["rows"]] == [11, None]
    assert len(client.histories) == 2
    assert client.histories[0][1]["start_date"] == "2025-01-01"
    assert "start_date" not in client.requests[-1]


def test_periods_are_deterministic_with_revisions_and_keep_cell_provenance_after_transpose():
    older = observation("2020-01-01", 5, "2020-02-01", "old")
    newer = observation("2020-01-01", 7, "2020-04-01", "new")
    client = TableClient(
        series("s-a", "a", newer, older, newer),
        series("s-b", "b", observation("2020-01-01", 99)),
    )
    query = Query(1, series=["s-a", "s-b"])
    cfg = AnalyticalConfig("view", "time_series", 1, transpose=True)
    result = evaluate_table(client, query, cfg)
    assert (result["row_axis"], result["column_axis"]) == ("entity", "period")
    assert result["rows"][0]["values"] == {"2020-01-01": 7}
    assert result["provenance"]["cells"]["a"]["2020-01-01"]["release_id"] == "new"
    assert evaluate_table(client, replace(query, as_of="2020-03-01"), cfg)["rows"][0][
        "values"
    ] == {"2020-01-01": 5}


def test_missing_value_in_latest_vintage_does_not_resurrect_an_older_number():
    client = TableClient(
        series(
            "s-a",
            "a",
            observation("2025-01-01", 100, "2025-02-01"),
            observation("2025-01-01", None, "2025-03-01"),
        )
    )
    query = Query(1, metric=["gdp"], entity=["a"])
    result = evaluate_table(client, query, AnalyticalConfig("view", "cross_section", 1))
    assert result["rows"][0]["values"]["gdp"] is None
    assert not result["provenance"]["series_ids"]


@pytest.mark.parametrize(
    ("other", "code"),
    [
        (series("s-b", "a", observation("2025-01-01", 11)), "duplicate_series"),
        (series("s-b", "b", frequency="monthly"), "mixed_frequency"),
        (series("s-b", "b", frequency="?"), "mixed_frequency"),
        (series("s-b", "b", units="barrels"), "mixed_units"),
        (series("s-a", "a", observation("2025-01-01", 11)), "conflicting_observations"),
    ],
)
def test_incomparable_or_ambiguous_evidence_is_blocked(other, code):
    query = Query(1, metric=["gdp"], entity=["a", "b"])
    cfg = AnalyticalConfig("view", "cross_section", 1)
    result = evaluate_table(
        TableClient(series("s-a", "a", observation("2025-01-01", 9)), other), query, cfg
    )
    assert result["blocked"]
    assert result["rows"] == []
    assert result["provenance"]["cells"] == {}
    assert result["issues"][0]["code"] == code


def test_partial_results_are_not_silently_returned_as_a_complete_population():
    data = [
        series(f"s{i:03}", str(i), observation("2025-01-01", i))
        for i in range(MAX_TABLE_SERIES + 1)
    ]
    cfg = AnalyticalConfig("view", "cross_section", 1, sort_by="value")
    query = Query(1, metric=["gdp"], taxonomy="country")
    client = TableClient(*data[:51])
    assert len(evaluate_table(client, query, cfg)["rows"]) == 51
    assert len(client.requests) == 2
    client = TableClient(*data)
    result = evaluate_table(client, query, cfg)
    assert result["blocked"]
    assert result["issues"][0]["code"] == "series_limit"
    assert result["rows"] == []
    assert client.requests[-1]["limit"] == 1


def test_outdated_subset_never_falls_back_to_the_entire_query():
    client = TableClient()
    query = Query(1, metric=["gdp"], entity=["a", "b"])
    cfg = AnalyticalConfig("view", "cross_section", 1, entity=["removed"])
    result = evaluate_table(client, query, cfg)
    assert result["blocked"] and result["issues"][0]["code"] == "unavailable_members"
    assert client.requests == []


class TableHarness(App):
    def __init__(self, client, query, config):
        super().__init__()
        self.named_query = query
        self.table = TableScreen(client, Workspace(), config=config)
        self.saved_note = None
        self.remembered = None

    def on_mount(self):
        self.push_screen(self.table)

    def analytical_query_for_table(self, query_id):
        return self.named_query if self.named_query.id == query_id else None

    def remember_research_table_config(self, config):
        self.remembered = config

    def save_current_view_as_note(self, config):
        self.saved_note = config


def test_legacy_workspace_table_loads_on_request_and_keeps_drill_provenance():
    async def run():
        client = TableClient(series("s-a", "a", observation("2025-01-01", 20)))

        class Host(App):
            def on_mount(self):
                self.push_screen(
                    TableScreen(client, Workspace(metric=["gdp"], entity=["a"]))
                )

        app = Host()
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            assert client.requests == []
            await pilot.press("r")
            await app.workers.wait_for_complete()
            grid = app.screen.query_one("#research-grid", DataTable)
            assert grid.get_row("a") == ["A", "20"]
            options = app.screen._drill_options()
            assert [option.action_type for option in options] == [
                "entity",
                "metric",
                "release",
            ]
            assert options[-1].context.release == ["filing"]
            assert not app.screen.query("#research-controls")

    asyncio.run(run())


def test_saved_view_reopens_at_the_same_settings_through_the_host_evaluator():
    async def run():
        class Host(TableHarness):
            def evaluate_research_table(self, config, *, should_cancel=None):
                self.evaluated = config
                return evaluate_table(
                    self.table.client,
                    self.named_query,
                    config,
                    should_cancel=should_cancel,
                )

        client = TableClient(series("s-a", "a", observation("2025-01-01", 20)))
        query = Query(1, metric=["gdp"], entity=["a"])
        config = AnalyticalConfig(
            "saved-view",
            "cross_section",
            1,
            observation="latest_common",
            from_="2025-01-01",
            to="2025-01-01",
            value_column="gdp",
            min_value=15,
            max_value=25,
            chart=True,
        )
        app = Host(client, query, config)
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            assert app.evaluated == config
            assert (
                app.table.query_one("#research-observation", Select).value
                == "latest_common"
            )
            assert app.table.query_one("#research-period", Input).value == "2025-01-01"
            assert app.table.query_one("#research-chart").display
            assert not app.table.query_one("#research-grid").display

    asyncio.run(run())


def test_note_saves_a_query_view_without_observations_but_not_invalid_bounds():
    async def run():
        query = Query(1, metric=["gdp"], entity=["a"])
        config = AnalyticalConfig("view", "cross_section", 1)
        app = TableHarness(TableClient(), query, config)
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            screen = app.table
            save = screen.query_one("#research-save-note", Button)
            assert not screen._result["provenance"]["series_ids"]
            assert not save.disabled
            await pilot.click("#research-save-note")
            assert app.saved_note == config

            screen.query_one("#research-min", Input).value = "10"
            screen.query_one("#research-max", Input).value = "5"
            await pilot.pause()
            assert save.disabled
            screen.query_one("#research-max", Input).value = "20"
            await pilot.pause()
            assert not save.disabled

        app = TableHarness(TableClient(), query, replace(config, query_id=2))
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            assert app.table.query_one("#research-save-note", Button).disabled

    asyncio.run(run())


def test_compact_table_loads_reactively_and_saves_exact_chart_configuration():
    async def run():
        client = TableClient(
            series("s-a", "a", observation("2025-01-01", 10)),
            series("s-b", "b", observation("2025-01-01", 20)),
            series("s-c", "c", observation("2025-01-01", 30)),
        )
        query = Query(1, name="Countries", metric=["gdp"], entity=["a", "b", "c"])
        app = TableHarness(client, query, AnalyticalConfig("view", "cross_section", 1))
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            screen = app.table
            grid = screen.query_one("#research-grid", DataTable)
            chart = screen.query_one("#research-chart")
            bounds = [
                screen.query_one(f"#research-{which}", Input)
                for which in ("min", "max")
            ]
            assert grid.display and not chart.display and grid.row_count == 3
            assert len(client.requests) == 1
            assert (
                bounds[0].region.y
                == bounds[1].region.y
                == screen.query_one("#research-sort").region.y
            )
            assert not list(screen.query("#research-undo"))
            assert not list(screen.query("TextArea"))

            bounds[0].value = "15"
            bounds[1].value = "25"
            await pilot.pause()
            await app.workers.wait_for_complete()
            assert grid.row_count == 1
            assert grid.get_row("b") == ["B", "20"]
            await pilot.click("#research-sort")
            await app.workers.wait_for_complete()
            await pilot.click("#research-toggle-chart")
            assert chart.display and not grid.display
            assert "B" in str(screen.query_one("#research-chart-text", Static).render())
            await pilot.click("#research-save-note")
            assert app.saved_note == app.remembered
            assert app.saved_note.chart
            assert app.saved_note.min_value == 15
            assert app.saved_note.max_value == 25
            assert app.saved_note.sort_by == "value"

            await pilot.click("#research-toggle-chart")
            screen.query_one("#research-layout", Select).value = "time_series"
            await pilot.pause()
            await app.workers.wait_for_complete()
            assert grid.display and not chart.display
            assert app.remembered.kind == "time_series"
            assert grid.row_count == 1
            grid.focus()
            await pilot.press("tab")
            assert grid.cursor_type == "column"
            assert {option.action_type for option in screen._drill_options()} == {
                "entity",
                "metric",
                "release",
            }

    asyncio.run(run())


def test_series_drill_opens_research_directly_and_collects_onto_a_query():
    async def run():
        metadata = series("s-a", "a").series
        metadata.label = "Country GDP"
        metadata.source = "Source"
        metadata.seasonal_adjustment = ""
        metadata.last_updated = "2025-01-01"

        class Host(App):
            def on_mount(self):
                client = SimpleNamespace(get_series=lambda _: metadata)
                self.push_screen(
                    SeriesScreen(client, Workspace(), series_id=metadata.id)
                )

            def open_research_series(self, sid, label):
                self.drill = sid, label

            def _collect_resource(self, kind, sid):
                self.collected = kind, sid

        app = Host()
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.click("#series-plot")
            assert app.drill == ("s-a", "Country GDP")
            app.screen.action_collect()
            assert app.collected == ("series", "s-a")
            assert app.screen.workspace.series == []

    asyncio.run(run())


def test_cancelling_a_load_does_not_allow_its_result_to_replace_a_newer_generation():
    async def run():
        started = Event()
        release = Event()
        older = series("s-a", "a", observation("2025-01-01", 10))
        newer = series("s-a", "a", observation("2025-01-01", 99))

        class Client(TableClient):
            def query(self, **kwargs):
                if not started.is_set():
                    started.set()
                    assert release.wait(5)
                    return [older]
                return [newer]

        query = Query(1, metric=["gdp"], entity=["a"])
        app = TableHarness(
            Client(), query, AnalyticalConfig("view", "cross_section", 1)
        )
        try:
            async with app.run_test(size=(110, 30)) as pilot:
                assert await asyncio.to_thread(started.wait, 2)
                await pilot.click("#research-load")
                status = app.table.query_one("#research-result", Static)
                assert "cancelled" in str(status.render())
                await pilot.press("r")
                await app.workers.wait_for_complete()
                release.set()
                await pilot.pause()
                grid = app.table.query_one("#research-grid", DataTable)
                assert grid.get_row("a") == ["A", "99"]
        finally:
            release.set()

    asyncio.run(run())
