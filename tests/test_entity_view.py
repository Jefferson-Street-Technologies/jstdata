"""Entity page metrics list by most recently updated."""

from __future__ import annotations

import asyncio
from datetime import datetime

from textual.app import App
from textual.widgets import Label, ListView

from jstdata.actions.entity_view import EntityScreen, MetricAssocRow, metric_list_sort_by
from jstdata.actions.metric_view import MetricScreen
from jstdata.investigation.active import ActiveContext, save_active
from jstdata.investigation.host import InvestigationHost
from jstdata.investigation.model import ResearchContext, Workspace
from jstdata.investigation.query_pick_drawer import QueryPickDrawer
from jstdata.investigation.session_store import create_session, load_session
from jstdata.investigation.ui_primitives import ActionButton
from jstdata.models import Entity, Metric, MetricVariant
from jstdata.onboarding import mark_prompted
from jstdata.ops.session_commands import execute


def test_metric_list_sort_by_recency_unless_filtered():
    assert metric_list_sort_by(None) == "last_updated"
    assert metric_list_sort_by("") == "last_updated"
    assert metric_list_sort_by("   ") == "last_updated"
    assert metric_list_sort_by("gdp") is None


class _EntityClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.metrics = [
            Metric(
                id="unemployment-rate",
                name="Unemployment Rate",
                variants=[MetricVariant("Monthly", "BLS", "SA", "Percent", 1)],
                last_updated=datetime(2026, 12, 19, 16, 0),
            ),
            Metric(
                id="cpi",
                name="CPI",
                variants=[MetricVariant("Monthly", "BLS", "NSA", "Index", 1)],
                last_updated=datetime(2026, 12, 18, 9, 0),
            ),
            Metric(
                id="gdp",
                name="GDP",
                variants=[MetricVariant("Quarterly", "BEA", "SAAR", "USD", 1)],
                last_updated=datetime(2026, 11, 1, 8, 30),
            ),
        ]

    def get_entity(self, entity_id):
        return Entity(entity_id, "United States")

    def get_entity_relations(self, entity_id, direction="outgoing", **kwargs):
        return []

    def search_metrics(
        self,
        query=None,
        entity=None,
        limit=5,
        offset=0,
        sort_by=None,
        **kwargs,
    ):
        self.calls.append(
            {
                "query": query,
                "entity": entity,
                "limit": limit,
                "offset": offset,
                "sort_by": sort_by,
            }
        )
        rows = list(self.metrics)
        if query:
            needle = str(query).lower()
            rows = [m for m in rows if needle in (m.name or "").lower()]
        return rows[offset : offset + limit]

    def query(self, **kwargs):
        return []


def test_entity_page_can_open_on_observations_tab():
    client = _EntityClient()
    screen = EntityScreen(
        client,
        Workspace(),
        input_context=ResearchContext(entity=["united-states"]),
        pane="observations",
    )

    class EntityApp(App):
        def on_mount(self) -> None:
            self.push_screen(screen)

    async def drive() -> None:
        app = EntityApp()
        async with app.run_test(size=(100, 30)) as pilot:
            for _ in range(40):
                await pilot.pause()
                if screen._pane == "observations" and screen.query("#latest-obs-table"):
                    break
            assert screen._pane == "observations"
            assert screen.query_one("#entity-tab-observations")
            assert screen.query_one("#entity-observations").display is True
            assert screen.query_one("#metrics-list").display is False

    asyncio.run(drive())


def test_entity_page_lists_metrics_by_recency():
    client = _EntityClient()
    screen = EntityScreen(
        client,
        Workspace(),
        input_context=ResearchContext(entity=["united-states"]),
    )

    class EntityApp(App):
        def on_mount(self) -> None:
            self.push_screen(screen)

    async def wait_for(pilot, predicate):
        for _ in range(40):
            await pilot.pause()
            if predicate():
                return
        raise AssertionError("entity metrics did not load")

    async def drive() -> None:
        app = EntityApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await wait_for(pilot, lambda: screen._loaded and len(screen._metrics) == 3)
            assert client.calls[0]["entity"] == "united-states"
            assert client.calls[0]["query"] is None
            assert client.calls[0]["sort_by"] == "last_updated"
            assert [m.id for m in screen._metrics] == [
                "unemployment-rate",
                "cpi",
                "gdp",
            ]
            listing = screen.query_one("#metrics-list", ListView)
            rows = [child for child in listing.children if isinstance(child, MetricAssocRow)]
            assert [row.metric.id for row in rows] == [
                "unemployment-rate",
                "cpi",
                "gdp",
            ]
            meta = rows[0].query_one(".assoc-meta", Label)
            assert "2026-12-19 16:00" in str(meta.content)

            screen._filter_query = "gdp"
            screen.load_entity(reset=True, reset_meta=False)
            await wait_for(
                pilot,
                lambda: screen._loaded
                and [m.id for m in screen._metrics] == ["gdp"]
                and client.calls[-1]["query"] == "gdp",
            )
            assert client.calls[-1]["sort_by"] is None

    asyncio.run(drive())


class _HostClient:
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


