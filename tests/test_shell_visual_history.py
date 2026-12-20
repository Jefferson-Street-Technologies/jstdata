"""Mounted coverage for the Session shell and compact History feed."""

import asyncio

import pytest
from textual.app import App
from textual.widgets import DataTable, ListView

from jstdata.actions.screen import BaseScreen
from jstdata.investigation.data_hub import DataHubScreen
from jstdata.investigation.history_screen import HistoryScreen
from jstdata.investigation.session_store import create_session
from jstdata.investigation.shell import MajorTabBar, PaneBar, ResearchSidebar
from jstdata.investigation.shell.themes import (
    MOSS_PAPER,
    NOCTURNE_SAGE,
    register_shell_themes,
)
from jstdata.investigation.shell.widgets import _SidebarQueryRow
from jstdata.investigation.universal_search import UniversalSearchModal, _Hit
from jstdata.ops.event_present import event_objects
from jstdata.ops.runner import get_store
from jstdata.ops.session_commands import execute


def _widget_text(widget):
    return str(widget.content if hasattr(widget, "content") else widget.renderable)


class _ShellApp(App):
    def __init__(self, screen, *, major="data"):
        super().__init__()
        register_shell_themes(self)
        self.front = screen
        self.major = major
        self.requests = []

    def on_mount(self):
        self.push_screen(self.front)

    def refresh_shell_chrome(self, screen):
        screen.query_one(MajorTabBar).set_active(self.major)
        pane = screen.query_one(PaneBar)
        order = [] if self.major == "history" else ["hub", "detail"]
        pane.set_tabs(
            order,
            labels={"hub": "Data hub", "detail": "[Literal] 市場 Very long label"},
            active="detail",
        )

    def switch_major_tab(self, major):
        self.major = major
        self.refresh_shell_chrome(self.front)

    def select_minor_tab(self, tab_id):
        self.requests.append(("view", tab_id))

    def close_minor_tab(self, tab_id):
        self.requests.append(("close", tab_id))

    def action_new_minor_tab(self):
        self.requests.append(("new",))

    def open_history_event(self, event_id):
        self.requests.append(("inspect", event_id))

    def rerun_history_event(self, event_id):
        self.requests.append(("rerun", event_id))

    def undo_last_session_change(self):
        self.requests.append(("undo",))


def test_shell_underline_rail_and_context_help():
    async def drive():
        screen = BaseScreen()
        app = _ShellApp(screen)
        async with app.run_test(size=(72, 22)) as pilot:
            major = screen.query_one(MajorTabBar)
            pane = screen.query_one(PaneBar)
            nav = screen.query_one("#shell-navigation")
            drawer = screen.query_one("#shell-help")
            assert app.theme == NOCTURNE_SAGE.name
            assert "━━━━" in major.render().plain.splitlines()[1]
            assert "[Literal]" in pane.render().plain
            assert "▌" in pane.render().plain.splitlines()[2]
            assert nav.region.right == screen.query_one("#shell-body").region.x
            assert screen.query_one("#cmd-bar").region.height == 1
            assert not drawer.display

            await pilot.click("#shell-pane-bar", offset=(4, 1))
            await pilot.click("#shell-pane-bar", offset=(pane.size.width - 2, 2))
            await pilot.click("#shell-pane-bar", offset=(4, 3))
            assert app.requests == [("view", "hub"), ("close", "detail"), ("new",)]

            await pilot.press("2")
            assert app.major == "research"
            await pilot.press("3")
            assert app.major == "history"
            await pilot.press("1")
            assert app.major == "data"

            await pilot.press("question_mark")
            assert drawer.display
            assert "Switch views" in _widget_text(screen.query_one("#shell-help-keys"))
            await pilot.press("escape")
            assert not drawer.display

            app.theme = MOSS_PAPER.name
            await pilot.pause()
            assert screen.styles.background.hex.lower() == MOSS_PAPER.background
            history_start, _, _ = major._hits[2]
            await pilot.click("#shell-major-tabs", offset=(history_start + 2, 1))
            assert app.major == "history"
            assert not pane.display
            assert not nav.display
            assert screen.query_one("#shell-body").region.x == screen.region.x

    asyncio.run(drive())


