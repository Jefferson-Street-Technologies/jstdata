"""Local Data view persistence and Data landing."""

from __future__ import annotations

import asyncio
from datetime import date

from jstdata.investigation.active import ActiveContext, save_active
from jstdata.investigation.data_hub import DataHubScreen
from jstdata.investigation.data_views import (
    load_data_views,
    migrate_observation_tabs,
    save_data_views,
)
from jstdata.investigation.host import InvestigationHost
from jstdata.investigation.history_screen import HistoryScreen
from jstdata.investigation.model import ResearchContext
from jstdata.investigation.session_store import create_session
from jstdata.investigation.shell.tabs import MinorTab
from jstdata.models import Entity, Metric, Release
from jstdata.onboarding import mark_prompted
from jstdata.ops.event_present import format_event
from jstdata.ops.session_commands import execute


def test_data_views_round_trip_in_sqlite(tmp_path):
    tabs = [
        MinorTab(
            id="obs:entity:united-states",
            label="United States",
            kind="observations",
            payload={"kind": "entity", "id": "united-states", "rows": ["drop-me"]},
        ),
        MinorTab(
            id="metric:cpi",
            label="CPI",
            kind="metric",
            payload={"id": "cpi"},
        ),
    ]
    save_data_views("demo", tabs, "metric:cpi", app_dir=tmp_path)
    loaded, active = load_data_views("demo", app_dir=tmp_path)
    assert [tab.id for tab in loaded] == ["obs:entity:united-states", "metric:cpi"]
    assert loaded[0].payload == {"kind": "entity", "id": "united-states"}
    assert active == "metric:cpi"
    assert (tmp_path / "state.sqlite").exists()


def test_legacy_observation_tabs_fold_into_resource_pages():
    tabs = [
        MinorTab(
            id="obs:entity:united-states",
            label="United States",
            kind="observations",
            payload={"kind": "entity", "id": "united-states"},
        ),
        MinorTab(
            id="metric:cpi",
            label="CPI",
            kind="metric",
            payload={"id": "cpi"},
        ),
    ]
    migrated, active = migrate_observation_tabs(tabs, "obs:entity:united-states")
    assert [tab.id for tab in migrated] == ["entity:united-states", "metric:cpi"]
    assert migrated[0].kind == "entity"
    assert migrated[0].payload == {"id": "united-states", "pane": "observations"}
    assert active == "entity:united-states"


def test_host_starts_on_data_and_restores_views(tmp_path):
    from jstdata.actions.entity_view import EntityScreen
    from jstdata.actions.metric_view import MetricScreen
    from jstdata.models import Entity, Metric

    class Client:
        def get_entity(self, entity_id):
            return Entity(entity_id, "United States")

        def get_metric(self, metric_id):
            return Metric(id=metric_id, name="CPI")

        def get_entity_relations(self, entity_id, direction="outgoing", **kwargs):
            return []

        def get_metric_taxonomies(self, metric_id, limit=100, offset=0):
            return []

        def search_metrics(self, *args, **kwargs):
            return []

        def search_entities(self, *args, **kwargs):
            return []

        def query(self, **kwargs):
            return []

        def __getattr__(self, name):
            return lambda *args, **kwargs: []

    create_session("demo", app_dir=tmp_path)
    save_active(ActiveContext(investigation="demo", session="demo"), app_dir=tmp_path)
    mark_prompted(tmp_path)

    async def open_view():
        app = InvestigationHost(Client(), app_dir=tmp_path)
        async with app.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            assert app.shell_tabs.major == "data"
            assert isinstance(app.screen, DataHubScreen)
            app.open_catalog_tile(
                kind="entity",
                resource_id="united-states",
                label="United States",
            )
            await pilot.pause()
            assert app.shell_tabs.active_id("data") == "entity:united-states"
            tab = app.shell_tabs.get("entity:united-states", major="data")
            assert tab is not None
            assert tab.payload.get("pane") == "observations"
            assert isinstance(app.screen, EntityScreen)
            assert app.screen._pane == "observations"
            app._open_data_resource(
                "entity", "united-states", "United States", pane="metrics"
            )
            await pilot.pause()
            ids = [item.id for item in app.shell_tabs.list_minors("data")]
            assert ids.count("entity:united-states") == 1
            assert "obs:entity:united-states" not in ids
            assert isinstance(app.screen, EntityScreen)
            assert app.screen._pane == "metrics"
            app.open_catalog_tile(kind="metric", resource_id="cpi", label="CPI")
            await pilot.pause()
            assert app.shell_tabs.active_id("data") == "metric:cpi"
            assert isinstance(app.screen, MetricScreen)
            assert app.screen._pane == "observations"
            app._open_data_resource("metric", "cpi", "CPI", pane="definition")
            await pilot.pause()
            ids = [item.id for item in app.shell_tabs.list_minors("data")]
            assert ids.count("metric:cpi") == 1
            assert isinstance(app.screen, MetricScreen)
            assert app.screen._pane == "definition"

    async def restore_view():
        app = InvestigationHost(Client(), app_dir=tmp_path)
        async with app.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            assert app.shell_tabs.major == "data"
            ids = [tab.id for tab in app.shell_tabs.list_minors("data")]
            assert ids[0] == "data-hub"
            assert "entity:united-states" in ids
            assert "metric:cpi" in ids
            assert app.shell_tabs.active_id("data") == "metric:cpi"
            assert isinstance(app.screen, MetricScreen)
            assert app.screen._pane == "definition"

    asyncio.run(open_view())
    asyncio.run(restore_view())