def _host_app(tmp_path):
    create_session("demo", app_dir=tmp_path)
    save_active(ActiveContext(investigation="demo", session="demo"), app_dir=tmp_path)
    mark_prompted(tmp_path)
    return InvestigationHost(_HostClient(), app_dir=tmp_path)


async def _wait_for(pilot, predicate):
    for _ in range(40):
        await pilot.pause()
        if predicate():
            return
    raise AssertionError("condition did not settle")


def test_entity_page_replaces_hint_with_add_to_query_button():
    screen = EntityScreen(
        _EntityClient(),
        Workspace(),
        input_context=ResearchContext(entity=["united-states"]),
    )

    class EntityApp(App):
        def on_mount(self) -> None:
            self.push_screen(screen)

    async def drive() -> None:
        app = EntityApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await _wait_for(pilot, lambda: screen.query("#entity-add-query"))
            button = screen.query_one("#entity-add-query", ActionButton)
            assert "Add to query" in str(button.render())
            assert not screen.query("#entity-actions")
            body = " ".join(str(widget.render()) for widget in screen.query("Static"))
            assert "Inspect metric" not in body
            assert "Collect metric" not in body

    asyncio.run(drive())


def test_metric_page_replaces_hint_with_add_to_query_button():
    screen = MetricScreen(
        _HostClient(),
        Workspace(),
        input_context=ResearchContext(metric=["cpi"]),
    )

    class MetricApp(App):
        def on_mount(self) -> None:
            self.push_screen(screen)

    async def drive() -> None:
        app = MetricApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await _wait_for(pilot, lambda: screen.query("#metric-add-query"))
            button = screen.query_one("#metric-add-query", ActionButton)
            assert "Add to query" in str(button.render())
            assert not screen.query("#metric-actions")
            body = " ".join(str(widget.render()) for widget in screen.query("Static"))
            assert "Inspect entity" not in body
            assert "Collect entity" not in body

    asyncio.run(drive())


def test_entity_add_to_query_can_create_a_new_query(tmp_path):
    app = _host_app(tmp_path)

    async def drive() -> None:
        async with app.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            app._open_data_resource("entity", "united-states", "United States")
            await _wait_for(pilot, lambda: isinstance(app.screen, EntityScreen))
            await pilot.click("#entity-add-query")
            await _wait_for(
                pilot,
                lambda: isinstance(app.screen, QueryPickDrawer)
                and app.screen.query_one("#qpick-list").index == 0,
            )
            await pilot.press("enter")
            await _wait_for(
                pilot,
                lambda: any(
                    "united-states" in query.entity
                    for query in load_session("demo", app_dir=tmp_path).queries.values()
                ),
            )
            session = load_session("demo", app_dir=tmp_path)
            added = next(iter(session.queries.values()))
            assert added.entity == ["united-states"]

    asyncio.run(drive())


def test_entity_add_to_query_can_choose_an_existing_query(tmp_path):
    create_session("demo", app_dir=tmp_path)
    save_active(ActiveContext(investigation="demo", session="demo"), app_dir=tmp_path)
    mark_prompted(tmp_path)
    created = execute(
        "query.add",
        {"name": "Macro", "metric": ["cpi"]},
        session_id="demo",
        app_dir=tmp_path,
    )
    assert created.status == "success"
    query_id = created.data["query_id"]
    app = InvestigationHost(_HostClient(), app_dir=tmp_path)

    async def drive() -> None:
        async with app.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            app._open_data_resource("entity", "united-states", "United States")
            await _wait_for(pilot, lambda: isinstance(app.screen, EntityScreen))
            await pilot.click("#entity-add-query")
            await _wait_for(
                pilot,
                lambda: isinstance(app.screen, QueryPickDrawer)
                and app.screen.query_one("#qpick-list").index == 0
                and len(app.screen.query_one("#qpick-list").children) == 2,
            )
            await pilot.press("down")
            await pilot.press("enter")
            await _wait_for(
                pilot,
                lambda: "united-states"
                in load_session("demo", app_dir=tmp_path).queries[query_id].entity,
            )
            query = load_session("demo", app_dir=tmp_path).queries[query_id]
            assert query.metric == ["cpi"]
            assert query.entity == ["united-states"]

    asyncio.run(drive())


def test_metric_add_to_query_can_create_a_new_query(tmp_path):
    app = _host_app(tmp_path)

    async def drive() -> None:
        async with app.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            app._open_data_resource("metric", "cpi", "CPI")
            await _wait_for(pilot, lambda: isinstance(app.screen, MetricScreen))
            await pilot.click("#metric-add-query")
            await _wait_for(
                pilot,
                lambda: isinstance(app.screen, QueryPickDrawer)
                and app.screen.query_one("#qpick-list").index == 0,
            )
            await pilot.press("n")
            await _wait_for(
                pilot,
                lambda: any(
                    "cpi" in query.metric
                    for query in load_session("demo", app_dir=tmp_path).queries.values()
                ),
            )
            session = load_session("demo", app_dir=tmp_path)
            added = next(iter(session.queries.values()))
            assert added.metric == ["cpi"]

    asyncio.run(drive())
