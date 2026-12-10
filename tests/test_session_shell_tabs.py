"""Session shell major/minor tab model (Milestone 2–3)."""

from __future__ import annotations

import pytest

from jstdata.investigation.shell.tabs import (
    MAX_MINOR_TABS,
    MinorTab,
    ShellTabState,
)


def test_shell_tab_state_defaults():
    state = ShellTabState()
    state.ensure_data_hub()
    state.ensure_research_overview()
    assert state.major == "research"
    assert state.list_minors("data")[0].kind == "hub"
    assert state.list_minors("research")[0].kind == "overview"
    assert state.list_minors("history") == []


def test_minor_digits_and_cap():
    state = ShellTabState()
    state.major = "data"
    state.ensure_data_hub()
    for i in range(1, MAX_MINOR_TABS):
        state.add_minor(
            MinorTab(id=f"entity:e{i}", label=f"E{i}", kind="entity", payload={"id": f"e{i}"}),
            major="data",
        )
    assert len(state.list_minors("data")) == MAX_MINOR_TABS
    # Adding one more drops an older non-hub tab.
    state.add_minor(
        MinorTab(id="entity:new", label="New", kind="entity", payload={"id": "new"}),
        major="data",
    )
    assert len(state.list_minors("data")) == MAX_MINOR_TABS
    assert state.get("data-hub", major="data") is not None

    picked = state.select_minor_index(1, major="data")
    assert picked is not None
    assert picked.id == state.active_id("data")


def test_pane_order_hides_history_minors():
    state = ShellTabState()
    state.ensure_research_overview()
    state.major = "history"
    order, labels, active = state.pane_order_labels()
    assert order == []
    assert active is None


def test_close_minor_keeps_landing_tab():
    state = ShellTabState()
    state.major = "data"
    state.ensure_data_hub()
    state.add_minor(
        MinorTab(id="metric:m1", label="M1", kind="metric", payload={"id": "m1"}),
        major="data",
    )
    state.close_minor("data-hub", major="data")
    assert state.get("data-hub", major="data") is not None or any(
        t.kind == "hub" for t in state.list_minors("data")
    )


def test_major_tab_bar_paints():
    from jstdata.investigation.shell import MajorTabBar

    bar = MajorTabBar()
    bar.set_active("data")
    assert bar._active == "data"
    bar._paint()
    # Unmounted Static still accepts update via _paint internals.
    assert bar._hits
    assert [h[2] for h in bar._hits] == ["data", "research", "history"]