def test_opening_catalog_resources_records_history(tmp_path):
    class Client:
        def get_entity(self, entity_id):
            return Entity(entity_id, "United States")

        def get_metric(self, metric_id):
            return Metric(id=metric_id, name="CPI")

        def get_release(self, release_id):
            return Release(
                id=release_id,
                label="CPI release",
                release_date=date(2026, 12, 1),
                source="BLS",
            )

        def get_entity_relations(self, entity_id, direction="outgoing", **kwargs):
            return []

        def get_metric_taxonomies(self, metric_id, limit=100, offset=0):
            return []

        def search_metrics(self, *args, **kwargs):
            return []

        def search_entities(self, *args, **kwargs):
            return []

        def query(self, **kwargs):
            return []

        def __getattr__(self, name):
            return lambda *args, **kwargs: []

    create_session("demo", app_dir=tmp_path)
    save_active(ActiveContext(investigation="demo", session="demo"), app_dir=tmp_path)
    mark_prompted(tmp_path)

    def history_rows():
        result = execute(
            "history.list", {"limit": 60}, session_id="demo", app_dir=tmp_path
        )
        return list(result.data or [])

    async def wait_for(pilot, predicate):
        for _ in range(80):
            await pilot.pause()
            if predicate():
                return
        raise AssertionError("condition did not settle")

    async def drive():
        app = InvestigationHost(Client(), app_dir=tmp_path)
        async with app.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            app.open_catalog_tile(
                kind="entity", resource_id="united-states", label="United States"
            )
            app.open_catalog_tile(kind="metric", resource_id="cpi", label="CPI")
            app.open_catalog_tile(
                kind="release", resource_id="rel-cpi", label="CPI release"
            )
            app.open_child_view(
                "entity",
                context=ResearchContext(entity=["united-states"]),
                description="United States",
            )
            await wait_for(
                pilot,
                lambda: {
                    event["operation"] for event in history_rows()
                }
                >= {"metadata.entity", "metadata.metric", "metadata.release"}
                and sum(
                    1
                    for event in history_rows()
                    if event["operation"] == "metadata.entity"
                )
                >= 2,
            )
            presented = {
                event["operation"]: format_event(event)
                for event in history_rows()
            }
            assert presented["metadata.entity"].title == "Explored entity"
            assert "united-states" in presented["metadata.entity"].secondary_lines
            assert presented["metadata.metric"].title == "Explored metrics"
            assert "cpi" in presented["metadata.metric"].secondary_lines
            assert presented["metadata.release"].title == "Explored release"
            before_restore = len(history_rows())
            app.switch_major_tab("history")
            await wait_for(pilot, lambda: isinstance(app.screen, HistoryScreen))
            table_text = " ".join(
                str(cell)
                for row in app.screen.query_one("#history-list").ordered_rows
                for cell in app.screen.query_one("#history-list").get_row(row.key)
            )
            assert "Explored entity" in table_text
            assert "Explored metrics" in table_text
            assert "Explored release" in table_text

        restored = InvestigationHost(Client(), app_dir=tmp_path)
        async with restored.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            await wait_for(pilot, lambda: restored.shell_tabs.active_id("data"))
            assert len(history_rows()) == before_restore

    asyncio.run(drive())