def test_research_rail_shows_all_queries_without_publication_state():
    class ResearchApp(_ShellApp):
        def refresh_shell_chrome(self, screen):
            super().refresh_shell_chrome(screen)
            screen.query_one(ResearchSidebar).refresh_queries(
                [
                    {"id": 1, "name": "First private query", "in_report": False},
                    {
                        "id": 2,
                        "metrics": [("gdp", "Gross domestic product")],
                        "in_report": False,
                    },
                    {"id": 3, "name": "Second private query", "in_report": False},
                    {"id": 4, "name": "Third private query", "in_report": False},
                    {"id": 5, "name": "Published legacy query", "in_report": True},
                ],
                active_query_id=2,
            )

        def open_query_view(self, query_id):
            self.requests.append(("query", query_id))

    async def drive():
        screen = BaseScreen()
        app = ResearchApp(screen, major="research")
        async with app.run_test(size=(95, 24)) as pilot:
            await pilot.pause()
            sidebar = screen.query_one(ResearchSidebar)
            rows = list(sidebar.query(_SidebarQueryRow))
            assert [row.query_id for row in rows] == [1, 2, 3, 4, 5]
            assert rows[1].has_class("-active")
            assert rows[1].has_class("-expanded")
            assert _widget_text(rows[1].query_one(".sidebar-q-title")) == "Query 2"
            assert not sidebar.query(".sidebar-q-kicker")
            assert any(
                _widget_text(label) == "Gross domestic product"
                for label in sidebar.query(".sqc-item-label")
            )

            title = rows[0].query_one(".sidebar-q-title")
            await pilot.click(title, offset=(1, 0))
            assert app.requests == [("query", 1)]

            await pilot.click(rows[1].query_one(".sidebar-q-chevron"))
            rows = list(sidebar.query(_SidebarQueryRow))
            assert not rows[1].has_class("-expanded")
            await pilot.click(rows[3].query_one(".sidebar-q-title"), offset=(1, 0))
            assert app.requests == [("query", 1), ("query", 4)]

    asyncio.run(drive())


@pytest.mark.parametrize("use_session_op", [False, True])
def test_history_feed_filters_old_rows_and_loads_details_on_request(
    tmp_path, monkeypatch, use_session_op
):
    create_session("sample", app_dir=tmp_path)
    store = get_store(app_dir=tmp_path)
    artifact_id = store.write_artifact(
        operation="query.add",
        inputs={"name": "GDP [real]"},
        data={"query": {"name": "GDP [real]"}},
    )

    def log(i, operation, actor, inputs=None, artifact=None):
        time = f"2026-04-04T10:{i:02d}:00+00:00"
        store.record_event(
            event_id=f"id-{i}",
            operation=operation,
            actor=actor,
            inputs=inputs or {},
            status="success",
            started_at=time,
            completed_at=time,
            duration_ms=10,
            artifact_id=artifact,
            project_id="sample",
            investigation_id="sample",
        )

    # More recent unrelated rows must not hide old Query/Note rows.
    log(1, "note.add", "cli", {"query_id": 1})
    log(2, "query.add", "assistant", {"name": "GDP [real]"}, artifact_id)
    log(3, "note.edit", "assistant", {"note_id": "n1", "title": "Finding"})
    log(4, "search.metrics", "tui", {"query": "GDP"})
    log(5, "search.entities", "agent:review", {"query": "US"})
    log(6, "search.metrics", "assistant", {"query": "GDP"})
    reads = []
    load = store.load_artifact_data

    def read(artifact_id):
        reads.append(artifact_id)
        return load(artifact_id)

    monkeypatch.setattr(store, "load_artifact_data", read)
    monkeypatch.setattr(
        "jstdata.investigation.history_screen.get_store", lambda **_: store
    )

    async def drive():
        screen = HistoryScreen(
            project_id="sample", investigation_id="sample", app_dir=tmp_path, limit=2
        )
        app = _ShellApp(screen, major="history")
        if use_session_op:
            app.list_history_events = lambda **filters: execute(
                "history.list", filters, session_id="sample", app_dir=tmp_path
            ).data
        async with app.run_test(size=(85, 22)) as pilot:
            table = screen.query_one(DataTable)
            detail = screen.query_one("#history-details")
            assert [row.key.value for row in table.ordered_rows] == ["id-6", "id-5"]
            assert table.ordered_rows[0].height == 1
            assert not detail.display
            assert reads == []
            await pilot.press("m")
            assert [row.key.value for row in table.ordered_rows] == [
                "id-6",
                "id-5",
                "id-4",
                "id-3",
            ]

            await pilot.press("a", "a", "o")
            assert [row.key.value for row in table.ordered_rows] == ["id-2"]
            assert reads == []
            await pilot.press("space")
            assert detail.display
            assert reads == [artifact_id]
            assert "GDP [real]" in _widget_text(
                screen.query_one("#history-detail-text")
            )
            await pilot.press("escape")
            assert not detail.display

            await pilot.press("enter", "r", "u")
            assert app.requests == [("inspect", "id-2"), ("rerun", "id-2"), ("undo",)]
            await pilot.click("#history-object")
            assert [row.key.value for row in table.ordered_rows] == ["id-3"]
            await pilot.click("#history-actor")
            assert [row.key.value for row in table.ordered_rows] == ["id-1"]

    asyncio.run(drive())


