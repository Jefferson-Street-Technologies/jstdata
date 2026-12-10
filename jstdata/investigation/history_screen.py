"""History major tab — activity trail promoted from the activity drawer."""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Label, ListItem, ListView, Static

from ..actions.screen import BaseScreen
from ..ops.event_present import (
    PresentedEvent,
    actor_filter_label,
    count_trail_stats,
    format_event,
)
from ..ops.runner import get_store
from .activity_drawer import _ACTOR_FILTERS, _DayHeader, _EventCard


class HistoryScreen(BaseScreen):
    """Full-pane History tab (no minor tabs)."""

    BINDINGS = [
        Binding("enter", "open_event", "Inspect", show=False),
        Binding("space", "toggle_expand", "Expand", show=False),
        Binding("r", "rerun_event", "Rerun", show=False),
        Binding("u", "undo_session", "Undo", show=False),
        Binding("a", "cycle_actor", "Filter actor", show=False),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
        Binding("up", "cursor_up", "Up", show=False),
    ]

    FOOTER_CHROME: tuple[str, ...] = (
        "[bold]a[/bold] filter",
        "[bold]Space[/bold] expand",
        "[bold]Enter[/bold] details",
        "[bold]r[/bold] rerun",
        "[bold]u[/bold] undo",
        "[bold]Esc[/bold] Back",
    )

    DEFAULT_CSS = """
    #history-body {
        height: 1fr;
        padding: 1 2;
    }
    #history-title {
        text-style: bold;
        color: #f5f5f5;
        height: 1;
    }
    #history-subtitle {
        color: #737373;
        height: 1;
        margin-bottom: 0;
    }
    #history-filter {
        color: #6a6a6a;
        height: 1;
        margin-bottom: 1;
    }
    #history-list {
        height: 1fr;
        background: transparent;
        border: none;
    }
    #history-list > ListItem {
        background: transparent;
        padding: 0 0 1 0;
        height: auto;
        min-height: 3;
    }
    #history-list > ListItem.--highlight {
        background: #122016;
    }
    #history-list > ListItem.-expanded {
        background: #101a14;
    }
    """

    def __init__(
        self,
        *,
        project_id: Optional[str] = None,
        investigation_id: Optional[str] = None,
        app_dir=None,
        limit: int = 60,
    ) -> None:
        super().__init__()
        self.project_id = project_id
        self.investigation_id = investigation_id
        self.app_dir = app_dir
        self.limit = limit
        self._actor_filter: Optional[str] = None
        self._events: list[dict[str, Any]] = []
        self._presented: dict[str, PresentedEvent] = {}
        self._expanded_id: Optional[str] = None
        self._artifact_cache: dict[str, Any] = {}

    def compose_body(self) -> ComposeResult:
        with Vertical(id="history-body"):
            yield Static("History", id="history-title")
            yield Static("", id="history-subtitle")
            yield Static(self._filter_label(), id="history-filter")
            yield ListView(id="history-list")

    def on_mount(self) -> None:
        super().on_mount()
        self._reload()

    def _filter_label(self) -> str:
        label = actor_filter_label(self._actor_filter)
        return f"Filter: {label}  (a cycles All · You · CLI · Agent)"

    def _subtitle(self) -> str:
        n, m = count_trail_stats(self._events)
        if n == 0:
            return "No actions yet — research ops from you, CLI, and agents appear here"
        return f"{n} action{'s' if n != 1 else ''} · {m} data request{'s' if m != 1 else ''}"

    def _reload(self) -> None:
        store = get_store(app_dir=self.app_dir)
        self._events = store.list_events(
            project_id=self.project_id,
            investigation_id=self.investigation_id,
            actor=self._actor_filter,
            limit=self.limit,
        )
        self._presented.clear()
        self._expanded_id = None
        self._artifact_cache.clear()
        try:
            self.query_one("#history-filter", Static).update(self._filter_label())
            self.query_one("#history-subtitle", Static).update(self._subtitle())
        except Exception:  # noqa: BLE001
            pass
        self._rebuild_list()

    def _present(self, event: dict[str, Any]) -> PresentedEvent:
        eid = str(event.get("event_id") or "")
        if eid in self._presented:
            return self._presented[eid]
        artifact_data = None
        art_id = event.get("artifact_id")
        if eid == self._expanded_id and art_id:
            artifact_data = self._load_artifact(str(art_id))
        presented = format_event(event, artifact_data=artifact_data)
        self._presented[eid] = presented
        return presented

    def _load_artifact(self, artifact_id: str) -> Any:
        if artifact_id in self._artifact_cache:
            return self._artifact_cache[artifact_id]
        store = get_store(app_dir=self.app_dir)
        try:
            data = store.load_artifact_data(artifact_id)
        except Exception:  # noqa: BLE001
            data = None
        self._artifact_cache[artifact_id] = data
        return data

    def _rebuild_list(self) -> None:
        listing = self.query_one("#history-list", ListView)
        listing.clear()
        if not self._events:
            listing.append(ListItem(Label("(no events yet)")))
            return
        today = date.today().isoformat()
        last_day: Optional[str] = None
        focus_index = 0
        idx = 0
        for event in self._events:
            presented = self._present(event)
            day = presented.day_key
            if day and day != last_day:
                header = "TODAY" if day == today else day
                listing.append(_DayHeader(header))
                idx += 1
                last_day = day
            expanded = presented.event_id == self._expanded_id
            card = _EventCard(presented, expanded=expanded)
            if expanded:
                card.add_class("-expanded")
            listing.append(card)
            if expanded:
                focus_index = idx
            idx += 1
        listing.index = min(focus_index, max(0, len(listing.children) - 1))

    def _selected_card(self) -> Optional[_EventCard]:
        listing = self.query_one("#history-list", ListView)
        item = listing.highlighted_child
        return item if isinstance(item, _EventCard) else None

    def action_cycle_actor(self) -> None:
        try:
            idx = _ACTOR_FILTERS.index(self._actor_filter)
        except ValueError:
            idx = 0
        self._actor_filter = _ACTOR_FILTERS[(idx + 1) % len(_ACTOR_FILTERS)]
        self._reload()

    def action_cursor_down(self) -> None:
        self.query_one("#history-list", ListView).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one("#history-list", ListView).action_cursor_up()

    def action_toggle_expand(self) -> None:
        card = self._selected_card()
        if card is None:
            return
        eid = card.event_id
        self._expanded_id = None if self._expanded_id == eid else eid
        self._presented.pop(eid, None)
        self._rebuild_list()

    def action_open_event(self) -> None:
        card = self._selected_card()
        if card is None:
            return
        open_fn = getattr(self.app, "open_history_event", None)
        if callable(open_fn):
            open_fn(card.event_id)
            return
        # Fallback: reuse activity-drawer dismiss contract via host helper.
        show = getattr(self.app, "action_show_activity", None)
        if callable(show):
            self.notify("Open History details from the activity trail (Shift+L)")

    def action_rerun_event(self) -> None:
        card = self._selected_card()
        if card is None:
            return
        rerun = getattr(self.app, "rerun_history_event", None)
        if callable(rerun):
            rerun(card.event_id)

    def action_undo_session(self) -> None:
        undo = getattr(self.app, "undo_last_session_change", None)
        if callable(undo):
            undo()
            self._reload()
            return
        self.notify("Host cannot undo Session changes", severity="warning")
