"""Esc leaves an in-screen filter, then moves back one navigation level."""

import asyncio

from textual.app import App
from textual.widgets import Input

from jstdata.actions.entity_view import EntityScreen
from jstdata.actions.metric_view import MetricScreen
from jstdata.investigation.model import ResearchContext, Workspace


class _BackApp(App):
    def __init__(self, screen):
        super().__init__()
        self.front = screen
        self.backs = 0

    def on_mount(self) -> None:
        self.push_screen(self.front)

    def action_back(self) -> None:
        self.backs += 1


def _drive(screen, filter_id: str) -> None:
    async def run() -> None:
        app = _BackApp(screen)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            field = screen.query_one(filter_id, Input)
            field.focus()
            await pilot.press("escape")
            assert app.backs == 0
            assert screen.focused is not field
            await pilot.press("escape")
            assert app.backs == 1

    asyncio.run(run())


def test_escape_on_entity_leaves_filter_then_goes_back():
    screen = EntityScreen(
        object(), Workspace(), input_context=ResearchContext(entity=["us"])
    )
    screen.load_entity = lambda *args, **kwargs: None  # type: ignore[method-assign]
    _drive(screen, "#assoc-filter")


def test_escape_on_metric_leaves_filter_then_goes_back():
    screen = MetricScreen(
        object(), Workspace(), input_context=ResearchContext(metric=["gdp"])
    )
    screen.load_metric = lambda *args, **kwargs: None  # type: ignore[method-assign]
    _drive(screen, "#assoc-filter")