def test_history_object_lineage_understands_legacy_and_saved_views():
    assert event_objects({"operation": "remark.add"}) == {"query", "note"}
    assert event_objects(
        {"operation": "note.add", "inputs": {"view": {"query_id": 1}}}
    ) == {"query", "note"}
    assert event_objects(
        {"operation": "investigation.add", "inputs": {"type": "note", "ref": "n-1"}}
    ) == {"note"}


def test_catalog_scopes_share_read_only_search(tmp_path):
    from jstdata.models import Entity

    class CatalogClient:
        def search_entities(self, limit, sort_by, offset=0):
            return [Entity("united-states", "United States")]

        def query(self, **kwargs):
            return []

    class CatalogApp(_ShellApp):
        def __init__(self, screen):
            super().__init__(screen)
            self.client = CatalogClient()

        def open_catalog_tile(self, **kwargs):
            self.requests.append(kwargs)

    async def drive():
        app = CatalogApp(DataHubScreen())
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            screen = app.screen
            assert screen.query_one("#data-hub-entity")
            assert screen.query_one("#data-hub-metric")
            assert screen.query_one("#data-hub-release")
            await pilot.pause()
            listing = screen.query_one("#data-hub-list", ListView)
            assert listing.children
            listing.index = 0
            listing.focus()
            await pilot.press("enter")
            await pilot.pause()
            assert app.requests
            opened = app.requests[-1]
            assert opened["kind"] == "entity"
            assert opened["resource_id"] == "united-states"

    asyncio.run(drive())


def test_major_tabs_use_digits_not_shift_letters(tmp_path):
    from jstdata.investigation.active import ActiveContext, save_active
    from jstdata.investigation.host import InvestigationHost
    from jstdata.onboarding import mark_prompted

    class Client:
        def __getattr__(self, name):
            return lambda *args, **kwargs: []

    create_session("demo", app_dir=tmp_path)
    save_active(ActiveContext(investigation="demo", session="demo"), app_dir=tmp_path)
    mark_prompted(tmp_path)

    async def drive():
        app = InvestigationHost(Client(), app_dir=tmp_path)
        async with app.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            assert app.shell_tabs.major == "data"
            await pilot.press("D")
            await pilot.press("R")
            await pilot.press("H")
            await pilot.pause()
            assert app.shell_tabs.major == "data"
            await pilot.press("2")
            await pilot.pause()
            assert app.shell_tabs.major == "research"
            await pilot.press("3")
            await pilot.pause()
            assert app.shell_tabs.major == "history"
            await pilot.press("1")
            await pilot.pause()
            assert app.shell_tabs.major == "data"

    asyncio.run(drive())
