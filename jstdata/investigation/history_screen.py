"""History major tab — a compact, filterable activity feed."""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Static

from ..actions.screen import BaseScreen
from ..ops.event_present import (
    HistoryObject,
    PresentedEvent,
    actor_filter_label,
    event_objects,
    format_event,
)
from ..ops.runner import get_store
from .ui_primitives import ActionButton

_ACTORS = (None, "tui", "assistant", "cli", "agent")
_OBJECTS: tuple[HistoryObject | None, ...] = (None, "query", "note")


class HistoryScreen(BaseScreen):
    """Scan newest-first activity, then inspect the selected event on demand."""

    BINDINGS = [
        Binding("enter", "open_event", "Inspect request", show=False),
        Binding("space", "toggle_expand", "Preview details", show=False),
        Binding("r", "rerun_event", "Rerun request", show=False),
        Binding("u", "undo_session", "Undo last Session change", show=False),
        Binding("a", "cycle_actor", "Filter actor", show=False),
        Binding("o", "cycle_object", "Filter object", show=False),
        Binding("m", "load_more", "Load older activity", show=False),
        Binding("j", "cursor_down", "Next event", show=False),
        Binding("k", "cursor_up", "Previous event", show=False),
    ]

    FOOTER_CHROME = (
        "[bold]↑↓/j/k[/bold] Move · [bold]PgUp/PgDn[/bold] Page",
        "[bold]a[/bold] Actor · [bold]o[/bold] Object · [bold]m[/bold] Older",
        "[bold]Space[/bold] Details · [bold]Enter[/bold] Inspect request",
        "[bold]r[/bold] Rerun request · [bold]u[/bold] Undo last Session change",
    )

    DEFAULT_CSS = """
    #history-body {
        height: 1fr;
        padding: 0 1;
    }
    #history-filter {
        height: 1;
        margin: 0 0 1 0;
    }
    #history-filter ActionButton {
        color: $primary;
        background: $surface;
        margin-right: 1;
    }
    #history-filter ActionButton:hover, #history-filter ActionButton:focus {
        background: $surface-active;
    }
    #history-subtitle {
        height: 1;
        color: $secondary;
    }
    #history-list {
        height: 1fr;
        background: $background;
        color: $foreground;
    }
    #history-list > .datatable--header {
        background: $surface;
        color: $secondary;
    }
    #history-list > .datatable--cursor {
        background: $block-cursor-background;
        color: $block-cursor-foreground;
    }
    #history-list > .datatable--odd-row {
        background: $boost 19%;
    }
    #history-empty {
        display: none;
        height: 1fr;
        color: $secondary;
        padding: 1 1;
    }
    #history-details {
        display: none;
        height: auto;
        max-height: 7;
        border-top: solid $border-blurred;
        background: $panel;
        padding: 0 1;
    }
    #history-detail-text {
        width: 1fr;
        height: auto;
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
        self.limit = max(1, limit)
        self._actor_filter: str | None = None
        self._object_filter: HistoryObject | None = None
        self._events: list[dict[str, Any]] = []
        self._expanded_id: str | None = None
        self._artifact_cache: dict[str, Any] = {}
        self._offset = 0
        self._older = False

    def compose_body(self) -> ComposeResult:
        with Vertical(id="history-body"):
            with Horizontal(id="history-filter"):
                yield ActionButton(
                    "Actor: All",
                    action_id="history-actor",
                    id="history-actor",
                    shortcut="a",
                )
                yield ActionButton(
                    "Object: All",
                    action_id="history-object",
                    id="history-object",
                    shortcut="o",
                )
                yield ActionButton(
                    "Older", action_id="history-older", id="history-older", shortcut="m"
                )
            yield Static("", id="history-subtitle", markup=False)
            yield DataTable(id="history-list", cursor_type="row", zebra_stripes=True)
            yield Static("", id="history-empty", markup=False)
            with VerticalScroll(id="history-details", can_focus=False):
                yield Static("", id="history-detail-text", markup=False)

    def on_mount(self) -> None:
        super().on_mount()
        table = self.query_one("#history-list", DataTable)
        table.add_column("Time", width=11)
        table.add_column("Actor", width=13)
        table.add_column("Status", width=6)
        table.add_column("Activity")
        self._reload()
        if self._events:
            table.focus()

    def shell_breadcrumb(self) -> str:
        return "History"

    def _read_events(self) -> list[dict[str, Any]]:
        """Page through matching rows, including sparse object matches."""
        read = getattr(self.app, "list_history_events", None)
        if callable(read):
            batch = read(
                actor=self._actor_filter,
                object_kind=self._object_filter,
                limit=self.limit + 1,
                offset=self._offset,
            )
            matches = batch[: self.limit]
            self._older = len(batch) > self.limit
            self._offset += len(matches)
            return matches

        # Compatibility for hosts without the Session-lineage operation.
        store = get_store(app_dir=self.app_dir)
        matches = []
        self._older = False
        while len(matches) <= self.limit:
            batch = store.list_events(
                project_id=self.project_id,
                investigation_id=self.investigation_id,
                actor=self._actor_filter,
                limit=self.limit + 1,
                offset=self._offset,
            )
            for event in batch:
                if self._object_filter is None or self._object_filter in event_objects(
                    event
                ):
                    if len(matches) == self.limit:
                        # Leave the first unconsumed match for the next page.
                        self._older = True
                        return matches
                    matches.append(event)
                self._offset += 1
            if len(batch) < self.limit + 1:
                break
        return matches

    def _reload(self) -> None:
        selected = self._selected_event()
        self._offset = 0
        self._events = self._read_events()
        self._artifact_cache.clear()
        self._close_details()
        table = self.query_one("#history-list", DataTable)
        table.clear()
        self._append_rows(self._events)
        if selected:
            self._restore_selection(str(selected["event_id"]))
        self._sync_filters()

    @staticmethod
    def _summary(presented: PresentedEvent) -> Text:
        body = Text(presented.title, style="bold")
        if presented.secondary_lines:
            subject = " ".join(presented.secondary_lines[0].split())
            if subject:
                body.append(f" · {subject}")
        return body

    def _append_rows(self, events: list[dict[str, Any]]) -> None:
        table = self.query_one("#history-list", DataTable)
        today = date.today().isoformat()
        for event in events:
            presented = format_event(event)
            day = presented.day_key
            when = (
                f"{day[5:]} {presented.when}"
                if day and day != today
                else presented.when
            )
            actor = Text(presented.actor_label)
            actor.truncate(13, overflow="ellipsis")
            status = {"success": "OK", "cache_hit": "Cached", "error": "Failed"}.get(
                presented.status, presented.status
            )
            if status == "OK" and event.get("cache_hit"):
                status = "Cached"
            summary = self._summary(presented)
            summary.truncate(100, overflow="ellipsis")
            table.add_row(when, actor, status, summary, key=presented.event_id)

    def _sync_filters(self) -> None:
        self.query_one("#history-actor", ActionButton).set_label(
            f"Actor: {actor_filter_label(self._actor_filter)}"
        )
        kind = self._object_filter.title() if self._object_filter else "All"
        self.query_one("#history-object", ActionButton).set_label(f"Object: {kind}")
        self.query_one("#history-older").display = self._older
        self.query_one("#history-subtitle", Static).update(
            f"Newest first · {len(self._events)} shown"
            + (" · more available" if self._older else "")
        )
        empty = self.query_one("#history-empty", Static)
        empty.update(
            "No activity matches those filters."
            if self._actor_filter or self._object_filter
            else "No Session activity yet. Research actions will appear here."
        )
        empty.display = not self._events
        self.query_one("#history-list").display = bool(self._events)

    def _selected_event(self) -> dict[str, Any] | None:
        row = self.query_one("#history-list", DataTable).cursor_row
        return self._events[row] if 0 <= row < len(self._events) else None

    def _restore_selection(self, event_id: str) -> None:
        table = self.query_one("#history-list", DataTable)
        for i, event in enumerate(self._events):
            if event["event_id"] == event_id:
                table.move_cursor(row=i, animate=False)
                break

    def action_cycle_actor(self) -> None:
        self._actor_filter = _ACTORS[
            (_ACTORS.index(self._actor_filter) + 1) % len(_ACTORS)
        ]
        self._reload()

    def action_cycle_object(self) -> None:
        self._object_filter = _OBJECTS[
            (_OBJECTS.index(self._object_filter) + 1) % len(_OBJECTS)
        ]
        self._reload()

    def action_load_more(self) -> None:
        if not self._older:
            return
        events = self._read_events()
        seen = {event["event_id"] for event in self._events}
        # An external writer can shift the offset before we load the next page.
        events = [event for event in events if event["event_id"] not in seen]
        self._events.extend(events)
        self._append_rows(events)
        self._sync_filters()

    def on_action_button_pressed(self, event: ActionButton.Pressed) -> None:
        actions = {
            "history-actor": self.action_cycle_actor,
            "history-object": self.action_cycle_object,
            "history-older": self.action_load_more,
        }
        if event.button_id in actions:
            event.stop()
            actions[event.button_id]()

    def action_cursor_down(self) -> None:
        self.query_one("#history-list", DataTable).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one("#history-list", DataTable).action_cursor_up()

    def _close_details(self) -> None:
        self._expanded_id = None
        self.query_one("#history-details").display = False

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self._expanded_id is not None and event.row_key.value != self._expanded_id:
            self._close_details()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key.value is not None:
            self._open_event(event.row_key.value)

    def _load_artifact(self, artifact_id: str) -> Any:
        if artifact_id not in self._artifact_cache:
            try:
                data = get_store(app_dir=self.app_dir).load_artifact_data(artifact_id)
            except (KeyError, OSError, ValueError):
                # Old History rows can outlive a removed or unreadable artifact.
                data = None
            self._artifact_cache[artifact_id] = data
        return self._artifact_cache[artifact_id]

    def action_toggle_expand(self) -> None:
        event = self._selected_event()
        if not event:
            return
        event_id = str(event["event_id"])
        if self._expanded_id == event_id:
            self._close_details()
            return
        artifact_id = event.get("artifact_id")
        artifact = self._load_artifact(str(artifact_id)) if artifact_id else None
        presented = format_event(event, artifact_data=artifact)
        details = self._summary(presented)
        details.append(
            f"\n{presented.operation} · {presented.actor_label} · {presented.status}"
        )
        lines = list(presented.secondary_lines[1:])
        if presented.stats_line:
            lines.append(presented.stats_line)
        lines.extend(
            f"{row.label} · {row.period} · {row.value}"
            for row in presented.preview_rows
        )
        if lines:
            details.append("\n" + "\n".join(lines))
        self.query_one("#history-detail-text", Static).update(details)
        drawer = self.query_one("#history-details", VerticalScroll)
        drawer.display = True
        drawer.scroll_home(animate=False)
        self._expanded_id = event_id

    def cancel_body_overlay(self) -> bool:
        if self._expanded_id is None:
            return False
        self._close_details()
        return True

    def action_open_event(self) -> None:
        event = self._selected_event()
        if event:
            self._open_event(str(event["event_id"]))

    def _open_event(self, event_id: str) -> None:
        open_fn = getattr(self.app, "open_history_event", None)
        if callable(open_fn):
            open_fn(event_id)

    def action_rerun_event(self) -> None:
        event = self._selected_event()
        rerun = getattr(self.app, "rerun_history_event", None)
        if event and callable(rerun):
            rerun(str(event["event_id"]))

    def action_undo_session(self) -> None:
        undo = getattr(self.app, "undo_last_session_change", None)
        if callable(undo):
            undo()
            if self.is_attached:
                self._reload()
            return
        self.notify("Host cannot undo Session changes", severity="warning")