def test_query_tables_and_notes_open_on_research(tmp_path):
    from types import SimpleNamespace

    from textual.widgets import DataTable

    from jstdata.actions.table import TableScreen
    from jstdata.investigation.research_overview import ResearchOverview

    class Client:
        def query(self, **kwargs):
            if kwargs.get("offset"):
                return []
            return [
                SimpleNamespace(
                    series=SimpleNamespace(
                        id="annual-gdp",
                        metric_id="gdp",
                        frequency="annual",
                        units="USD",
                        entities=[SimpleNamespace(id="us", label="US")],
                    ),
                    observations=[
                        SimpleNamespace(
                            observation_timestamp="2024-01-01",
                            release_timestamp="2025-01-01",
                            value=12,
                            release_id="filing",
                        )
                    ],
                )
            ]

        def get_metric(self, metric_id):
            return SimpleNamespace(id=metric_id, label="GDP")

        def get_entity(self, entity_id):
            return SimpleNamespace(id=entity_id, label="US")

        def __getattr__(self, name):
            return lambda *args, **kwargs: []

    create_session("demo", app_dir=tmp_path)
    save_active(ActiveContext(investigation="demo", session="demo"), app_dir=tmp_path)
    mark_prompted(tmp_path)
    created = execute(
        "query.add",
        {"name": "GDP", "metric": ["gdp"], "entity": ["us"]},
        session_id="demo",
        app_dir=tmp_path,
    )
    assert created.status == "success"

    async def wait_for(pilot, predicate):
        for _ in range(40):
            await pilot.pause()
            if predicate():
                return
        raise AssertionError("condition did not settle")

    async def drive():
        app = InvestigationHost(Client(), app_dir=tmp_path)
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            app.switch_major_tab("research")
            await wait_for(pilot, lambda: isinstance(app.screen, ResearchOverview))
            sidebar = app.screen.query_one("#shell-sidebar")
            assert "Queries" in str(sidebar.query_one("#sidebar-queries-kicker").content)
            assert "Notes" in str(sidebar.query_one("#sidebar-notes-kicker").content)
            assert not any(
                "Views" in str(getattr(label, "content", ""))
                for label in sidebar.query("Label")
            )
            app.open_query_view(1)
            await wait_for(pilot, lambda: isinstance(app.screen, TableScreen))
            assert app.shell_tabs.major == "research"
            assert app.shell_tabs.active_id("research") == "table:q:1"
            assert any(
                tab.id == "table:q:1" for tab in app.shell_tabs.list_minors("research")
            )
            assert not any(
                tab.kind == "table" for tab in app.shell_tabs.list_minors("data")
            )
            await wait_for(
                pilot,
                lambda: list(app.screen.query(DataTable))
                and app.screen.query_one(DataTable).row_count >= 1,
            )
            saved = app.save_current_view_as_note()
            assert saved and saved["note_id"] == "n-1"
            sidebar = app.screen.query_one("#shell-sidebar")
            await wait_for(
                pilot,
                lambda: any(
                    getattr(row, "note_id", None) == "n-1"
                    for row in sidebar.query("*")
                ),
            )
            note_row = next(
                row
                for row in sidebar.query("*")
                if getattr(row, "note_id", None) == "n-1"
            )
            await pilot.click(note_row)
            await wait_for(pilot, lambda: isinstance(app.screen, TableScreen))
            assert app.shell_tabs.major == "research"
            assert app.shell_tabs.active_id("research") == "note:n-1"
            assert not any(
                tab.kind == "table" for tab in app.shell_tabs.list_minors("data")
            )

        restored = InvestigationHost(Client(), app_dir=tmp_path)
        async with restored.run_test(size=(110, 30)) as pilot:
            await wait_for(pilot, lambda: restored.shell_tabs.active_id("data"))
            assert not any(
                tab.kind == "table" for tab in restored.shell_tabs.list_minors("data")
            )
            restored.switch_major_tab("research")
            await wait_for(pilot, lambda: isinstance(restored.screen, ResearchOverview))
            restored.open_sidebar_note("n-1")
            await wait_for(pilot, lambda: isinstance(restored.screen, TableScreen))
            assert restored.shell_tabs.major == "research"
            assert restored.shell_tabs.active_id("research") == "note:n-1"

    asyncio.run(drive())
