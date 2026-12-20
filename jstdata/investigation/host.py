"""Investigation host: tree navigation, command mode, drawers, hot reload."""

from __future__ import annotations

from rich.markup import escape

import asyncio
import contextvars
import copy
import threading
import time
from pathlib import Path
from typing import NamedTuple, Optional, Sequence

from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen, Screen
from textual.timer import Timer
from textual.widgets import Input, Label, Static, TextArea

from ..client import APP_DIR, ApiKeyNotSetError, JSTDataClient
from ..actions.base import ActionBinding, get_action, hydrate_labels
from ..actions.help import HelpScreen
from .active import ActiveContext, active_path, load_active, save_active
from .api import (
    add_action,
    add_query,
    create_investigation,
    remove_action,
    remove_query,
    persist_investigation,
    set_active,
    update_investigation,
    update_query,
)
from .bootstrap import ensure_bootstrap
from .command_palette import CommandPalette
from .commands import CommandError, ParsedCommand, parse_command_line
from .model import (
    DEFAULT_WORKSPACE_ID,
    Action,
    Investigation,
    InvestigationError,
    ResearchContext,
    ROOT_ACTION_ID,
    Workspace,
    resolve_input_context,
)
from .ui_primitives import ActionButton
from .browsers import DestinationScreen, WorkspaceBrowser
from .home import HomeScreen
from .nav import DEST_IDS, parse_goto
from .publish_screens import (
    PublishConfirmModal,
    PublishDraftScreen,
    PublishedModal,
)
from .activity_drawer import ActivityDrawer
from .search_drawer import SearchDrawer
from .project_store import (
    duplicate_investigation,
    find_investigation_project,
    load_project,
    load_project_investigation,
    move_investigation,
    project_investigations_dir,
    remove_investigation_from_project,
    save_project_investigation,
)
from .project import Project
from .store import investigation_path, load_investigation
from .workspace_drawer import WorkspaceDrawer
from ..actions.drill import DrillDownModal
from ..actions.query_view import ObservationDetail
from ..onboarding import (
    CoachSnapshot,
    Tutorial,
    TutorialCoach,
    completed_tutorials,
    list_tutorials,
    load_tutorial,
    mark_completed,
    mark_prompted,
    set_tips_enabled,
    should_prompt,
    tip_for,
    tips_enabled,
)
from ..onboarding.tutorials import TUTORIAL_PREFIX
from ..onboarding.ui import (
    COMPLETE_BACK,
    COMPLETE_MENU,
    COMPLETE_STAY,
    LEAVE_TUTORIAL,
    CoachBar,
    TipBox,
    TutorialComplete,
    TutorialMenu,
)

from . import home as _home  # noqa: F401
import jstdata.actions  # noqa: F401

POLL_INTERVAL = 0.4
COACH_INTERVAL = 0.25


class InvalidStateScreen(Screen):
    """Shown when ``.active.yaml`` or the investigation cannot be resolved."""

    DEFAULT_CSS = """
    InvalidStateScreen {
        align: center middle;
        background: #0a0a0a;
    }
    #invalid-box {
        width: 72;
        height: auto;
        border: thick #f87171;
        background: #111111;
        padding: 1 2;
    }
    #invalid-title {
        color: #f87171;
        text-style: bold;
        margin-bottom: 1;
    }
    #invalid-body {
        color: #e0e0e0;
        height: auto;
    }
    #invalid-hint {
        color: #888;
        margin-top: 1;
    }
    """

    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="invalid-box"):
            yield Label("INVALID INVESTIGATION STATE", id="invalid-title")
            yield Static(self.message, id="invalid-body")
            yield Label(
                "Fix ~/.jstdata/.active.yaml or the investigation YAML, "
                "or press q to quit.",
                id="invalid-hint",
            )


class SessionResultScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape", "dismiss", "Close", show=False)]
    DEFAULT_CSS = """
    SessionResultScreen { align: center middle; background: $background 65%; }
    SessionResultScreen > Vertical { width: 85%; height: 75%; background: $surface; padding: 1 2; }
    SessionResultScreen TextArea { height: 1fr; border: none; }
    """

    def __init__(self, title, data):
        super().__init__()
        self.heading = title
        self.data = data

    def compose(self) -> ComposeResult:
        import json

        with Vertical():
            yield Label(f"{self.heading} · Esc close", markup=False)
            yield TextArea(json.dumps(self.data, indent=2, default=str), read_only=True)


class ConfirmForceModal(ModalScreen[bool]):
    """Ask whether to re-run a destructive command with --force."""

    DEFAULT_CSS = """
    ConfirmForceModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.35);
    }
    #confirm-box {
        width: 64;
        height: auto;
        border: thick #fbbf24;
        background: #111111;
        padding: 1 2;
    }
    #confirm-title { color: #fbbf24; text-style: bold; margin-bottom: 1; }
    #confirm-body { color: #e0e0e0; height: auto; margin-bottom: 1; }
    #confirm-hint { color: #888; }
    """

    BINDINGS = [
        Binding("y", "yes", "Yes", show=False),
        Binding("n", "no", "No", show=False),
        Binding("escape", "no", "No", show=False),
    ]

    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Label("CONFIRM", id="confirm-title")
            yield Static(self.message, id="confirm-body")
            yield Label("[bold]y[/bold] yes  ·  [bold]n[/bold]/[bold]esc[/bold] cancel", id="confirm-hint", markup=True)

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)


class QueryRenameModal(ModalScreen[str | None]):
    """Rename a saved query (display name only)."""

    DEFAULT_CSS = """
    QueryRenameModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.35);
    }
    #qrename-box {
        width: 64;
        height: auto;
        border: tall #4ade80;
        background: #111111;
        padding: 1 2;
    }
    #qrename-kicker { color: #4ade80; text-style: bold; margin-bottom: 1; }
    #qrename-name {
        width: 100%;
        background: #0a0a0a;
        border: solid #333;
        margin-bottom: 1;
    }
    #qrename-hint { color: #888; }
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("enter", "save", "Save", show=False, priority=True),
    ]

    def __init__(self, *, title: str, name: str = "") -> None:
        super().__init__()
        self._title = title
        self._name = name

    def compose(self) -> ComposeResult:
        with Vertical(id="qrename-box"):
            yield Label(self._title, id="qrename-kicker")
            yield Input(
                self._name,
                placeholder="Query name (defaults to metric · entity)…",
                id="qrename-name",
            )
            yield Label(
                "[bold]enter[/bold] save  ·  [bold]esc[/bold] cancel",
                id="qrename-hint",
                markup=True,
            )

    def on_mount(self) -> None:
        self.query_one("#qrename-name", Input).focus()

    @on(Input.Submitted, "#qrename-name")
    def on_submitted(self) -> None:
        self.action_save()

    def action_save(self) -> None:
        name = self.query_one("#qrename-name", Input).value.strip()
        self.dismiss(name)

    def action_cancel(self) -> None:
        self.dismiss(None)


class QueryContextMenu(ModalScreen[str | None]):
    """Contextual actions for a sidebar query: rename or delete."""

    DEFAULT_CSS = """
    QueryContextMenu {
        align: center middle;
        background: rgba(0, 0, 0, 0.35);
    }
    #qctx-box {
        width: 42;
        height: auto;
        border: tall #525252;
        background: #111111;
        padding: 1 2;
    }
    #qctx-kicker { color: #a3a3a3; height: 1; margin-bottom: 1; }
    #qctx-title {
        color: #fafafa;
        text-style: bold;
        height: auto;
        max-height: 2;
        margin-bottom: 1;
    }
    #qctx-actions { height: 1; }
    #qctx-hint { color: #666; margin-top: 1; }
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("r", "rename", "Rename", show=False),
        Binding("d", "delete", "Delete", show=False),
        Binding("x", "delete", "Delete", show=False),
    ]

    def __init__(self, *, query_id: int, label: str) -> None:
        super().__init__()
        self.query_id = query_id
        self._label = label

    def compose(self) -> ComposeResult:
        from .ui_primitives import ActionButton

        with Vertical(id="qctx-box"):
            yield Label(f"Query {self.query_id}", id="qctx-kicker")
            yield Label(self._label or f"Query {self.query_id}", id="qctx-title")
            with Horizontal(id="qctx-actions"):
                yield ActionButton(
                    "Rename",
                    action_id="rename",
                    shortcut="r",
                    variant="secondary",
                    id="qctx-rename",
                )
                yield ActionButton(
                    "Delete",
                    action_id="delete",
                    shortcut="x",
                    variant="secondary",
                    id="qctx-delete",
                )
            yield Label(
                "[bold]esc[/bold] cancel",
                id="qctx-hint",
                markup=True,
            )

    def on_action_button_pressed(self, event) -> None:  # noqa: ANN001
        event.stop()
        if event.button_id == "rename":
            self.action_rename()
        elif event.button_id == "delete":
            self.action_delete()

    def action_rename(self) -> None:
        self.dismiss("rename")

    def action_delete(self) -> None:
        self.dismiss("delete")

    def action_cancel(self) -> None:
        self.dismiss(None)


class NoteContextMenu(ModalScreen[str | None]):
    """Contextual actions for a sidebar note: edit or delete."""

    DEFAULT_CSS = """
    NoteContextMenu {
        align: center middle;
        background: rgba(0, 0, 0, 0.35);
    }
    #nctx-box {
        width: 42;
        height: auto;
        border: tall #525252;
        background: #111111;
        padding: 1 2;
    }
    #nctx-kicker { color: #a3a3a3; height: 1; margin-bottom: 1; }
    #nctx-title {
        color: #fafafa;
        text-style: bold;
        height: auto;
        max-height: 2;
        margin-bottom: 1;
    }
    #nctx-actions { height: 1; }
    #nctx-hint { color: #666; margin-top: 1; }
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("e", "edit", "Edit", show=False),
        Binding("d", "delete", "Delete", show=False),
        Binding("x", "delete", "Delete", show=False),
    ]

    def __init__(self, *, note_id: str, label: str) -> None:
        super().__init__()
        self.note_id = note_id
        self._label = label

    def compose(self) -> ComposeResult:
        from .ui_primitives import ActionButton

        with Vertical(id="nctx-box"):
            yield Label(f"Note {self.note_id}", id="nctx-kicker")
            yield Label(self._label or self.note_id, id="nctx-title")
            with Horizontal(id="nctx-actions"):
                yield ActionButton(
                    "Edit",
                    action_id="edit",
                    shortcut="e",
                    variant="secondary",
                    id="nctx-edit",
                )
                yield ActionButton(
                    "Delete",
                    action_id="delete",
                    shortcut="x",
                    variant="secondary",
                    id="nctx-delete",
                )
            yield Label(
                "[bold]esc[/bold] cancel",
                id="nctx-hint",
                markup=True,
            )

    def on_action_button_pressed(self, event) -> None:  # noqa: ANN001
        event.stop()
        if event.button_id == "edit":
            self.action_edit()
        elif event.button_id == "delete":
            self.action_delete()

    def action_edit(self) -> None:
        self.dismiss("edit")

    def action_delete(self) -> None:
        self.dismiss("delete")

    def action_cancel(self) -> None:
        self.dismiss(None)


class AnnotationModal(ModalScreen[str | None]):
    """Edit freeform investigation-level annotations (name + body)."""

    DEFAULT_CSS = """
    AnnotationModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.35);
    }
    #anno-box {
        width: 72;
        height: 24;
        border: tall #4ade80;
        background: #111111;
        padding: 1 2;
    }
    #anno-kicker { color: #4ade80; text-style: bold; height: 1; margin-bottom: 0; }
    #anno-scope {
        color: #888;
        height: 1;
        margin-bottom: 1;
    }
    #anno-name-label { color: #888; height: 1; }
    #anno-name {
        width: 100%;
        height: 3;
        background: #0a0a0a;
        border: solid #333;
        margin-bottom: 1;
    }
    #anno-body-label { color: #888; height: 1; }
    #anno-body {
        width: 100%;
        height: 1fr;
        background: #0a0a0a;
        border: solid #333;
        margin-bottom: 1;
    }
    #anno-hint { color: #888; height: 1; }
    """

    BINDINGS = [
        Binding("enter", "save", "Save", show=False, priority=True),
        Binding("ctrl+s", "save", "Save", show=False),
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(self, *, title: str, text: str = "") -> None:
        from .nav import unpack_annotation

        super().__init__()
        self._title = title
        # Avoid Textual Widget._name — use dedicated annotation fields.
        self._anno_name, self._anno_body = unpack_annotation(text)

    def compose(self) -> ComposeResult:
        with Vertical(id="anno-box"):
            yield Label(self._title, id="anno-kicker")
            yield Label(
                "Investigation commentary (whole tab — not tied to a series)",
                id="anno-scope",
            )
            yield Label("Name (optional)", id="anno-name-label")
            yield Input(
                value=self._anno_name,
                placeholder="Shown as a heading when set…",
                id="anno-name",
            )
            yield Label("Notes", id="anno-body-label")
            yield TextArea(self._anno_body, id="anno-body")
            yield Label(
                "[bold]enter[/bold] save  ·  [bold]shift+enter[/bold] newline  ·  "
                "[bold]esc[/bold] cancel",
                id="anno-hint",
                markup=True,
            )

    def on_mount(self) -> None:
        if self._anno_name:
            self.query_one("#anno-body", TextArea).focus()
        else:
            self.query_one("#anno-name", Input).focus()

    def on_key(self, event) -> None:  # noqa: ANN001
        # Shift+Enter inserts a newline in the body; plain Enter always saves
        # (overrides TextArea's newline / Input submit).
        if event.key == "shift+enter":
            body = self.query_one("#anno-body", TextArea)
            body.insert("\n")
            event.stop()
            event.prevent_default()
            return
        if event.key == "enter":
            self.action_save()
            event.stop()
            event.prevent_default()

    def action_save(self) -> None:
        from .nav import pack_annotation

        name = self.query_one("#anno-name", Input).value
        body = self.query_one("#anno-body", TextArea).text
        self.dismiss(pack_annotation(name, body))

    def action_cancel(self) -> None:
        self.dismiss(None)


class PublishOutcome(NamedTuple):
    """How a TUI publish ended: a link, or an error to show."""

    url: Optional[str]
    error: Optional[str]
    updated: bool


class InvestigationHost(App):
    """TUI host bound to one investigation file + ``.active.yaml``."""

    CSS = """
    Screen {
        background: $background;
        color: $foreground;
        layers: assistant;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("ctrl+c", "quit", "Quit"),
        Binding("escape", "back", "Back"),
        Binding("question_mark", "show_shortcuts_hint", "Shortcuts", key_display="?"),
        # ``:`` cycles Assistant footer bar ↔ command palette.
        # priority=True so it wins over a focused assistant/cmd Input.
        Binding(
            "colon",
            "colon_cycle",
            "Assistant/Command",
            key_display=":",
            priority=True,
        ),
        # ``g`` opens investigation Home.
        Binding("g", "go_home", "Home", key_display="g"),
        # 1 Data, 2 Research, 3 History.
        Binding("1", "major_data", "Data", show=False),
        Binding("2", "major_research", "Research", show=False),
        Binding("3", "major_history", "History", show=False),
        # Tree depth via arrows. Sibling nav on Ctrl+n/p; ``N`` is new minor tab.
        Binding("ctrl+n", "next_sibling", "Next sibling", show=False),
        Binding("ctrl+p", "prev_sibling", "Prev sibling", show=False),
        Binding("down", "next_sibling", "Next sibling", show=False),
        Binding("up", "prev_sibling", "Prev sibling", show=False),
        Binding("N", "new_minor_tab", "New tab", key_display="N"),
        Binding("P", "parent_action", "To parent", key_display="P"),
        Binding("right", "child_action", "Into child", show=False),
        Binding("left", "parent_action", "To parent", show=False),
        Binding("t", "tutorials", "Tutorials", key_display="t"),
        Binding("T", "tab_jump", "Jump tabs", key_display="T"),
        # Legacy investigation-tab chords (no-op / minor-tab neighbors after M2).
        Binding("{", "prev_minor_tab", "Prev minor tab", show=False),
        Binding("}", "next_minor_tab", "Next minor tab", show=False),
        Binding("L", "major_history", "History", key_display="L"),
        Binding("slash", "universal_search", "Search", show=False),
        Binding("F", "feedback_prompt", "Feedback", key_display="F"),
        Binding("exclamation_mark", "bug_report", "Bug report", key_display="!"),
        Binding("A", "open_assistant", "Assistant", key_display="A"),
        Binding("s", "save_active_query", "Save view as Note", show=False),
        # Shift+X removes the open query/resource (lowercase x = chart toggle).
        Binding("X", "remove_active_sidebar_target", "Remove tile", show=False),
        # UI navigation history (distinct from action-log / H history).
        Binding("ctrl+o", "nav_back", "Back", show=False),
        Binding("ctrl+i", "nav_forward", "Forward", show=False),
        # ``dd`` is handled in on_key — Textual commas mean alternate keys, not chords.
    ]

    # Seconds to wait for the second ``d`` (vim-style).
    _DD_TIMEOUT = 0.45
    # Seconds a second ``q`` has to quit while publishing (JEF-170).
    _QUIT_AGAIN_TIMEOUT = 5.0

    def __init__(
        self,
        client: JSTDataClient,
        *,
        app_dir: Optional[Path] = None,
        start_tutorial: Optional[str] = None,
    ) -> None:
        super().__init__()
        # Ambient action-log actor for TUI mutations (CLI uses --actor / JST_ACTOR).
        try:
            from ..ops import set_default_actor

            set_default_actor("tui")
        except Exception:  # noqa: BLE001
            pass
        self.client = client
        self.app_dir = app_dir
        from .shell.themes import register_shell_themes

        register_shell_themes(self)
        self._session_snapshot = None
        self._session_revision = None
        self._route: Action | None = None
        self._route_back: list[Action | None] = []
        self.project_id: str | None = None
        self.project: Project | None = None
        self.investigation: Investigation | None = None
        self.active: ActiveContext | None = None
        self.workspace = Workspace()
        self.input_context = ResearchContext()
        self.labels: dict[str, str] = {}
        self._label_attempted: set[str] = set()
        from .shell import ShellTabState

        self.shell_tabs = ShellTabState()
        self.shell_tabs.ensure_data_hub()
        self.shell_tabs.ensure_research_overview()
        self._data_views_session: str | None = None
        self._data_views_ready = False
        # Analytical table tabs are created per named-query config (not sticky).
        self._order: list[int] = []
        self._ws_order: list[int] = []
        # investigation_id → display title for tab chrome
        self._inv_titles: dict[str, str] = {}
        # investigation_id → activity mark (●, !, …)
        self._tab_activity_marks: dict[str, str] = {}
        # Per-tab resume: investigation_id → (workspace_id, action_id)
        self._inv_resume: dict[str, tuple[int, int]] = {}
        self._inv_mtime: float | None = None
        self._active_mtime: float | None = None
        self._own_active_mtime: float | None = None
        self._ws_fingerprint: tuple | None = None
        self._invalid = False
        self._suppress_poll = False
        self._command_history: list[str] = []
        self._pending_d = False
        self._d_timer: Timer | None = None
        self._pending_command: ParsedCommand | None = None
        self._pending_goto: str | None = None
        self._pending_inline_edit: str | None = None
        self._publishing = False
        # The publish request runs on its own daemon thread, so quitting
        # mid-publish doesn't wait for it (JEF-170). If the TUI closes first,
        # run_investigation_host waits for the thread and prints the outcome.
        self.publish_thread: threading.Thread | None = None
        self.publish_outcome: PublishOutcome | None = None
        self._quitting = False
        self._quit_armed_at: float | None = None
        self._nav_dest: str | None = None
        self._nav_return: str | None = None
        self._dest_index: dict[str, int] = {}
        # Browser-style view history (action ids). Not the research action log.
        self._ui_nav_back: list[tuple[str, int]] = []
        self._ui_nav_fwd: list[tuple[str, int]] = []
        self._ui_nav_silent = False
        # Onboarding: running tutorial coach + where to return on leave.
        self._initial_tutorial = load_tutorial(start_tutorial) if start_tutorial else None
        self.coach: TutorialCoach | None = None
        self._pre_tutorial: tuple[str, int, str | None] | None = None
        self._coach_bar: CoachBar | None = None
        self._coach_screen: Screen | None = None
        self._coach_shown: tuple[str, str, str] | None = None
        # Pop-out tip box (outside tutorials); loaded from state on mount.
        self._tips_on = False
        self._tip_bar: TipBox | None = None
        self._tip_screen: Screen | None = None
        self._tip_shown: str | None = None

    def _active_file(self) -> Path:
        return active_path(app_dir=self.app_dir)

    def _inv_root(self) -> Path | None:
        """Investigations directory for the active project (if resolved)."""
        if self.project_id is None:
            return None
        return project_investigations_dir(self.project_id, app_dir=self.app_dir)

    def _inv_file(self) -> Path:
        """Watched SoT path: Session YAML when active, else project investigation."""
        assert self.active is not None
        sid = getattr(self.active, "session", None)
        if sid:
            from .session_store import session_exists, session_yaml_path

            if session_exists(sid, app_dir=self.app_dir):
                return session_yaml_path(sid, app_dir=self.app_dir)
        root = self._inv_root()
        if root is None:
            raise InvestigationError(
                "No active project to resolve investigation path."
            )
        return investigation_path(self.active.investigation, root=root)

    @property
    def onboarding_dir(self) -> Path:
        return self.app_dir or APP_DIR

    def on_mount(self) -> None:
        from ..debug_log import debug_log

        debug_log("InvestigationHost.on_mount", app_dir=self.app_dir)
        ensure_bootstrap(app_dir=self.app_dir)
        self._reload_everything(force_screen=True)
        self.set_interval(POLL_INTERVAL, self._poll_files)
        self._tips_on = tips_enabled(self.onboarding_dir)
        self.set_interval(COACH_INTERVAL, self._poll_coach)
        self.set_interval(5.0, self._poll_activity_marks)
        if self._invalid:
            return
        first_run = should_prompt(self.onboarding_dir)
        if self._initial_tutorial is not None:
            mark_prompted(self.onboarding_dir)
            self.start_tutorial(self._initial_tutorial)
        elif first_run:
            mark_prompted(self.onboarding_dir)
            self.call_after_refresh(self._open_tutorial_menu_screen, first_run)

    def remember_label(self, resource_id: str, label: str) -> None:
        self.labels[resource_id] = label or resource_id

    def persist_active_workspace(self) -> None:
        """Flush workspace mutations into the investigation YAML if dirty."""
        self._persist_workspace_if_dirty()

    def resync_from_disk(self) -> None:
        """Reload investigation after a logged op mutated YAML out-of-process.

        Keeps the current screen; refreshes the live workspace handle and
        fingerprint so subsequent TUI reads see the op's after-state.
        """
        if self.active is None:
            return
        try:
            inv = self._load_active_investigation()
            if inv is None:
                return
            self.investigation = inv
            self.investigation.validate()
            ws = Workspace() if self._session_runtime else inv.workspace
            self.workspace = ws
            self._ws_fingerprint = ws.resource_fingerprint()
            if not self._session_runtime:
                self._snapshot_mtimes()
        except (InvestigationError, OSError, KeyError):
            return
        if not self._session_runtime:
            self.refresh_workspace_drawer()
        if self._session_runtime:
            refresh_live = getattr(self.screen, "refresh_live", None)
            if callable(refresh_live):
                refresh_live()
            set_notes = getattr(self.screen, "set_notes", None)
            session = self._session_snapshot
            if callable(set_notes) and session:
                set_notes(list(session.notes.values()))
            if session:
                for tab in self.shell_tabs.list_minors("research"):
                    qid = tab.payload.get("query_id")
                    nid = tab.payload.get("note_id")
                    if qid is not None and (qid not in session.queries or (nid and nid not in session.notes)):
                        active = self.shell_tabs.active_id() == tab.id
                        self.shell_tabs.close_minor(tab.id, major="research")
                        if active:
                            self._activate_minor_tab(self.shell_tabs.active_id())
                    elif qid is not None and not nid:
                        tab.label = session.queries[qid].name or f"Query {qid}"
                for tab in self.shell_tabs.list_minors("data"):
                    if tab.kind != "table":
                        continue
                    active = self.shell_tabs.active_id() == tab.id
                    self.shell_tabs.close_minor(tab.id, major="data")
                    if active:
                        self._activate_minor_tab(self.shell_tabs.active_id())
            self.refresh_shell_chrome()

    def refresh_workspace_drawer(self) -> None:
        for screen in self.screen_stack:
            if isinstance(screen, WorkspaceDrawer):
                screen.workspace = self.workspace
                screen.labels = self.labels
                screen.rebuild()
            if isinstance(screen, WorkspaceBrowser):
                screen.workspace = self.workspace
                screen.labels = self.labels
                screen.rebuild()
            if isinstance(screen, HomeScreen):
                screen.refresh_live()

    @property
    def action_count(self) -> int:
        return max(len(self._order), 1)

    @property
    def action_index(self) -> int:
        if not self.active or not self._order:
            return 0
        try:
            return self._order.index(self.active.action)
        except ValueError:
            return 0

    @property
    def current_action_spec(self):
        if not self.investigation or not self.active:
            return get_action("home")
        try:
            action = self._route or self.investigation.get_action(self.active.action)
            return get_action(action.type)
        except (InvestigationError, KeyError):
            return get_action("home")

    def _snapshot_mtimes(self) -> None:
        try:
            self._active_mtime = self._active_file().stat().st_mtime
        except OSError:
            self._active_mtime = None
        if self.active is not None:
            try:
                stat = self._inv_file().stat()
                self._inv_mtime = stat.st_mtime
            except OSError:
                self._inv_mtime = None

    @property
    def _session_runtime(self) -> bool:
        return self._session_snapshot is not None and self.coach is None

    def _read_session_snapshot(self, sid):
        from .session_store import load_session_snapshot, session_yaml_path

        # A concurrent replacement after this stat is seen on the next poll,
        # even if it happens between reading the YAML and refreshing the UI.
        mtime = session_yaml_path(sid, app_dir=self.app_dir).stat().st_mtime_ns
        snapshot, revision = load_session_snapshot(sid, app_dir=self.app_dir)
        self._session_snapshot, self._session_revision, self._inv_mtime = snapshot, revision, mtime
        return snapshot

    def _load_active_investigation(self):
        """Refresh the pinned Session, or read an explicit legacy target."""
        from .session_store import session_exists

        assert self.active is not None
        sid = self.active.session or self.active.investigation
        if self.coach is None and session_exists(sid, app_dir=self.app_dir):
            return self._read_session_snapshot(sid).to_investigation()
        self._session_snapshot = None
        if self.project_id is None:
            return None
        return load_project_investigation(self.project_id, self.active.investigation, app_dir=self.app_dir)

    def _reload_everything(self, *, force_screen: bool = False) -> None:
        try:
            from .project import Project
            from .session_store import session_exists

            self.active = load_active(app_dir=self.app_dir)
            sid = getattr(self.active, "session", None)
            session_backed = bool(
                sid and session_exists(sid, app_dir=self.app_dir)
            ) or session_exists(self.active.investigation, app_dir=self.app_dir)

            self._route = None
            self._route_back.clear()
            self._session_snapshot = None
            if session_backed and self.coach is None:
                if not sid or not session_exists(sid, app_dir=self.app_dir):
                    sid = self.active.investigation
                session = self._read_session_snapshot(sid)
                self.investigation = session.to_investigation()
                self.project_id = sid
                self.project = Project(id=sid, title=session.title, investigations=[sid])
                self.active = ActiveContext(session=sid, investigation=sid, project=sid)
                self._inv_titles = {sid: session.title}
            else:
                project_id = self.active.project
                if project_id is None:
                    project_id = find_investigation_project(
                        self.active.investigation, app_dir=self.app_dir
                    )
                if project_id is None:
                    raise InvestigationError(
                        f"Investigation {self.active.investigation!r} "
                        "not found in any project."
                    )
                self.project_id = project_id
                self.project = load_project(project_id, app_dir=self.app_dir)
                self._refresh_inv_titles()
                if self.active.project != project_id:
                    self.active.project = project_id
                    save_active(self.active, app_dir=self.app_dir)
                self.investigation = load_project_investigation(
                    project_id,
                    self.active.investigation,
                    app_dir=self.app_dir,
                )

            self.investigation.validate()
            if self.active.action not in self.investigation.actions:
                self.active.action = ROOT_ACTION_ID
                save_active(self.active, app_dir=self.app_dir)
            ws = self.investigation.get_workspace(self.active.workspace)
            _ = self.investigation.get_action(self.active.action)
            self._apply_workspace(Workspace() if self._session_runtime else ws)
            self._order = self.investigation.bfs_order()
            self._ws_order = self.investigation.workspace_order()
            self._invalid = False
            if self._session_runtime:
                from .shell import ShellTabState

                self._persist_data_views()
                self._data_views_ready = False
                self.shell_tabs = ShellTabState()
                self._restore_data_views(sid)
                self.switch_major_tab("data")
            else:
                self._snapshot_mtimes()
                self._show_current_action(reset=force_screen)
        except (InvestigationError, OSError, KeyError) as exc:
            self._enter_invalid(str(exc))

    def _apply_workspace(self, ws: Workspace) -> None:
        # Hold the live investigation workspace object; screens mutate it in place.
        self.workspace = ws
        self._ws_fingerprint = ws.resource_fingerprint()
        self.labels = {}
        self._label_attempted.clear()
        if self._session_runtime:
            return  # The query rail will request missing labels once.
        # Hydrate off the UI thread — /resource can stall and freeze Textual.
        self.run_worker(
            self._hydrate_labels_worker,
            exclusive=True,
            group="hydrate-labels",
            thread=True,
        )
        self.refresh_workspace_drawer()

    def _query_resource_typed_ids(self) -> list[tuple[str, str]]:
        """``(type, id)`` for every query resource in the open investigation."""
        out: list[tuple[str, str]] = []
        if self.investigation is None:
            return out
        for query in self.investigation.queries.values():
            for rid in query.metric:
                out.append(("metric", rid))
            for rid in query.entity:
                out.append(("entity", rid))
            for rid in query.series:
                out.append(("series", rid))
        return out

    def _hydrate_labels_worker(self) -> None:
        labels: dict[str, str] = {}
        try:
            hydrate_labels(
                self.client,
                self.workspace,
                labels,
                extra_ids=self._query_resource_typed_ids(),
            )
        except OSError as exc:
            msg = f"Label cache unavailable: {exc}"
            self.call_from_thread(lambda: self.notify(msg, severity="warning"))
            return
        self.call_from_thread(self._apply_hydrated_labels, labels)

    def _apply_hydrated_labels(self, labels: dict[str, str]) -> None:
        self.labels.update(labels)
        # Compose may still be attaching Home chrome when /resource returns.
        self.call_later(self.refresh_workspace_drawer)
        self.call_later(self.refresh_shell_chrome)

    def _hydrate_missing_labels(self, typed: list[tuple[str, str]]) -> None:
        """Background-fetch labels for query resources not yet in ``self.labels``."""
        pending = list(dict.fromkeys((t, i) for t, i in typed
                                     if i and i not in self.labels and i not in self._label_attempted))
        if not pending:
            return
        self._label_attempted.update(i for _, i in pending)

        def _worker() -> None:
            from ..resource_cache import ResourceLabelCache, default_resource_cache

            labels: dict[str, str] = {}
            try:
                cache = (ResourceLabelCache(self.app_dir / "resource-cache.json")
                         if self.app_dir else default_resource_cache())
                cache.hydrate_ids(self.client, pending, labels)
            except (OSError, AttributeError):
                return
            if labels:
                self.call_from_thread(self._apply_hydrated_labels, labels)

        self.run_worker(
            _worker,
            exclusive=False,
            group="hydrate-query-labels",
            name="hydrate-query-labels",
            thread=True,
        )

    def _enter_invalid(self, message: str) -> None:
        self._invalid = True
        self.investigation = None
        self.project = None
        self._inv_titles = {}
        self._order = []
        self._ws_order = []
        while len(self.screen_stack) > 1:
            self.pop_screen()
        err = InvalidStateScreen(message)
        if isinstance(self.screen, InvalidStateScreen):
            self.switch_screen(err)
        else:
            self.push_screen(err)

    def _show_current_action(self, *, reset: bool = False) -> None:
        self._show_front(reset=reset)

    def _show_front(self, *, reset: bool = False) -> None:
        if self._invalid or not self.investigation or not self.active:
            return
        if isinstance(
            self.screen,
            (
                CommandPalette,
                ConfirmForceModal,
                DrillDownModal,
                ObservationDetail,
            ),
        ):
            # Command dispatch should already be deferred past dismiss; avoid
            # recursive call_after_refresh loops if a modal is still up.
            self.set_timer(0.05, self._show_front)
            return
        # Old chart-workbench resume points are mapped to the current table.
        try:
            action = self._route or self.investigation.get_action(self.active.action)
        except InvestigationError:
            action = None
        if action is not None and action.type == "query":
            qid = action.args.get("query_id")
            if qid is not None:
                self.open_query_view(int(qid))
                if self._session_runtime:
                    return
                try:
                    now = self.investigation.get_action(self.active.action)
                except InvestigationError:
                    now = None
                if now is not None and now.type == "table":
                    return
                # Analytical open failed — Overview, never Chart/Table/Remarks.
                self._write_active(self._make_active(action=ROOT_ACTION_ID))
        screen = self._make_action_screen()
        self._pop_transient_overlays()
        if len(self.screen_stack) <= 1:
            self.push_screen(screen)
        else:
            # Replace the action screen (index 1); keep drawers above if any.
            # Simpler V2: drop drawers on action switch.
            while len(self.screen_stack) > 2:
                self.pop_screen()
            self.switch_screen(screen)
        self.call_later(self.refresh_shell_chrome)

    def remember_dest_index(self, dest: str, index: int) -> None:
        self._dest_index[dest] = index

    def _leave_destination_for_action(self) -> None:
        if self._nav_dest:
            self._nav_return = self._nav_dest
        self._nav_dest = None

    def leave_destination(self) -> None:
        """Undrill Home to the destination menu without leaving the shell."""
        self._nav_dest = None
        if isinstance(self.screen, HomeScreen):
            self.screen.leave_destination()

    def open_destination(self, dest: str) -> None:
        if dest not in DEST_IDS:
            self.notify(f"Unknown destination {dest!r}", severity="warning")
            return
        self._nav_dest = dest
        self._nav_return = dest
        if isinstance(self.screen, HomeScreen):
            self.screen.enter_destination(dest)
            return
        if self.active and self.active.action != ROOT_ACTION_ID:
            self._write_active(self._make_active(action=ROOT_ACTION_ID))
        self._show_front()

    def open_action_from_nav(self, action_id: int) -> None:
        if self._invalid or not self.investigation:
            return
        if action_id not in self.investigation.actions:
            self.notify(f"Unknown action {action_id}", severity="error")
            return
        self._activate_action(action_id)

    def open_resource_view(
        self,
        resource_type: str,
        resource_id: str,
        *,
        label: str | None = None,
    ) -> None:
        name = label or resource_id
        if resource_type == "taxonomy":
            if self._session_runtime:
                self._open_universal_search(resource="metric")
                return
            self.workspace.taxonomy = resource_id
            self.remember_label(resource_id, name)
            self.persist_active_workspace()
            self.notify(f"Taxonomy set to {resource_id}")
            return
        if self._session_runtime and resource_type in {
            "entity",
            "metric",
            "release",
            "series",
        }:
            pane = None
            if resource_type == "entity":
                pane = "metrics"
            elif resource_type == "metric":
                pane = "definition"
            self._open_data_resource(resource_type, resource_id, name, pane=pane)
            return
        if resource_type == "metric":
            self.open_child_view(
                "metric",
                context=ResearchContext(metric=[resource_id]),
                description=f"Metric {name}",
            )
        elif resource_type == "entity":
            self.open_child_view(
                "entity",
                context=ResearchContext(entity=[resource_id]),
                description=f"Entity {name}",
            )
        elif resource_type == "release":
            self.open_child_view(
                "release",
                context=ResearchContext(release=[resource_id]),
                description=f"Release {name}",
            )
        elif resource_type == "series":
            self.open_child_view(
                "series",
                context=ResearchContext(series=[resource_id]),
                args={"series_id": resource_id},
                description=f"Series {name}",
            )
        else:
            self.open_child_view(
                "table",
                context=ResearchContext(series=[resource_id]),
                description=f"Series {name}",
            )

    def _make_action_screen(self) -> Screen:
        assert self.investigation is not None and self.active is not None
        action = self._route or self.investigation.get_action(self.active.action)
        ws = self.workspace
        try:
            spec = get_action(action.type)
        except KeyError as exc:
            raise InvestigationError(
                f"Unknown action type {action.type!r} (action {action.id})."
            ) from exc

        self.input_context = resolve_input_context(ws, action.context)
        kwargs = dict(action.args)
        kwargs["input_context"] = self.input_context
        if action.type == "home":
            # User (or cloned) text shown as markup: escape it.
            kwargs.setdefault("title", escape(self.investigation.title))
            body = escape(action.description or "")
            if ws.description:
                body = (body + "\n\n" if body else "") + (
                    escape(ws.description)
                )
            kwargs.setdefault("body", body)

        return spec.create_screen(self.client, self.workspace, **kwargs)

    def open_child_view(
        self,
        action_type: str,
        *,
        context: Optional[ResearchContext] = None,
        args: Optional[dict] = None,
        description: Optional[str] = None,
        record_history: bool = True,
    ) -> None:
        """Open a child route; only legacy/tutorial contexts persist a tree."""
        if record_history:
            resource_id = self._inspect_resource_id(action_type, context, args)
            if resource_id:
                self._record_resource_inspect(action_type, resource_id)
        if self._session_runtime:
            self._route_back.append(self._route)
            self._route = Action(id=-1, type=action_type, args=args or {},
                                 context=context, description=description)
            self._show_front()
            return
        if self._invalid or not self.investigation or not self.active:
            self.notify("No investigation loaded", severity="error")
            return
        self._record_ui_nav()
        self._leave_destination_for_action()
        try:
            action = add_action(
                self.investigation,
                action_type,
                parent_id=self.active.action,
                args=args or {},
                description=description,
                context=context,
                activate=True,
                app_dir=self.app_dir,
            )
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self._order = self.investigation.bfs_order()
        self.active = load_active(app_dir=self.app_dir)
        self.notify(f"Opened {action.type} {action.id}")
        self._show_current_action(reset=True)

    def _pop_transient_overlays(self) -> None:
        """Dismiss command palette / confirm; leave drawers alone when possible."""
        while len(self.screen_stack) > 2 and isinstance(
            self.screen,
            (
                CommandPalette,
                ConfirmForceModal,
                DrillDownModal,
                ObservationDetail,
            ),
        ):
            self.pop_screen()

    def _make_active(
        self,
        *,
        investigation: str | None = None,
        workspace: int | None = None,
        action: int | None = None,
    ) -> ActiveContext:
        """Build ActiveContext, always stamping the current project id."""
        assert self.active is not None
        return ActiveContext(
            session=self.active.session,
            investigation=(
                investigation
                if investigation is not None
                else self.active.investigation
            ),
            workspace=(
                workspace if workspace is not None else self.active.workspace
            ),
            action=action if action is not None else self.active.action,
            project=self.project_id,
        )

    def _write_active(self, ctx: ActiveContext) -> None:
        if ctx.project is None and self.project_id is not None:
            ctx = ActiveContext(
                investigation=ctx.investigation,
                workspace=ctx.workspace,
                action=ctx.action,
                project=self.project_id,
            )
        if self._session_runtime:
            self.active = ctx
            return
        self._suppress_poll = True
        try:
            save_active(ctx, app_dir=self.app_dir)
            self.active = ctx
            try:
                self._own_active_mtime = self._active_file().stat().st_mtime
                self._active_mtime = self._own_active_mtime
            except OSError:
                pass
        finally:
            self._suppress_poll = False

    def _refresh_inv_titles(self) -> None:
        """Cache investigation titles for tab chrome (best-effort)."""
        titles: dict[str, str] = {}
        if self.project is None or self.project_id is None:
            self._inv_titles = titles
            return
        for inv_id in self.project.investigations:
            try:
                inv = load_project_investigation(
                    self.project_id, inv_id, app_dir=self.app_dir
                )
                titles[inv_id] = (inv.title or inv_id).strip() or inv_id
            except (InvestigationError, OSError, KeyError):
                titles[inv_id] = inv_id
        self._inv_titles = titles

    def investigation_tab_chips(self) -> list[str]:
        """Rich markup chips for the investigation tab strip (footer)."""
        if self.project is None or self.active is None:
            return []
        order = self.project.investigations
        if len(order) < 2:
            # Single-tab projects: still show the active inv id quietly.
            label = self._inv_titles.get(
                self.active.investigation, self.active.investigation
            )
            return [escape(label)]
        chips: list[str] = []
        for inv_id in order:
            label = self._inv_titles.get(inv_id, inv_id)
            safe = escape(label)
            if inv_id == self.active.investigation:
                chips.append(f"[bold #4ade80][{safe}][/]")
            else:
                chips.append(safe)
        return chips

    @staticmethod
    def cycle_investigation_id(
        order: list[str], current: str, delta: int
    ) -> str | None:
        """Return the next investigation id in ``order``, or None if unusable."""
        if len(order) < 2:
            return None
        try:
            idx = order.index(current)
        except ValueError:
            idx = 0
        return order[(idx + delta) % len(order)]

    def _cycle_investigation(self, delta: int) -> None:
        if self._invalid or not self.project or not self.active:
            self.notify("No project loaded", severity="warning")
            return
        order = list(self.project.investigations)
        if len(order) < 2:
            self.notify("Only one investigation in this project", severity="warning")
            return
        target = self.cycle_investigation_id(
            order, self.active.investigation, delta
        )
        if target is None or target == self.active.investigation:
            return
        self._inv_resume[self.active.investigation] = (
            self.active.workspace,
            self.active.action,
        )
        workspace, action = self._inv_resume.get(
            target, (DEFAULT_WORKSPACE_ID, ROOT_ACTION_ID)
        )
        self._switch_investigation(target, action, workspace=workspace)
        label = self._inv_titles.get(target, target)
        self.notify(f"Investigation {label}", timeout=2)

    def action_next_investigation(self) -> None:
        self._cycle_investigation(1)

    def action_prev_investigation(self) -> None:
        self._cycle_investigation(-1)

    def _persist_workspace_if_dirty(self) -> None:
        if self._session_snapshot is not None:
            return
        if self._invalid or not self.investigation or not self.active:
            return
        try:
            ws = self.investigation.get_workspace(self.active.workspace)
        except InvestigationError:
            return
        # Screens mutate ``self.workspace`` in place (same object as ``ws``).
        if ws.resource_fingerprint() == self._ws_fingerprint:
            return
        self._suppress_poll = True
        try:
            persist_investigation(self.investigation, app_dir=self.app_dir)
            self._ws_fingerprint = ws.resource_fingerprint()
            try:
                self._inv_mtime = self._inv_file().stat().st_mtime
            except OSError:
                pass
        finally:
            self._suppress_poll = False

    def _poll_files(self) -> None:
        if self._suppress_poll:
            return
        if self._session_runtime:
            try:
                mtime = self._inv_file().stat().st_mtime_ns
            except OSError:
                return
            if mtime != self._inv_mtime:
                self.resync_from_disk()
            return
        self._persist_workspace_if_dirty()

        active_changed = False
        inv_changed = False
        try:
            am = self._active_file().stat().st_mtime
        except OSError:
            self._enter_invalid(f"Missing active context at {self._active_file()}.")
            return
        if self._active_mtime is not None and am != self._active_mtime:
            if self._own_active_mtime is not None and am == self._own_active_mtime:
                self._active_mtime = am
            else:
                active_changed = True

        if self.active is not None:
            try:
                im = self._inv_file().stat().st_mtime
            except OSError:
                self._enter_invalid(
                    f"Investigation file missing: {self._inv_file()}."
                )
                return
            if self._inv_mtime is not None and im != self._inv_mtime:
                inv_changed = True

        if not active_changed and not inv_changed:
            return

        prev_action = self.active.action if self.active else None
        prev_ws = self.active.workspace if self.active else None
        prev_inv = self.active.investigation if self.active else None
        self._reload_everything(force_screen=False)
        if self._invalid or not self.active:
            return
        if (
            inv_changed
            or self.active.action != prev_action
            or self.active.workspace != prev_ws
            or self.active.investigation != prev_inv
        ):
            self._show_current_action(reset=True)
        self.notify("Investigation reloaded", timeout=2)

    def action_next_sibling(self) -> None:
        self._navigate_sibling(+1)

    def action_prev_sibling(self) -> None:
        self._navigate_sibling(-1)

    def action_child_action(self) -> None:
        self._navigate_deeper()

    def action_parent_action(self) -> None:
        self._navigate_shallower()

    def _clear_pending_d(self) -> None:
        self._pending_d = False
        if self._d_timer is not None:
            self._d_timer.stop()
            self._d_timer = None

    def _screen_action_for_key(self, key: str) -> str | None:
        """Return the focused screen's binding action name for ``key``, if any."""
        bindings = getattr(self.screen, "BINDINGS", None) or ()
        for binding in bindings:
            if getattr(binding, "key", None) == key:
                action = getattr(binding, "action", None)
                if isinstance(action, str) and action:
                    # Textual allows ``action`` or ``action(params)``.
                    return action.split("(", 1)[0]
        return None

    def _expire_pending_d(self) -> None:
        """First ``d`` timed out with no second — forward to the screen binding.

        Host owns ``dd`` (delete). Screens like entity view also bind ``d``
        (toggle relation direction); a lone ``d`` must reach them after the
        chord window closes.
        """
        if not self._pending_d:
            return
        self._pending_d = False
        self._d_timer = None
        action_name = self._screen_action_for_key("d")
        if not action_name:
            return
        method = getattr(self.screen, f"action_{action_name}", None)
        if callable(method):
            method()

    def _delete_action_allowed(self) -> bool:
        """Same gates as check_action for delete — used by the ``dd`` chord."""
        if self._invalid or not self.active or not self.investigation:
            return False
        if isinstance(self.focused, Input):
            return False
        if isinstance(
            self.screen,
            (
                WorkspaceDrawer,
                SearchDrawer,
                ActivityDrawer,
                CommandPalette,
                DrillDownModal,
                DestinationScreen,
                HomeScreen,
                ObservationDetail,
            ),
        ):
            return False
        return True

    def on_key(self, event: events.Key) -> None:
        # Textual has no sequential chords; ``Binding("d,d")`` means ``d`` OR ``d``.
        if event.key != "d":
            if self._pending_d:
                self._clear_pending_d()
            return
        if not self._delete_action_allowed():
            self._clear_pending_d()
            return
        if self._pending_d:
            self._clear_pending_d()
            event.prevent_default()
            event.stop()
            self.action_delete_action()
            return
        self._pending_d = True
        self._d_timer = self.set_timer(self._DD_TIMEOUT, self._expire_pending_d)
        event.prevent_default()
        event.stop()

    def action_delete_action(self) -> None:
        """``dd`` — delete selected remark if any, else cascade-delete the action."""
        if not self._delete_action_allowed():
            return
        delete_remark = getattr(self.screen, "delete_selected_remark", None)
        if callable(delete_remark) and delete_remark():
            return
        assert self.active is not None
        assert self.investigation is not None
        action_id = self.active.action
        if action_id == ROOT_ACTION_ID:
            self.notify("Cannot delete the root action", severity="warning")
            return
        try:
            removed = remove_action(
                self.investigation,
                action_id,
                force=True,
                app_dir=self.app_dir,
            )
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self._order = self.investigation.bfs_order()
        self.active = load_active(app_dir=self.app_dir)
        self.notify("Deleted " + ", ".join(str(i) for i in removed))
        self._show_current_action(reset=True)

    def cycle_workspace(self, delta: int) -> None:
        """Switch workspaces (workspace drawer). Reopens the drawer if it was top."""
        reopen = isinstance(self.screen, WorkspaceDrawer)
        if reopen:
            self.pop_screen()
        self._navigate_workspace(delta)
        if reopen:
            self.push_screen(WorkspaceDrawer(self.workspace, self.labels))

    def _ui_nav_frame(self) -> tuple[str, int] | None:
        if not self.investigation or not self.active:
            return None
        return (self.investigation.id, self.active.action)

    def _record_ui_nav(self) -> None:
        if self._ui_nav_silent:
            return
        frame = self._ui_nav_frame()
        if frame is None:
            return
        if self._ui_nav_back and self._ui_nav_back[-1] == frame:
            return
        self._ui_nav_back.append(frame)
        self._ui_nav_fwd.clear()

    def _jump_ui_nav(self, frame: tuple[str, int]) -> None:
        inv_id, action_id = frame
        self._ui_nav_silent = True
        try:
            if self.investigation is None or self.investigation.id != inv_id:
                order = list(self.project.investigations) if self.project else []
                if inv_id not in order:
                    self.notify(
                        f"Cannot restore tab {inv_id}", severity="warning"
                    )
                    return
                self._switch_investigation(
                    inv_id, action_id, workspace=DEFAULT_WORKSPACE_ID
                )
                return
            if action_id not in self.investigation.actions:
                self.notify("Previous view no longer exists", severity="warning")
                return
            self._leave_destination_for_action()
            assert self.active is not None
            self._write_active(self._make_active(action=action_id))
            self._show_current_action(reset=True)
        finally:
            self._ui_nav_silent = False

    def action_nav_back(self) -> None:
        """Ctrl-o — previous UI view (not the research action log)."""
        if not self._ui_nav_back:
            self.notify("No previous view", severity="warning")
            return
        current = self._ui_nav_frame()
        if current is not None:
            self._ui_nav_fwd.append(current)
        frame = self._ui_nav_back.pop()
        self._jump_ui_nav(frame)

    def action_nav_forward(self) -> None:
        """Ctrl-i — next UI view after a back."""
        if not self._ui_nav_fwd:
            self.notify("No forward view", severity="warning")
            return
        current = self._ui_nav_frame()
        if current is not None:
            self._ui_nav_back.append(current)
        frame = self._ui_nav_fwd.pop()
        self._jump_ui_nav(frame)

    def _activate_action(self, action_id: int) -> None:
        self._record_ui_nav()
        self._leave_destination_for_action()
        assert self.active is not None
        self._write_active(self._make_active(action=action_id))
        self._show_current_action(reset=True)

    def _navigate_sibling(self, delta: int) -> None:
        if self._invalid or not self.active or not self.investigation:
            self.notify("No actions to navigate", severity="warning")
            return
        sibs = self.investigation.sibling_ids(self.active.action)
        if not sibs:
            return
        try:
            idx = sibs.index(self.active.action)
        except ValueError:
            idx = 0
        new_idx = idx + delta
        if new_idx < 0:
            self.notify("First sibling", severity="warning")
            return
        if new_idx >= len(sibs):
            self.notify("Last sibling", severity="warning")
            return
        self._activate_action(sibs[new_idx])

    def _navigate_deeper(self) -> None:
        if self._invalid or not self.active or not self.investigation:
            return
        kids = self.investigation.children(self.active.action)
        if not kids:
            self.notify("No child actions", severity="warning")
            return
        self._activate_action(kids[0].id)

    def _navigate_shallower(self) -> None:
        if self._invalid or not self.active or not self.investigation:
            return
        action = self.investigation.get_action(self.active.action)
        if action.parent_id is None:
            self.notify("Already at root", severity="warning")
            return
        self._activate_action(action.parent_id)

    def _navigate_workspace(self, delta: int) -> None:
        if self._invalid or not self.active or not self._ws_order:
            self.notify("Nothing else to switch to", severity="warning")
            return
        self._persist_workspace_if_dirty()
        try:
            idx = self._ws_order.index(self.active.workspace)
        except ValueError:
            idx = 0
        new_idx = idx + delta
        if new_idx < 0:
            self.notify("Already at the first set", severity="warning")
            return
        if new_idx >= len(self._ws_order):
            self.notify("Already at the last set", severity="warning")
            return
        new_ws = self._ws_order[new_idx]
        self._write_active(self._make_active(workspace=new_ws))
        assert self.investigation is not None
        self._apply_workspace(self.investigation.get_workspace(new_ws))
        self._show_current_action(reset=True)
        label = self.investigation.workspace.label or "saved set"
        self.notify(label, timeout=2)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if self._session_runtime and action in {"next_sibling", "prev_sibling", "child_action", "parent_action",
                                                "next_investigation", "prev_investigation", "delete_action",
                                                "nav_back", "nav_forward"}:
            return False
        if action in {
            "go_home",
            "universal_search",
            "new_investigation_tab",
            "new_minor_tab",
            "tab_jump",
            "save_active_query",
            "edit_active_query",
            "feedback_prompt",
            "bug_report",
            "show_activity",
            "major_data",
            "major_research",
            "major_history",
        } and isinstance(self.focused, Input):
            return False
        # ``colon_cycle`` stays active while the assistant input is focused so
        # ``:`` can flip to the command palette (panel also binds colon).
        tree_actions = {
            "tutorials",
            "command_palette",
            "next_sibling",
            "prev_sibling",
            "child_action",
            "parent_action",
            "next_investigation",
            "prev_investigation",
            "prev_minor_tab",
            "next_minor_tab",
            "show_help",
        }
        if action in tree_actions:
            if isinstance(self.focused, Input):
                return False
            # Drawers own up/down (and their own chrome); don't steal arrows.
            if action in {
                "next_sibling",
                "prev_sibling",
                "child_action",
                "parent_action",
            } and isinstance(
                self.screen,
                (
                    WorkspaceDrawer,
                    SearchDrawer,
                    ActivityDrawer,
                    CommandPalette,
                    DrillDownModal,
                    DestinationScreen,
                    HomeScreen,
                    ObservationDetail,
                ),
            ):
                return False
        return True

    def action_go_home(self) -> None:
        """Dismiss overlays and open the active investigation's research home."""
        if self._invalid or not self.investigation or not self.active:
            return
        self._nav_dest = None
        self._nav_return = None
        self._route = None
        self._route_back.clear()
        if self._session_runtime:
            from .research_overview import ResearchOverview

            self.shell_tabs.major = "research"
            self.shell_tabs.ensure_research_overview()
            self.shell_tabs.select_minor("research-overview")
            self._pop_transient_overlays()
            while len(self.screen_stack) > 2:
                self.pop_screen()
            overview = ResearchOverview()
            if len(self.screen_stack) <= 1:
                self.push_screen(overview)
            else:
                self.switch_screen(overview)
            self.call_later(self.refresh_shell_chrome)
            return
        while len(self.screen_stack) > 2:
            self.pop_screen()
        if self.active.action == ROOT_ACTION_ID:
            self._show_front(reset=True)
            self.notify("Home", timeout=1)
            return
        self._activate_action(ROOT_ACTION_ID)

    def action_new_investigation_tab(self) -> None:
        """Compat: pane ``+`` / N now opens a Session minor tab."""
        self.action_new_minor_tab()

    def action_new_investigation_tab_legacy(self) -> None:
        """Former multi-investigation tab create (kept for tests / recovery)."""
        # Leave the Shift+T tab menu if it's open.
        try:
            from ..actions.screen import BaseScreen
            from .shell import PaneBar

            if isinstance(self.screen, BaseScreen):
                pane = self.screen.query_one("#shell-pane-bar", PaneBar)
                if pane._jumping:
                    pane.cancel_jump()
        except Exception:  # noqa: BLE001
            pass
        if self._invalid or not self.project_id:
            self.notify("No project loaded", severity="error")
            return
        from .commands import ParsedCommand

        self._cmd_tab_new(
            ParsedCommand(name="tab", options={"op": "new"}, args=[])
        )

    def action_tab_jump(self) -> None:
        """Shift+T — open the tab menu (digits / N new / X close)."""
        start = getattr(self.screen, "action_shell_tab_jump", None)
        if callable(start):
            start()

    def switch_investigation_tab(self, investigation_id: str) -> None:
        """Activate another investigation tab (click or numbered jump)."""
        if self._invalid or not self.active or not self.project:
            return
        if investigation_id == self.active.investigation:
            return
        if investigation_id not in self.project.investigations:
            self.notify(f"Unknown tab {investigation_id!r}", severity="error")
            return
        self._inv_resume[self.active.investigation] = (
            self.active.workspace,
            self.active.action,
        )
        workspace, action = self._inv_resume.get(
            investigation_id, (DEFAULT_WORKSPACE_ID, ROOT_ACTION_ID)
        )
        self._switch_investigation(
            investigation_id, action, workspace=workspace
        )
        label = self._inv_titles.get(investigation_id, investigation_id)
        self.notify(f"Investigation {label}", timeout=2)

    def close_investigation_tab(
        self, investigation_id: str | None = None, *, force: bool = True
    ) -> None:
        """Close a tab (active if omitted). Refuses the last remaining tab.

        ``force`` is accepted for call-site compat and ignored — closes are
        immediate (no confirm modal).
        """
        del force
        if self._invalid or not self.project_id or not self.active or not self.project:
            return
        inv_id = investigation_id or self.active.investigation
        if inv_id not in self.project.investigations:
            self.notify(f"Unknown tab {inv_id!r}", severity="error")
            return
        if len(self.project.investigations) <= 1:
            self.notify("Cannot close the only tab", severity="warning")
            return
        self._persist_workspace_if_dirty()
        try:
            remove_investigation_from_project(
                self.project_id,
                inv_id,
                app_dir=self.app_dir,
                activate_fallback=True,
            )
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self._inv_resume.pop(inv_id, None)
        self._nav_dest = None
        self._reload_everything(force_screen=True)
        self.notify(f"Removed tab {inv_id}")

    def _data_session_id(self) -> str | None:
        if self.active is None:
            return None
        return getattr(self.active, "session", None) or self.active.investigation

    def _persist_data_views(self) -> None:
        if not self._data_views_ready:
            return
        session_id = self._data_views_session or self._data_session_id()
        if not session_id:
            return
        from .data_views import save_data_views

        try:
            save_data_views(
                session_id,
                self.shell_tabs.list_minors("data"),
                self.shell_tabs.active_id("data"),
                app_dir=self.app_dir,
            )
        except Exception:  # noqa: BLE001
            return

    def _restore_data_views(self, session_id: str | None) -> None:
        self.shell_tabs.ensure_data_hub()
        self.shell_tabs.ensure_research_overview()
        self._data_views_session = session_id
        if not session_id:
            self._data_views_ready = True
            return
        from .data_views import load_data_views, migrate_observation_tabs
        from .shell import MinorTab

        try:
            tabs, active_id = load_data_views(session_id, app_dir=self.app_dir)
        except Exception:  # noqa: BLE001
            tabs, active_id = [], None
        tabs, active_id = migrate_observation_tabs(tabs, active_id)
        for tab in tabs:
            if not isinstance(tab, MinorTab):
                continue
            if tab.kind == "table":
                if tab.id == active_id:
                    active_id = "data-hub"
                continue
            try:
                self.shell_tabs.add_minor(tab, major="data", activate=False)
            except ValueError:
                break
        if active_id:
            self.shell_tabs.select_minor(active_id, major="data")
        self._data_views_ready = True

    def refresh_shell_chrome(self, screen: Screen | None = None) -> None:
        """Push project/tabs/sidebar state into the front BaseScreen shell."""
        from ..actions.screen import BaseScreen
        from .shell import MajorTabBar, PaneBar, ProjectHeader, ResearchSidebar

        target = screen or self.screen
        if not isinstance(target, BaseScreen) or not target.SHELL_ENABLED:
            return
        try:
            header = target.query_one("#shell-header", ProjectHeader)
            pane_bar = target.query_one("#shell-pane-bar", PaneBar)
            sidebar = target.query_one("#shell-sidebar", ResearchSidebar)
        except Exception:  # noqa: BLE001
            return

        title = "JST"
        if self.investigation:
            title = self.investigation.title or self.investigation.id
        if self.project and self.project_id:
            title = self.project.title or self.project_id
        if self._session_snapshot:
            title = self._session_snapshot.title or self._session_snapshot.id
        header.set_project(title)

        try:
            major_bar = target.query_one("#shell-major-tabs", MajorTabBar)
            major_bar.set_active(self.shell_tabs.major)
        except Exception:  # noqa: BLE001
            pass

        order, labels, active_minor = self.shell_tabs.pane_order_labels()
        marks: dict[str, str] = {}
        pane_bar.set_tabs(
            order,
            labels=labels,
            active=active_minor,
            marks=marks,
        )

        # Queries live only on the Research major tab. Data/History hide the
        # sidebar; Data collect opens a query-pick drawer instead.
        show_queries = self.shell_tabs.major == "research"
        sidebar.sidebar_collapsed = not show_queries

        queries = []
        active_qid = None
        if show_queries and self.investigation:
            labels = self.labels

            def _rows(ids: list[str]) -> list[tuple[str, str]]:
                seen: set[str] = set()
                out: list[tuple[str, str]] = []
                for rid in ids:
                    if rid in seen:
                        continue
                    seen.add(rid)
                    out.append((rid, labels.get(rid, rid)))
                return out

            missing_typed: list[tuple[str, str]] = []
            for q in sorted(
                self.investigation.queries.values(), key=lambda x: x.id
            ):
                for rid in q.metric:
                    if rid not in labels:
                        missing_typed.append(("metric", rid))
                for rid in q.entity:
                    if rid not in labels:
                        missing_typed.append(("entity", rid))
                for rid in q.series:
                    if rid not in labels:
                        missing_typed.append(("series", rid))
                queries.append(
                    {
                        "id": q.id,
                        "name": q.name or "",
                        "in_report": bool(q.in_report),
                        "empty": q.is_empty(),
                        "entities": _rows(list(q.entity)),
                        "metrics": _rows(list(q.metric)),
                        "series": _rows(list(q.series)),
                    }
                )
            try:
                action = self._route or self.investigation.get_action(self.active.action)
                if action.type in {"query", "table"}:
                    active_qid = action.args.get("query_id")
            except Exception:  # noqa: BLE001
                active_qid = None
            if active_qid is None:
                tab = self.shell_tabs.get(
                    self.shell_tabs.active_id() or ""
                )
                if tab is not None and tab.kind == "table":
                    qid = tab.payload.get("query_id")
                    if qid is not None:
                        active_qid = qid
            if missing_typed:
                self._hydrate_missing_labels(missing_typed)
        sidebar.refresh_queries(
            queries,
            active_query_id=active_qid if show_queries else None,
        )
        notes = []
        active_note_id = None
        if show_queries:
            session = self._load_active_session()
            if session:
                for note in sorted(session.notes.values(), key=lambda n: n.id):
                    query = session.queries.get(note.query_id) if note.query_id else None
                    title = (
                        note.title
                        or (query.name if query and note.view else None)
                        or note.id
                    )
                    notes.append(
                        {
                            "id": note.id,
                            "title": title,
                            "has_view": session.note_view(note) is not None,
                        }
                    )
            tab = self.shell_tabs.get(self.shell_tabs.active_id() or "")
            if tab is not None:
                active_note_id = tab.payload.get("note_id")
        sidebar.refresh_notes(
            notes,
            active_note_id=active_note_id if show_queries else None,
        )
        self._persist_data_views()

    def action_universal_search(self) -> None:
        """Open universal search (``/``).

        On the Data major tab, inspecting entity/metric/release opens a Data
        minor tab (same as Data hub e/m/l). Elsewhere, inspect opens a view.
        """
        if self.shell_tabs.major == "data":
            self._open_universal_search_for_data(resource="all")
            return
        self._open_universal_search(context="global")

    def _open_universal_search(self, *, context: str = "global", resource: str = "all") -> None:
        from .universal_search import UniversalSearchModal

        def done(result):
            if not isinstance(result, dict) or not result.get("id"):
                return
            kind, rid = result.get("type"), result["id"]
            label = str(result.get("label") or rid)
            self.remember_label(rid, label)
            action = result.get("action")
            if action == "inspect":
                if context == "data" and kind in {"entity", "metric", "release", "series"}:
                    pane = None
                    if kind == "entity":
                        pane = "metrics"
                    elif kind == "metric":
                        pane = "definition"
                    self._open_data_resource(kind, rid, label, pane=pane)
                else:
                    self.open_resource_view(kind, rid, label=label)
            elif action in {"collect", "add_to_query"}:
                if context == "new_query":
                    self._create_query_with_resource(kind, rid)
                else:
                    self._collect_resource(kind, rid)

        query = self.analytical_query_for_table(self._active_query_id())
        self.push_screen(UniversalSearchModal(
            self.client, context=context, resource=resource, app_dir=self.app_dir,
            project_id=self.project_id,
            investigation_id=self.active.investigation if self.active else None,
            selected_entities=list(query.entity) if query else [],
            selected_metrics=list(query.metric) if query else [],
        ), done)

    def _active_query_id(self) -> int | None:
        tab = self.shell_tabs.get(self.shell_tabs.active_id() or "")
        if tab and tab.kind == "table":
            return tab.payload.get("query_id")
        if not self._session_runtime and self.investigation and self.active:
            action = self.investigation.actions.get(self.active.action)
            if action and action.type in {"query", "table"}:
                return action.args.get("query_id")
        return None

    def _query_rows_for_picker(self) -> list[dict]:
        """Lightweight query list for the Data collect drawer."""
        if not self.investigation:
            return []
        labels = self.labels
        rows: list[dict] = []
        for q in sorted(self.investigation.queries.values(), key=lambda x: x.id):
            rows.append(
                {
                    "id": q.id,
                    "name": q.name or "",
                    "in_report": bool(q.in_report),
                    "empty": q.is_empty(),
                    "entities": [(e, labels.get(e, e)) for e in q.entity],
                    "metrics": [(m, labels.get(m, m)) for m in q.metric],
                    "series": [(s, labels.get(s, s)) for s in q.series],
                }
            )
        return rows

    def add_resource_to_query(self, resource_type: str, resource_id: str) -> None:
        """Pick a query, or create one, then add this entity or metric."""
        if resource_type not in {"metric", "entity", "series"}:
            self.notify(f"Cannot add {resource_type} to a query", severity="warning")
            return
        if not resource_id:
            self.notify("No resource selected", severity="warning")
            return
        self._collect_resource_pick_query(resource_type, resource_id)

    def _collect_resource(self, resource_type: str, resource_id: str) -> None:
        if resource_type not in {"metric", "entity", "series"}:
            self.notify(f"Cannot collect {resource_type}", severity="warning")
            return
        query_id = self._active_query_id()
        if query_id is None:
            self._collect_resource_pick_query(resource_type, resource_id)
        else:
            self._patch_query_membership(query_id, resource_type, resource_id, remove=False)

    def _collect_resource_pick_query(
        self, resource_type: str, resource_id: str
    ) -> None:
        """Data-tab collect: drawer to pick an existing query or create one."""
        from .query_pick_drawer import QueryPickDrawer

        label = self.labels.get(resource_id, resource_id)

        def _done(choice: object | None) -> None:
            if choice is None:
                return
            if choice == "new":
                self._create_query_with_resource(resource_type, resource_id)
                return
            try:
                qid = int(choice)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return
            self._patch_query_membership(
                qid, resource_type, resource_id, remove=False
            )

        self.push_screen(
            QueryPickDrawer(
                self._query_rows_for_picker(),
                resource_type=resource_type,
                resource_id=resource_id,
                resource_label=str(label),
            ),
            _done,
        )

    def _create_query_with_resource(self, resource_type: str, resource_id: str) -> None:
        if resource_type not in {"metric", "entity", "series"}:
            self.notify(f"Cannot use {resource_type} in a query", severity="warning")
            return
        result = self._submit_session_edit("query.add", {
            "name": self.labels.get(resource_id, resource_id), resource_type: [resource_id],
        })
        if result:
            self.open_query_view(result["query_id"])

    def query_compose_add_resource(self, kind: str, query_id: int) -> None:
        """Sidebar ``+ Add`` under a query — open scoped ResourcePicker."""
        if not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        try:
            query = self.investigation.get_query(int(query_id))
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        from ..actions.base import label_for
        from .resource_picker import ResourcePickerModal

        labels = self.labels
        seed_metric = query.metric[0] if query.metric else None
        seed_entity = query.entity[0] if query.entity else None
        scope_metric = (
            seed_metric if kind == "entity" and seed_metric else None
        )
        scope_entity = (
            seed_entity if kind == "metric" and seed_entity else None
        )
        scope_label = None
        if scope_metric:
            scope_label = label_for(labels, scope_metric)
        elif scope_entity:
            scope_label = label_for(labels, scope_entity)
        exclude = list(
            query.entity
            if kind == "entity"
            else query.metric
            if kind == "metric"
            else query.series
        )

        def _done(result: object | None) -> None:
            if not isinstance(result, dict):
                return
            rid = str(result.get("id") or "")
            if not rid:
                return
            label = str(result.get("label") or rid)
            self.remember_label(rid, label)
            self._patch_query_membership(
                int(query_id), kind, rid, remove=False
            )

        self.push_screen(
            ResourcePickerModal(
                self.client,
                kind,  # type: ignore[arg-type]
                app_dir=self.app_dir,
                project_id=self.project_id,
                investigation_id=(
                    self.active.investigation if self.active else None
                ),
                scope_metric=scope_metric,
                scope_entity=scope_entity,
                scope_label=scope_label,
                exclude_ids=exclude,
            ),
            _done,
        )

    def query_compose_remove_resource(
        self, kind: str, resource_id: str, query_id: int
    ) -> None:
        """Sidebar chip remove under a query's nested membership."""
        self._patch_query_membership(
            int(query_id), kind, resource_id, remove=True
        )

    def _patch_query_membership(self, query_id: int, kind: str, resource_id: str, *, remove: bool) -> None:
        if kind not in {"metric", "entity", "series"}:
            self.notify(f"Cannot change {kind}", severity="warning")
            return
        field = f"{'remove' if remove else 'add'}_{kind}"
        if self._session_runtime:
            if self._submit_session_edit("query.patch", {"query_id": query_id, field: [resource_id]}):
                reload_table = getattr(self.screen, "action_load", None)
                if self._active_query_id() == query_id and callable(reload_table):
                    reload_table()
            return
        from ..ops.query_ops import patch_query_op

        try:
            result = patch_query_op(query_id, investigation=self.active.investigation if self.active else None,
                                    app_dir=self.app_dir, **{field: [resource_id]})
            if result.status == "error":
                raise InvestigationError(result.error or "Update failed")
            self.resync_from_disk()
        except (ValueError, InvestigationError, OSError) as exc:
            self.notify(str(exc), severity="error")

    def action_new_query(self) -> None:
        """Open search to seed a draft query (workspace bag no longer used)."""
        if self._invalid or not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        self.notify("Search for a metric or entity to start a query")
        self._open_universal_search(context="new_query", resource="all")

    def action_save_active_query(self) -> None:
        self.save_current_view_as_note()

    def action_edit_active_query(self) -> None:
        if self._active_query_id() is not None:
            self.notify("Use the query rail to edit its metrics, entities, and series")

    def action_feedback_prompt(self) -> None:
        """Prompt for feedback text then queue the local outbox."""
        from .feedback_modal import FeedbackModal

        def _done(message: str | None) -> None:
            if message:
                self._cmd_feedback(message)

        self.push_screen(FeedbackModal(), _done)

    def action_bug_report(self) -> None:
        """``!`` — expand footer bug form (keeps the screen context visible)."""
        screen = self.screen
        # Toggle closed if already open on this screen.
        cancel = getattr(screen, "cancel_bug_report", None)
        if callable(cancel):
            try:
                panel_open = getattr(
                    screen.query_one("#bug-report-panel"), "is_open", False
                )
            except Exception:  # noqa: BLE001
                panel_open = False
            if panel_open:
                cancel()
                return

        summary = ""
        if hasattr(screen, "bug_report_summary"):
            try:
                summary = str(screen.bug_report_summary() or "")
            except Exception:  # noqa: BLE001
                summary = f"[dim]{type(screen).__name__}[/]"
        else:
            summary = f"[dim]{type(screen).__name__}[/]"
        # Snapshot at ``!`` time — before the user edits the form.
        replication = self._screen_bug_replication(screen)
        screen_name = type(screen).__name__

        open_panel = getattr(screen, "open_bug_report", None)
        if callable(open_panel):
            open_panel(
                context_summary=summary,
                replication=replication,
                screen_name=screen_name,
            )
            return

        # Non-shell screens: fall back to a quick prompt via notify + empty save.
        self.notify(
            "Bug report form needs a research screen — open a query/view first",
            severity="warning",
        )

    def _screen_bug_replication(self, screen=None) -> dict:
        screen = screen if screen is not None else self.screen
        if hasattr(screen, "bug_report_snapshot"):
            try:
                snap = screen.bug_report_snapshot()
                if isinstance(snap, dict):
                    return snap
            except Exception as exc:  # noqa: BLE001
                return {
                    "kind": "error",
                    "screen": type(screen).__name__,
                    "error": str(exc),
                }
        return {"kind": "screen", "screen": type(screen).__name__}

    def _save_bug_report(
        self,
        message: str,
        *,
        replication: dict,
        screen_name: str,
    ) -> None:
        from ..ops import bug_report as br

        payload = br.save_bug_report(
            message,
            replication=replication,
            screen=screen_name,
            project_id=self.project_id,
            investigation_id=(
                self.active.investigation if self.active else None
            ),
            app_dir=self.app_dir,
        )
        path = payload.get("path") or ""
        rid = payload.get("bug_report_id") or ""
        self.notify(f"Bug report saved ({rid}) → {path}", timeout=6)

    def ensure_action(
        self,
        action_type: str,
        *,
        args: Optional[dict] = None,
        description: Optional[str] = None,
        match: str = "type",
    ):
        """Activate an existing root child of this type, or add one."""
        if self._invalid or not self.investigation or not self.active:
            self.notify("No investigation loaded", severity="error")
            return None
        args = dict(args or {})
        for child in self.investigation.children(ROOT_ACTION_ID):
            if child.type != action_type:
                continue
            if match == "args" and dict(child.args) != args:
                continue
            self._activate_action(child.id)
            return child
        self._record_ui_nav()
        try:
            action = add_action(
                self.investigation,
                action_type,
                parent_id=ROOT_ACTION_ID,
                args=args,
                description=description,
                activate=True,
                app_dir=self.app_dir,
            )
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return None
        self._order = self.investigation.bfs_order()
        self.active = load_active(app_dir=self.app_dir)
        self.notify(f"Opened {action.type} {action.id}")
        self._show_current_action(reset=True)
        return action

    def open_query_view(self, query_id: int) -> None:
        """Open a query on the Research tab (TS/CS/MM — not chart workbench)."""
        if not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        try:
            query = self.investigation.get_query(query_id)
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self.open_research_table_tab(query_id=query.id)

    def open_research_series(self, series_id: str, label: str | None = None) -> None:
        result = self._submit_session_edit("query.add", {"name": label or series_id, "series": [series_id], "tail": 24})
        if result:
            self.open_research_table_tab(kind="time_series", query_id=result["query_id"])

    def query_from_workspace(self) -> None:
        """Legacy tutorial adapter; Sessions start from an explicit query."""
        if self._session_runtime:
            self.open_research_query_tab()
            return
        if self._invalid or not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        try:
            query = add_query(self.investigation, from_workspace=True, app_dir=self.app_dir)
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self.notify(f"Created query {query.id}")
        self.open_query_view(query.id)
        self.refresh_shell_chrome()

    def action_command_palette(self) -> None:
        """Open the command palette (also used when cycling from Assistant)."""
        self._open_command_palette()

    def action_colon_cycle(self) -> None:
        """``:`` — open Assistant, or cycle Assistant ↔ command palette."""
        if self._invalid:
            return
        if isinstance(self.screen, CommandPalette):
            # Dismiss palette, then open the footer assistant.
            self.screen.dismiss("__cycle_assistant__")
            return
        if self._assistant_is_open():
            self._close_assistant_panel()
            self.call_later(self._open_command_palette)
            return
        self._open_command_palette()

    def _open_command_palette(self) -> None:
        if self._invalid:
            return
        if isinstance(self.screen, CommandPalette):
            return
        self.push_screen(
            CommandPalette(
                history=self._command_history,
                investigation=self.investigation,
                session=self._session_snapshot if self._session_runtime else None,
            ),
            self._on_command_submitted,
        )

    def _on_command_submitted(self, line: str | None) -> None:
        if line == "__cycle_assistant__":
            self.call_later(self.open_assistant)
            return
        if not line:
            return
        if line not in self._command_history:
            self._command_history.append(line)
        if self._session_runtime:
            self.call_later(self._dispatch_session_palette, line)
            return
        goto = parse_goto(line)
        if goto is not None:
            self._pending_goto = goto
            self.call_later(self._run_pending_command)
            return
        try:
            parsed = parse_command_line(line)
        except CommandError as exc:
            self.notify(str(exc), severity="error")
            return
        # Run after the palette finishes dismissing — screen switches inside
        # the dismiss callback can wedge Textual's message pump.
        self._pending_command = parsed
        self.call_later(self._run_pending_command)

    def _dispatch_session_palette(self, line: str) -> None:
        from ..ops.session_commands import COMMANDS, parse_command

        raw = line.strip().removeprefix(":").strip()
        if raw in ("data", "research", "history"):
            self.switch_major_tab(raw)
            return
        if raw in {"theme dark", "theme light"}:
            self.theme = "nocturne-sage" if raw.endswith("dark") else "moss-paper"
            return
        if raw == "publish":
            self._cmd_publish()
            return
        if raw == "tutorial":
            self._open_tutorial_menu_screen(False)
            return
        if raw in {"tips on", "tips off"}:
            self.set_tips(raw.endswith("on"))
            return
        if raw == "undo":
            self.undo_last_session_change()
            return
        if raw == "save view":
            self.save_current_view_as_note()
            return
        try:
            if raw.startswith("open query "):
                self.open_query_view(int(raw.removeprefix("open query ")))
                return
            if raw.startswith("open note "):
                note_id = raw.removeprefix("open note ").strip()
                session = self._session_snapshot
                note = session.notes.get(note_id) if session else None
                if note is not None and session.note_view(note) is not None:
                    self.open_note_analytical_pin(note_id)
                else:
                    self._show_session_result("note.show", {"note_id": note_id})
                return
            parsed = parse_command(raw)
            if not parsed:
                raise ValueError(f"Unknown command: {raw}")
            name, inputs = parsed
        except ValueError as exc:
            self.notify(str(exc), severity="error")
            return
        if COMMANDS[name].writes:
            result = self._submit_session_edit(name, inputs)
            if result and name == "query.add":
                self.open_query_view(result["query_id"])
        else:
            self._show_session_result(name, inputs)

    def _show_session_result(self, name, inputs, *, actor="tui") -> None:
        from ..ops.session_commands import execute

        sid = self._session_id()
        origin = self.screen

        async def run():
            try:
                result = await asyncio.to_thread(
                    execute, name, inputs, client=self.client, actor=actor,
                    session_id=sid, app_dir=self.app_dir,
                )
                if result.status == "error":
                    raise InvestigationError(result.error or "Operation failed")
            except (ValueError, InvestigationError, OSError) as exc:
                self.notify(str(exc), severity="error")
                return
            if self._session_id() != sid or self.screen is not origin:
                return
            if name == "history.rerun":
                self.notify(f"Reran · {result.event_id}")
                if self.shell_tabs.major == "history":
                    self._show_history_screen()
                return
            if name == "history.inspect":
                from .artifact_modal import ArtifactModal

                self.push_screen(ArtifactModal(result.data["event"]))
                return
            self.push_screen(SessionResultScreen(name, result.data))

        self.run_worker(run(), group="session-command", exclusive=True, exit_on_error=False)

    def _run_pending_command(self) -> None:
        goto = self._pending_goto
        self._pending_goto = None
        if goto is not None:
            if goto == "home":
                self.action_go_home()
            else:
                self.open_destination(goto)
            return
        parsed = self._pending_command
        self._pending_command = None
        if parsed is not None:
            self._dispatch_command(parsed)

    def _dispatch_command(self, parsed: ParsedCommand) -> None:
        if parsed.name == "search":
            self._open_search_drawer(parsed.args[0], parsed.args[1])
        elif parsed.name == "query":
            qid = parsed.options.get("query_id")
            if qid is None:
                self.query_from_workspace()
            else:
                self.open_query_view(int(qid))
        elif parsed.name == "add":
            self._cmd_add(parsed)
        elif parsed.name == "rm":
            self._cmd_rm(parsed, force=bool(parsed.options.get("force")))
        elif parsed.name == "rename":
            self._cmd_rename(parsed)
        elif parsed.name == "tab":
            self._cmd_tab(parsed)
        elif parsed.name == "annotate":
            self._cmd_annotate(parsed)
        elif parsed.name == "publish":
            self._cmd_publish()
        elif parsed.name == "tutorial":
            self._open_tutorial_menu_screen(False)
        elif parsed.name == "tips":
            state = parsed.options.get("state")
            self.set_tips(not self._tips_on if state is None else bool(state))
        elif parsed.name == "feedback":
            self._cmd_feedback(str(parsed.options.get("message") or ""))
        elif parsed.name == "activity":
            self.action_show_activity()
        elif parsed.name == "assistant":
            self.open_assistant()
        elif parsed.name == "undo":
            self.undo_last_session_change()

    def _feedback_diagnostics(self) -> dict:
        from ..ops import feedback as fb

        inv = self.investigation
        ws = inv.workspace if inv else None
        action = None
        if inv and self.active and self.active.action in inv.actions:
            action = inv.actions[self.active.action]
        return fb.capture_diagnostics(
            screen=type(self.screen).__name__,
            project_id=self.project_id,
            investigation_id=(
                self.active.investigation if self.active else None
            ),
            workspace=(
                {
                    "metric": list(ws.metric),
                    "entity": list(ws.entity),
                    "series": list(ws.series),
                    "taxonomy": ws.taxonomy,
                    "head": ws.head,
                    "tail": ws.tail,
                }
                if ws
                else None
            ),
            view={
                "type": type(self.screen).__name__,
                "action_id": self.active.action if self.active else None,
                "action_type": action.type if action else None,
                "args": dict(action.args) if action else None,
                "size": (
                    [self.size.width, self.size.height]
                    if getattr(self, "size", None)
                    else None
                ),
            },
            app_dir=self.app_dir,
            extra={
                "action": self.active.action if self.active else None,
            },
        )

    def _cmd_feedback(self, message: str) -> None:
        from ..ops import feedback as fb

        result = fb.submit_feedback(
            message,
            project_id=self.project_id,
            investigation_id=(
                self.active.investigation if self.active else None
            ),
            screen=type(self.screen).__name__,
            diagnostics=self._feedback_diagnostics(),
            app_dir=self.app_dir,
        )
        if result.status == "error":
            self.notify(result.error or "Feedback failed", severity="error")
            return
        fid = (result.data or {}).get("feedback_id")
        self.notify(
            f"Feedback queued locally ({fid}). "
            "Inspect with `jst actions feedback ls`."
        )

    def _cmd_publish(self) -> None:
        """Draft the page's text, confirm, then publish in a background thread."""
        inv = self.investigation
        if not inv:
            self.notify("No investigation loaded", severity="error")
            return
        if self._publishing:
            self.notify("Already publishing…")
            return
        try:
            api_key = self.client.api_key
        except ApiKeyNotSetError:
            self.notify(
                "Publishing needs an API key. Run `jst login` first.",
                severity="error",
            )
            return
        if self._session_runtime:
            from ..publish import last_publication

            try:
                session = self._load_active_session()
                snapshot = session.to_publication_investigation()
            except InvestigationError as exc:
                self.notify(str(exc), severity="warning")
                return
            if not snapshot.queries:
                self.notify("Add a query or a Note with a query to the Investigation first", severity="warning")
                return
            previous = last_publication(snapshot.id, app_dir=self.app_dir)
            if previous is None and session.migrated_from:
                legacy_id = session.migrated_from.get("investigation")
                if legacy_id and legacy_id != snapshot.id:
                    previous = last_publication(legacy_id, app_dir=self.app_dir)

            def confirmed(mode):
                if mode:
                    self.call_later(self._start_publish, snapshot, api_key, mode,
                                    previous["id"] if previous else None, True, previous)

            self.push_screen(PublishConfirmModal(snapshot, previous["url"] if previous else None), confirmed)
            return
        # Multi-tab: publish the whole project (v2 wire). No single-inv draft.
        if self.project and len(self.project.investigations) > 1:
            from ..ops.curation import project_publication_projection
            from ..ops.result import OperationError
            from ..publish import configured_site_url, last_publication

            try:
                projected, _notes = project_publication_projection(
                    self.project.id, app_dir=self.app_dir
                )
            except OperationError as exc:
                self.notify(escape(str(exc)), severity="warning", timeout=12)
                return
            previous = last_publication(self.project.id, app_dir=self.app_dir)
            query_count = sum(
                len(t["queries"]) for t in projected["investigations"]
            )
            self.notify(
                f"Publishing {len(projected['investigations'])} tabs / "
                f"{query_count} quer{'y' if query_count == 1 else 'ies'}…",
                timeout=10,
            )
            site_url = configured_site_url(self.client)
            self._publishing = True
            self.publish_outcome = None
            loop = asyncio.get_running_loop()
            context = contextvars.copy_context()
            project_id = self.project.id
            mode = "new"
            previous_id = previous["id"] if previous is not None else None
            # Prefer update when a prior link exists; :publish always offers
            # a fresh link via CLI. TUI keeps the previous link when present.
            if previous_id is not None:
                mode = "update"

            def _run() -> None:
                from ..publish import (
                    PublishError,
                    QueriesChangedError,
                    publish_project,
                    record_publication,
                    update_project_publication,
                )

                url: Optional[str] = None
                error: Optional[str] = None
                used_mode = mode
                try:
                    if mode == "update" and previous_id is not None:
                        try:
                            result = update_project_publication(
                                project_id,
                                previous_id,
                                api_key=api_key,
                                site_url=site_url,
                                app_dir=self.app_dir,
                            )
                        except QueriesChangedError:
                            used_mode = "new"
                            result = publish_project(
                                project_id,
                                api_key=api_key,
                                site_url=site_url,
                                app_dir=self.app_dir,
                            )
                    else:
                        result = publish_project(
                            project_id,
                            api_key=api_key,
                            site_url=site_url,
                            app_dir=self.app_dir,
                        )
                    url = result["url"]
                    record_publication(
                        project_id, result, app_dir=self.app_dir
                    )
                except PublishError as exc:
                    error = str(exc)
                except Exception as exc:
                    error = f"Publish failed: {exc}"
                self.publish_outcome = PublishOutcome(
                    url, error, used_mode == "update"
                )
                if self._quitting or loop is None:
                    return
                try:
                    loop.call_soon_threadsafe(
                        self._show_publish_outcome, context=context
                    )
                except RuntimeError:
                    pass

            self.publish_thread = threading.Thread(
                target=_run,
                name="jst-publish-project",
                daemon=True,
            )
            self.publish_thread.start()
            return
        report_queries = [q for q in inv.queries.values() if q.in_report]
        if not report_queries:
            self.notify(
                "Nothing to publish yet. Save a report query with :query, "
                "or promote one with `jst actions promote`.",
                severity="warning",
            )
            return
        self._open_publish_draft(api_key)

    def _open_publish_draft(
        self,
        api_key: str,
        text: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        """The whole page as one Markdown draft; a retry keeps the author's text."""
        from ..publish import PublishError, last_publication
        from ..publish_draft import build_draft
        from ..publish_sync import label, pull_for_publish

        inv = self.investigation
        if not inv:
            return
        web_versions = None
        previous = last_publication(inv.id, app_dir=self.app_dir)
        if text is None and previous is not None:
            # Pull text edited on the page since the last publish (JEF-166).
            try:
                pull = pull_for_publish(inv, previous)
            except PublishError as exc:
                self.notify(
                    escape(f"Couldn't check the page for edits: {exc}"),
                    severity="warning",
                )
            else:
                if pull.pulled:
                    self._save_investigation(pull.investigation)
                    inv = pull.investigation
                    self.notify(
                        "Pulled edits made on the page: "
                        + ", ".join(label(k) for k in pull.pulled)
                    )
                if pull.conflicts:
                    web_versions = pull.conflicts
                    self.notify(
                        "Edited both here and on the page: "
                        + ", ".join(label(k) for k in pull.conflicts)
                        + ". The page's version is in the draft.",
                        severity="warning",
                        timeout=10,
                    )
        self.push_screen(
            PublishDraftScreen(
                text if text is not None else build_draft(inv, web_versions),
                title=inv.title,
                error=error,
            ),
            lambda result: self._on_publish_draft(api_key, result),
        )

    def _save_investigation(self, updated: Investigation) -> None:
        """Persist ``updated`` as the current investigation and refresh views."""
        self._suppress_poll = True
        try:
            persist_investigation(
                updated, app_dir=self.app_dir, project_id=self.project_id
            )
            self.investigation = updated
            try:
                self._inv_mtime = self._inv_file().stat().st_mtime
            except OSError:
                pass
        finally:
            self._suppress_poll = False
        self._refresh_annotation_surfaces()
        for screen in self.screen_stack:
            if isinstance(screen, HomeScreen):
                screen.refresh_live()

    def _on_publish_draft(self, api_key: str, text: Optional[str]) -> None:
        from ..publish_draft import DraftError, apply_draft

        if text is None or not self.investigation:
            return
        try:
            updated, changes = apply_draft(self.investigation, text)
        except DraftError as exc:
            self._open_publish_draft(api_key, text=text, error=str(exc))
            return
        if changes:
            # Save the text to the investigation first, so it's kept even if
            # the user cancels the publish or it fails.
            self._save_investigation(updated)
            self.notify(f"Saved: {changes.summary()}")
        from ..publish import last_publication

        # Publish exactly what the dialog shows, even if the file reloads
        # (or another investigation opens) while it's open.
        snapshot = copy.deepcopy(self.investigation)
        previous = last_publication(snapshot.id, app_dir=self.app_dir)
        self.push_screen(
            PublishConfirmModal(
                snapshot, previous["url"] if previous is not None else None
            ),
            lambda mode: self._start_publish(
                snapshot,
                api_key,
                mode,
                previous["id"] if previous is not None else None,
            )
            if mode is not None
            else None,
        )

    def _start_publish(
        self,
        snapshot: Investigation,
        api_key: str,
        mode: str = "new",
        previous_id: Optional[str] = None,
        session_projection: bool = False,
        previous: Optional[dict] = None,
    ) -> None:
        from ..publish import configured_site_url

        if not self.investigation or self.investigation.id != snapshot.id:
            self.notify(
                "The investigation changed while the dialog was open. "
                "Run :publish again.",
                severity="warning",
            )
            return
        site_url = configured_site_url(self.client)
        self._publishing = True
        n = len(snapshot.queries)
        self.notify(
            "Updating the page's text…"
            if mode == "update"
            else f"Publishing: running {n} quer{'y' if n == 1 else 'ies'}…",
            timeout=10,
        )
        self.publish_outcome = None
        loop = asyncio.get_running_loop()
        # Textual's context (the active app), for the callback from the thread.
        context = contextvars.copy_context()
        # Not run_worker(thread=True): Textual waits for those threads when
        # the app exits, so `q` hung until the request finished (JEF-170).
        self.publish_thread = threading.Thread(
            target=self._publish_in_thread,
            args=(
                snapshot, api_key, site_url, mode, previous_id, loop, context, session_projection, previous
            ),
            name="jst-publish",
            daemon=True,
        )
        self.publish_thread.start()

    def _publish_in_thread(
        self,
        inv: Investigation,
        api_key: str,
        site_url: str,
        mode: str = "new",
        previous_id: Optional[str] = None,
        loop: Optional[asyncio.AbstractEventLoop] = None,
        context: Optional[contextvars.Context] = None,
        session_projection: bool = False,
        previous: Optional[dict] = None,
    ) -> None:
        from ..publish import (
            PublishError,
            QueriesChangedError,
            publish_investigation,
            record_publication,
            update_publication,
        )
        from ..publish_sync import text_of

        url: Optional[str] = None
        error: Optional[str] = None
        try:
            flags = {"include_workspace": False, "include_actions": False} if session_projection else {}
            if mode == "update" and previous_id is not None:
                if session_projection and previous:
                    from ..publish_sync import pull_for_publish

                    pulled = pull_for_publish(inv, previous)
                    if pulled.conflicts:
                        raise PublishError("Web and local text both changed. Reconcile the text or publish a new link.")
                    inv = pulled.investigation
                result = update_publication(
                    inv, previous_id, api_key=api_key, site_url=site_url, **flags
                )
                url = result["url"]
                record_publication(
                    inv.id, result, text=text_of(inv), app_dir=self.app_dir
                )
            else:
                result = publish_investigation(
                    inv, api_key=api_key, site_url=site_url, **flags
                )
                url = result["url"]
                record_publication(
                    inv.id, result, text=text_of(inv), app_dir=self.app_dir
                )
        except QueriesChangedError as exc:
            error = f"{exc} Run :publish again and press p for a new link."
        except PublishError as exc:
            error = str(exc)
        except Exception as exc:  # unexpected; keep the TUI alive
            error = f"Publish failed: {exc}"
        # Kept until the TUI shows it; if the TUI has closed by now,
        # run_investigation_host prints it instead.
        self.publish_outcome = PublishOutcome(url, error, mode == "update")
        if self._quitting or loop is None:
            return
        try:
            # Doesn't wait for the TUI (call_from_thread would, and could
            # block forever while the app is shutting down).
            loop.call_soon_threadsafe(
                self._show_publish_outcome, context=context
            )
        except RuntimeError:
            pass  # the event loop has closed

    def _show_publish_outcome(self) -> None:
        outcome = self.publish_outcome
        if outcome is None or self._quitting:
            return
        self.publish_outcome = None
        self._on_publish_done(
            outcome.url,
            outcome.error,
            outcome.updated,
        )

    async def action_quit(self) -> None:
        """Quit; while publishing, only on a second `q` (JEF-170)."""
        if self._publishing:
            now = time.monotonic()
            armed = self._quit_armed_at
            if armed is None or now - armed > self._QUIT_AGAIN_TIMEOUT:
                self._quit_armed_at = now
                self.notify(
                    "Publishing… press q again to quit anyway. "
                    "The link will be printed in the terminal.",
                    severity="warning",
                    timeout=self._QUIT_AGAIN_TIMEOUT,
                )
                return
        self._quitting = True
        self.exit()

    def _on_publish_done(
        self,
        url: Optional[str],
        error: Optional[str],
        updated: bool = False,
    ) -> None:
        self._publishing = False
        if error is not None:
            # Server messages can echo query names: show them as plain text.
            self.notify(escape(error), severity="error", timeout=10)
            return
        assert url is not None
        title = None
        if self.project and (self.project.title or self.project_id):
            title = self.project.title or self.project_id
        elif self.investigation:
            title = self.investigation.title or self.investigation.id
        self.push_screen(
            PublishedModal(url, updated=updated, title=title)
        )

    def _cmd_annotate(self, parsed: ParsedCommand) -> None:
        qid = parsed.options.get("query_id")
        if qid is None:
            self.edit_investigation_annotations()
        else:
            self.edit_query_annotations(int(qid))

    def _cmd_rename(self, parsed: ParsedCommand) -> None:
        if not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        title = parsed.options.get("title")
        description = parsed.options.get("description")
        if title is None and description is None:
            # Interactive rename → inline edit on the research home.
            self.edit_investigation_description(focus="title")
            return
        self._apply_rename(title=title, notes=description)

    def _cmd_tab(self, parsed: ParsedCommand) -> None:
        """Investigation-tab lifecycle: new / dup / rm / next / prev / left / right."""
        if self._invalid or not self.project_id or not self.active:
            self.notify("No project loaded", severity="error")
            return
        op = str(parsed.options.get("op") or "next")
        if op == "next":
            self._cycle_investigation(1)
            return
        if op == "prev":
            self._cycle_investigation(-1)
            return
        if op == "left":
            self._cmd_tab_move(-1)
            return
        if op == "right":
            self._cmd_tab_move(1)
            return
        if op == "new":
            self._cmd_tab_new(parsed)
            return
        if op == "dup":
            self._cmd_tab_dup(parsed)
            return
        if op == "rm":
            self._cmd_tab_rm(force=bool(parsed.options.get("force")))
            return
        self.notify(f"Unknown tab op {op!r}", severity="error")

    def _cmd_tab_move(self, delta: int) -> None:
        assert self.project_id is not None and self.active is not None
        try:
            project = move_investigation(
                self.project_id,
                self.active.investigation,
                delta=delta,
                app_dir=self.app_dir,
            )
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self.project = project
        self._refresh_inv_titles()
        for screen in self.screen_stack:
            refresh = getattr(screen, "refresh_footer", None)
            if callable(refresh):
                refresh()
        self.notify("Tab order updated", timeout=2)

    def _cmd_tab_new(self, parsed: ParsedCommand) -> None:
        assert self.project_id is not None
        title = parsed.options.get("title")
        inv_id = parsed.options.get("investigation_id")
        self._persist_workspace_if_dirty()
        try:
            inv = create_investigation(
                inv_id,
                title=title,
                project_id=self.project_id,
                activate=True,
                app_dir=self.app_dir,
            )
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self._nav_dest = None
        self._reload_everything(force_screen=True)
        self.notify(f"Created tab {inv.title or inv.id}")

    def _cmd_tab_dup(self, parsed: ParsedCommand) -> None:
        assert self.project_id is not None and self.active is not None
        title = parsed.options.get("title")
        inv_id = parsed.options.get("investigation_id")
        self._persist_workspace_if_dirty()
        try:
            inv = duplicate_investigation(
                self.project_id,
                self.active.investigation,
                investigation_id=inv_id,
                title=title,
                app_dir=self.app_dir,
            )
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self._switch_investigation(inv.id, ROOT_ACTION_ID)
        self.notify(f"Duplicated → {inv.title or inv.id}")

    def _cmd_tab_rm(self, *, force: bool) -> None:
        # Closes are immediate — ``force`` kept for command-parser compat.
        del force
        self.close_investigation_tab()

    def _apply_rename(
        self, *, title: Optional[str], notes: Optional[str]
    ) -> None:
        if self._session_runtime:
            request = {"title": title} if title is not None else {}
            if notes is not None:
                request["description"] = notes
            if request:
                self._submit_session_edit("session.rename", request)
            return
        if not self.investigation:
            return
        self._suppress_poll = True
        try:
            try:
                update_investigation(
                    self.investigation,
                    title=title,
                    notes=notes,
                    app_dir=self.app_dir,
                )
            except InvestigationError as exc:
                self.notify(str(exc), severity="error")
                return
            try:
                self._inv_mtime = self._inv_file().stat().st_mtime
            except OSError:
                pass
        finally:
            self._suppress_poll = False
        self._refresh_inv_titles()
        self.refresh_shell_chrome()
        for screen in self.screen_stack:
            if isinstance(screen, HomeScreen):
                screen.refresh_live()
        bits = []
        if title is not None:
            bits.append(f"title {title!r}")
        if notes is not None:
            bits.append(
                "description updated" if notes.strip() else "description cleared"
            )
        # Refresh research-home chrome if we're sitting on it.
        refresh = getattr(self.screen, "refresh_home", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:  # noqa: BLE001
                pass
        self.notify("Renamed: " + ", ".join(bits) if bits else "Saved")

    def edit_investigation_description(self, *, focus: str = "title") -> None:
        """Rename via the shell header; description still edits on research home."""
        if not self.investigation or not self.active:
            self.notify("No investigation loaded", severity="error")
            return
        if focus not in ("title", "description"):
            focus = "title"
        if focus == "title":
            try:
                from .shell import ProjectHeader

                header = self.screen.query_one("#shell-header", ProjectHeader)
                header.begin_edit()
                return
            except Exception:  # noqa: BLE001
                pass
        begin = getattr(self.screen, "begin_inline_edit", None)
        if callable(begin):
            begin(focus=focus)
            return
        # Navigate to research home, then start inline edit on mount.
        self._pending_inline_edit = focus
        self._nav_dest = None
        self._nav_return = None
        self._pop_transient_overlays()
        while len(self.screen_stack) > 2:
            self.pop_screen()
        if self.active.action != ROOT_ACTION_ID:
            self._activate_action(ROOT_ACTION_ID)
        else:
            self._show_front(reset=True)
            self.call_later(self._consume_pending_inline_edit)

    def _consume_pending_inline_edit(self) -> None:
        focus = getattr(self, "_pending_inline_edit", None)
        if focus not in ("title", "description"):
            return
        self._pending_inline_edit = None
        begin = getattr(self.screen, "begin_inline_edit", None)
        if callable(begin):
            begin(focus=focus)

    def open_query_context_menu(self, query_id: int, *, label: str = "") -> None:
        """Sidebar ··· — rename or delete (Shift+X still deletes immediately)."""
        if not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        try:
            query = self.investigation.get_query(query_id)
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        from .naming import suggest_query_name

        display = (
            label
            or query.name
            or suggest_query_name(
                query.metric, query.entity, labels=self.labels
            )
        )
        self.push_screen(
            QueryContextMenu(query_id=int(query_id), label=display),
            lambda result, qid=int(query_id): self._on_query_context_menu(
                qid, result
            ),
        )

    def _on_query_context_menu(
        self, query_id: int, result: str | None
    ) -> None:
        if result == "rename":
            self.edit_query_name(query_id)
        elif result == "delete":
            delete = getattr(self, "delete_query", None)
            if callable(delete):
                delete(query_id, confirmed=True)

    def edit_query_name(self, query_id: int) -> None:
        """Open a modal to rename a saved query."""
        if not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        try:
            query = self.investigation.get_query(query_id)
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        from .naming import suggest_query_name

        current = query.name or suggest_query_name(
            query.metric, query.entity, labels=self.labels
        )
        self.push_screen(
            QueryRenameModal(
                title=f"RENAME QUERY · Q{query.id}",
                name=current,
            ),
            lambda result, qid=query_id: self._on_query_rename_submitted(
                qid, result
            ),
        )

    def _on_query_rename_submitted(
        self, query_id: int, result: str | None
    ) -> None:
        if result is None or not self.investigation or not self.active:
            return
        if self._session_runtime:
            self._submit_session_edit("query.patch", {"query_id": query_id, "name": result})
            return
        self._suppress_poll = True
        try:
            try:
                from ..ops.query_ops import patch_query_op

                patch_query_op(
                    int(query_id),
                    name=result,
                    project=self.project_id,
                    investigation=self.active.investigation,
                    app_dir=self.app_dir,
                )
                self.resync_from_disk()
            except Exception as exc:  # noqa: BLE001
                self.notify(str(exc), severity="error")
                return
            try:
                self._inv_mtime = self._inv_file().stat().st_mtime
            except OSError:
                pass
        finally:
            self._suppress_poll = False
        self.refresh_shell_chrome()
        paint = getattr(self.screen, "_paint_compose", None)
        if callable(paint):
            try:
                paint()
            except Exception:  # noqa: BLE001
                pass
        label = result.strip() or f"Q{query_id}"
        self.notify(f"Query renamed to {label}")

    def edit_investigation_annotations(self) -> None:
        """Open the annotation editor for the investigation."""
        if not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        self.push_screen(
            AnnotationModal(
                title="INVESTIGATION ANNOTATIONS",
                text=self.investigation.annotations or "",
            ),
            self._on_investigation_annotations_submitted,
        )

    def _on_investigation_annotations_submitted(self, result: str | None) -> None:
        if result is None or not self.investigation:
            return
        self._suppress_poll = True
        try:
            update_investigation(
                self.investigation,
                annotations=result,
                app_dir=self.app_dir,
            )
            try:
                self._inv_mtime = self._inv_file().stat().st_mtime
            except OSError:
                pass
        finally:
            self._suppress_poll = False
        self._refresh_annotation_surfaces()
        cleared = not result.strip()
        self.notify(
            "Investigation annotations cleared"
            if cleared
            else "Investigation annotations saved"
        )

    def edit_query_annotations(
        self,
        query_id: int,
        *,
        series_choices: Sequence[str] | None = None,
    ) -> None:
        """Open the query view and start an inline remark draft."""
        del series_choices  # Inline form cites the live chart cross-section.
        if not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        try:
            self.investigation.get_query(query_id)
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self.open_query_view(int(query_id))

        def _start() -> None:
            screen = self.screen
            begin = getattr(screen, "begin_add_remark", None)
            if callable(begin):
                begin()

        self.call_later(_start)

    def _refresh_annotation_surfaces(self) -> None:
        """Repaint Home / query browsers after annotation edits."""
        for screen in self.screen_stack:
            if isinstance(screen, HomeScreen):
                screen.refresh_live()
            refresh = getattr(screen, "refresh_annotations", None)
            if callable(refresh):
                refresh()
            home = getattr(screen, "refresh_home", None)
            if callable(home):
                try:
                    home()
                except Exception:  # noqa: BLE001
                    pass

    def action_major_data(self) -> None:
        self.switch_major_tab("data")

    def action_major_research(self) -> None:
        self.switch_major_tab("research")

    def action_major_history(self) -> None:
        self.switch_major_tab("history")

    def action_open_assistant(self) -> None:
        from ..debug_log import debug_log

        debug_log(
            "action_open_assistant",
            app_dir=self.app_dir,
            screen=type(self.screen).__name__,
        )
        self.open_assistant()

    def switch_major_tab(self, major: str) -> None:
        if major not in ("data", "research", "history"):
            return
        self.shell_tabs.major = major
        if major == "history":
            self._route = None
            self._route_back.clear()
            self._show_history_screen()
        else:
            if major == "data":
                self.shell_tabs.ensure_data_hub()
            else:
                self.shell_tabs.ensure_research_overview()
                self._sync_research_note_tabs()
            self._activate_minor_tab(self.shell_tabs.active_id(major))
        self.refresh_shell_chrome()

    def select_minor_tab_digit(self, digit: int) -> bool:
        """Digits 1–9 select a minor tab under the active major tab."""
        if self.shell_tabs.major == "history":
            return False
        index = 10 if digit == 0 else digit
        if index < 1 or index > 9:
            return False
        tab = self.shell_tabs.select_minor_index(index)
        if tab is None:
            self.notify(f"No tab {index}", severity="warning")
            return True
        self._activate_minor_tab(tab.id)
        self.refresh_shell_chrome()
        return True

    def select_minor_tab(self, tab_id: str) -> None:
        if not self.shell_tabs.select_minor(tab_id):
            return
        self._activate_minor_tab(tab_id)
        self.refresh_shell_chrome()

    def close_minor_tab(self, tab_id: str) -> None:
        nxt = self.shell_tabs.close_minor(tab_id)
        if nxt:
            self._activate_minor_tab(nxt)
        self.refresh_shell_chrome()

    def action_prev_minor_tab(self) -> None:
        self._nudge_minor_tab(-1)

    def action_next_minor_tab(self) -> None:
        self._nudge_minor_tab(1)

    def _nudge_minor_tab(self, delta: int) -> None:
        tabs = self.shell_tabs.list_minors()
        if len(tabs) < 2:
            return
        active = self.shell_tabs.active_id()
        ids = [t.id for t in tabs]
        try:
            idx = ids.index(active) if active else 0
        except ValueError:
            idx = 0
        nxt = ids[(idx + delta) % len(ids)]
        self.select_minor_tab(nxt)

    def action_new_minor_tab(self) -> None:
        if self.shell_tabs.major == "data":
            self.open_data_new_tab()
        elif self.shell_tabs.major == "research":
            self.action_new_query()

    def open_research_table_tab(
        self, *, kind: str | None = None, query_id: int | None = None,
        config_id: str | None = None, config=None, note_id: str | None = None,
    ) -> None:
        from ..ops.session_commands import table_config
        from .shell import MinorTab

        query = self.analytical_query_for_table(query_id)
        if query is None:
            self.notify("Choose a query in Research first", severity="warning")
            return
        self.shell_tabs.ensure_research_overview()
        self._sync_research_note_tabs()
        self.shell_tabs.major = "research"
        tab_id = f"note:{note_id}" if note_id else f"table:q:{query_id}"
        tab = self.shell_tabs.get(tab_id, major="research")
        if config is None:
            config = self.analytical_config_for_table(config_id)
        if config is None and tab:
            config = self._table_config_from_payload(tab.payload)
        if config is None:
            config = table_config(query, kind=kind)
        elif kind and kind != config.kind:
            from dataclasses import replace

            config = replace(config, kind=kind, value_column=None,
                             metric=[] if kind == "time_series" and len(config.metric) > 1 else config.metric,
                             entity=[] if kind == "multi_metric" and len(config.entity) > 1 else config.entity)
        title = query.name or f"Query {query_id}"
        session = self._load_active_session()
        if session and note_id and note_id in session.notes:
            title = session.notes[note_id].title or f"{title} · saved view"
        payload = {"query_id": query_id, "config": config, "note_id": note_id}
        stored = self.shell_tabs.add_minor(
            MinorTab(tab_id, title, "table", payload=payload), major="research", activate=True,
        )
        stored.label = title
        stored.payload = payload
        self._activate_minor_tab(tab_id)
        self.refresh_shell_chrome()

    def remember_research_table_config(self, config) -> None:
        tab = self.shell_tabs.get(self.shell_tabs.active_id() or "")
        if tab and tab.kind == "table" and tab.payload.get("query_id") == config.query_id:
            tab.payload["config"] = config

    def evaluate_research_table(self, config, *, should_cancel=None):
        # Called by the Table worker; do not touch Textual widgets here.
        from ..ops.session_commands import execute

        result = execute(
            "table.evaluate", {"query_id": config.query_id, "view": config.to_dict()},
            session_id=self._session_id(), client=self.client, actor="tui", app_dir=self.app_dir,
            should_cancel=should_cancel,
        )
        if result.status == "error":
            raise InvestigationError(result.error or "Could not evaluate table")
        return result.data

    def save_current_view_as_note(self, config=None, *, actor="tui"):
        tab = self.shell_tabs.get(self.shell_tabs.active_id() or "")
        if config is None and tab and tab.kind == "table":
            config = tab.payload.get("config")
        if config is None:
            self.notify("Open a Research table to save its view", severity="warning")
            return None
        return self._submit_session_edit("note.add", {"view": config.to_dict()}, actor=actor)

    def switch_research_table_kind(
        self, kind: str, *, query_id: int | None = None, config_id: str | None = None,
    ) -> None:
        tab = self.shell_tabs.get(self.shell_tabs.active_id() or "")
        note_id = tab.payload.get("note_id") if tab and tab.kind == "table" else None
        self.open_research_table_tab(
            kind=kind, query_id=query_id or self._active_query_id(),
            config_id=config_id, note_id=note_id,
        )

    def analytical_config_for_table(self, config_id: str | None):
        """Return Session AnalyticalConfig for the Research table (or None)."""
        session = self._load_active_session()
        if session is None or not config_id:
            return None
        return session.analytical_configs.get(config_id)

    def analytical_query_for_table(self, query_id: int | None):
        """Return the named Query bound to an analytical config."""
        if query_id is None:
            return None
        session = self._load_active_session()
        if session is not None and query_id in session.queries:
            return session.queries[query_id]
        if self.investigation is not None and query_id in self.investigation.queries:
            return self.investigation.queries[query_id]
        return None

    def open_research_query_tab(self) -> None:
        if self.investigation and self.investigation.queries:
            self.switch_major_tab("research")
            self.action_go_home()
            self.notify("Choose a query from the Research rail")
        else:
            self.action_new_query()

    def open_data_new_tab(self, *, kind: str | None = None) -> None:
        """Open Data resource search via universal ``/`` search.

        Inspecting a hit opens it as a Data minor tab (entity/metric/release).
        """
        resource = kind if kind in {"entity", "metric", "release", "all"} else "all"
        self._open_universal_search_for_data(resource=resource)

    def _open_universal_search_for_data(self, *, resource: str = "all") -> None:
        self._open_universal_search(context="data", resource=resource)

    def _open_data_resource(
        self,
        kind: str,
        resource_id: str,
        label: str,
        *,
        pane: str | None = None,
    ) -> None:
        from .shell import MinorTab

        tab_id = f"{kind}:{resource_id}"
        existing = self.shell_tabs.get(tab_id, major="data")
        payload = {"id": resource_id}
        if pane:
            payload["pane"] = pane
        elif existing is not None and existing.payload.get("pane"):
            payload["pane"] = existing.payload.get("pane")
        elif kind == "entity":
            payload["pane"] = "metrics"
        elif kind == "metric":
            payload["pane"] = "definition"
        tab = MinorTab(
            id=tab_id,
            label=(label or resource_id)[:28],
            kind=kind,
            payload=payload,
        )
        try:
            opened = self.shell_tabs.add_minor(tab, major="data", activate=True)
        except ValueError as exc:
            self.notify(str(exc), severity="warning")
            return
        if pane:
            opened.payload["pane"] = pane
        elif "pane" not in opened.payload:
            opened.payload["pane"] = payload.get("pane")
        if label:
            opened.label = (label or resource_id)[:28]
        self.shell_tabs.major = "data"
        if label:
            remember = getattr(self, "remember_label", None)
            if callable(remember):
                remember(resource_id, label)
            else:
                self.labels[resource_id] = label
        self._record_resource_inspect(kind, resource_id)
        self._activate_minor_tab(tab_id)
        self.refresh_shell_chrome()

    def open_catalog_tile(
        self,
        *,
        kind: str,
        resource_id: str,
        label: str,
    ) -> None:
        """Open a catalog tile on the matching Data resource page."""
        if kind in {"entity", "metric"}:
            self._open_data_resource(
                kind, resource_id, label, pane="observations"
            )
            return
        self.open_latest_observations(
            kind=kind, resource_id=resource_id, label=label
        )

    def _show_data_resource_view(
        self, kind: str, resource_id: str, label: str
    ) -> None:
        from .model import focus_replace_context

        parent = getattr(self, "input_context", None)
        if kind == "entity":
            ctx = focus_replace_context(parent, entity=[resource_id])
        elif kind == "metric":
            ctx = focus_replace_context(parent, metric=[resource_id])
        elif kind == "release":
            ctx = focus_replace_context(parent, release=[resource_id])
        elif kind == "series":
            ctx = focus_replace_context(parent, series=[resource_id])
        else:
            ctx = None
        args: dict | None
        if kind == "series":
            args = {"series_id": resource_id}
        else:
            tab = self.shell_tabs.get(f"{kind}:{resource_id}", major="data")
            pane = (tab.payload or {}).get("pane") if tab is not None else None
            args = {"pane": pane} if pane else None
        self.open_child_view(
            kind,
            context=ctx,
            args=args,
            description=label or resource_id,
            record_history=False,
        )

    def _activate_minor_tab(self, tab_id: str | None) -> None:
        if not tab_id:
            return
        tab = self.shell_tabs.get(tab_id)
        if tab is None:
            return
        self._route = None
        self._route_back.clear()
        if tab.kind == "hub":
            self._show_data_hub()
            return
        if tab.kind == "overview":
            self.action_go_home()
            return
        if tab.kind == "table":
            config = self._table_config_from_payload(tab.payload)
            if config is None or self.analytical_query_for_table(config.query_id) is None:
                if self.shell_tabs.major == "data":
                    self.select_minor_tab("data-hub")
                else:
                    self.action_go_home()
                return
            tab.payload["config"] = config
            self.open_child_view("table", args={"config": config, "query_id": config.query_id},
                                 description=tab.label)
            if self._session_runtime:
                self._route_back.clear()
            return
        if tab.kind == "notes":
            self._show_notes_screen()
            return
        if tab.kind == "note":
            # Individual note chips land on the Notes list (edit via Enter).
            self._show_notes_screen()
            return
        if tab.kind == "query":
            # Legacy chart-workbench tabs — reopen as analytical Research.
            qid = tab.payload.get("query_id")
            if qid is not None:
                self.open_query_view(int(qid))
            return
        if tab.kind == "observations":
            self._show_latest_observations(tab)
            if self._session_runtime:
                self._route_back.clear()
            return
        if tab.kind in {"entity", "metric", "release", "series"}:
            rid = str(tab.payload.get("id") or "")
            if rid:
                self._show_data_resource_view(tab.kind, rid, tab.label)
                if self._session_runtime:
                    self._route_back.clear()
            return
        if tab.kind == "action":
            aid = tab.payload.get("action_id")
            if aid is not None and self.investigation:
                try:
                    self._activate_action(int(aid))
                except Exception:  # noqa: BLE001
                    pass

    def open_latest_observations(
        self,
        *,
        kind: str,
        resource_id: str,
        label: str,
        placeholder_rows=None,
    ) -> None:
        """Open the latest-observations table for one catalog tile."""
        from .shell import MinorTab

        tab_id = f"obs:{kind}:{resource_id}"
        tab = MinorTab(
            id=tab_id,
            label=(label or "Observations")[:28],
            kind="observations",
            payload={
                "kind": kind,
                "id": resource_id,
                "rows": placeholder_rows,
            },
        )
        try:
            self.shell_tabs.add_minor(tab, major="data", activate=True)
        except ValueError as exc:
            self.notify(str(exc), severity="warning")
            return
        self.shell_tabs.major = "data"
        self._record_resource_inspect(kind, resource_id)
        self._activate_minor_tab(tab_id)
        self.refresh_shell_chrome()

    def _show_latest_observations(self, tab) -> None:
        from .latest_observations import LatestObservationsScreen

        self._pop_transient_overlays()
        while len(self.screen_stack) > 2:
            self.pop_screen()
        payload = tab.payload or {}
        screen = LatestObservationsScreen(
            self.client,
            kind=str(payload.get("kind") or "release"),
            resource_id=str(payload.get("id") or ""),
            label=tab.label,
            placeholder_rows=payload.get("rows"),
        )
        if len(self.screen_stack) <= 1:
            self.push_screen(screen)
        else:
            self.switch_screen(screen)
        self.call_later(self.refresh_shell_chrome)

    def _show_data_hub(self) -> None:
        from .data_hub import DataHubScreen

        self._pop_transient_overlays()
        while len(self.screen_stack) > 2:
            self.pop_screen()
        screen = DataHubScreen()
        if len(self.screen_stack) <= 1:
            self.push_screen(screen)
        else:
            self.switch_screen(screen)
        self.call_later(self.refresh_shell_chrome)

    def _show_history_screen(self) -> None:
        from .history_screen import HistoryScreen

        self._pop_transient_overlays()
        while len(self.screen_stack) > 2:
            self.pop_screen()
        screen = HistoryScreen(
            project_id=self.project_id
            or (
                getattr(self.active, "session", None) if self.active else None
            ),
            investigation_id=(
                self.active.investigation if self.active else None
            ),
            app_dir=self.app_dir,
        )
        if len(self.screen_stack) <= 1:
            self.push_screen(screen)
        else:
            self.switch_screen(screen)
        self.call_later(self.refresh_shell_chrome)







    def _inspect_resource_id(
        self,
        kind: str,
        context: Optional[ResearchContext],
        args: Optional[dict],
    ) -> str | None:
        if kind not in {"entity", "metric", "release"}:
            return None
        values = list(getattr(context, kind, None) or []) if context is not None else []
        if values:
            return str(values[0])
        if args and args.get("id"):
            return str(args["id"])
        return None

    def _record_resource_inspect(self, kind: str, resource_id: str) -> None:
        """Log a Data inspection so it appears on the History tab."""
        ops = {
            "entity": ("metadata.entity", "entity_id"),
            "metric": ("metadata.metric", "metric_id"),
            "release": ("metadata.release", "release_id"),
        }
        spec = ops.get(kind)
        session_id = self._session_id()
        if spec is None or not resource_id or not session_id:
            return
        name, key = spec
        client = self.client
        app_dir = self.app_dir

        def work() -> None:
            from ..ops.session_commands import execute

            try:
                execute(
                    name,
                    {key: resource_id},
                    session_id=session_id,
                    client=client,
                    actor="tui",
                    app_dir=app_dir,
                )
            except Exception:  # noqa: BLE001 — inspection UI should still open
                return

            def refresh() -> None:
                if self.shell_tabs.major == "history":
                    self._show_history_screen()

            try:
                self.call_from_thread(refresh)
            except Exception:  # noqa: BLE001
                return

        threading.Thread(target=work, daemon=True).start()

    def _session_id(self) -> str | None:
        if self.active and getattr(self.active, "session", None):
            return self.active.session
        if self.active:
            from .session_store import find_session_for_investigation, session_exists

            if session_exists(self.active.investigation, app_dir=self.app_dir):
                return self.active.investigation
            return find_session_for_investigation(
                self.active.investigation, app_dir=self.app_dir
            )
        return None

    def _load_active_session(self):
        return self._session_snapshot

    def _run_session_command(self, name, inputs, *, actor="tui", session_id=None):
        from ..ops.result import OperationError
        from ..ops.session_commands import COMMANDS, execute

        if name == "session.undo" and "revision" not in inputs and self._session_revision:
            inputs = {**inputs, "revision": self._session_revision}
        result = execute(name, inputs, session_id=session_id or self._session_id(),
                         app_dir=self.app_dir, client=self.client, actor=actor)
        if result.status == "error":
            raise OperationError(result.error or f"{name} failed")
        if COMMANDS[name].writes and name not in {"session.create", "session.clone"}:
            self.resync_from_disk()
        if result.audit_warning:
            self.notify(result.audit_warning, severity="warning")
        return result

    def _submit_session_edit(self, name, inputs, *, actor="tui"):
        try:
            result = self._run_session_command(name, inputs, actor=actor)
        except (ValueError, InvestigationError, OSError) as exc:
            self.notify(str(exc), severity="error")
            return None
        self.notify(self._session_result_message(name, result.data))
        return result.data

    @staticmethod
    def _session_result_message(name, data):
        if isinstance(data, dict):
            for key, label in (("note_id", "Note"), ("query_id", "Query"), ("session_id", "Session")):
                if key in data:
                    return f"{label} {data[key]} · {name.split('.')[-1]}"
        if isinstance(data, list):
            return f"{name} · {len(data)} results"
        return f"{name} complete"

    def _sync_research_note_tabs(self) -> None:
        from .shell import MinorTab

        self.shell_tabs.add_minor(MinorTab("research-notes", "Notes", "notes"), major="research", activate=False)

    def _table_config_from_payload(self, payload: dict | None):
        from .analytical import AnalyticalConfig

        config = (payload or {}).get("config")
        if isinstance(config, AnalyticalConfig):
            return config
        if isinstance(config, dict):
            try:
                return AnalyticalConfig.from_dict(config)
            except Exception:  # noqa: BLE001
                return None
        return None

    def _show_notes_screen(self) -> None:
        from .notes_screen import NotesScreen

        session = self._load_active_session()
        notes = list(session.notes.values()) if session else []
        notes.sort(key=lambda n: n.id)
        self._pop_transient_overlays()
        while len(self.screen_stack) > 2:
            self.pop_screen()
        screen = NotesScreen(notes, queries=session.queries if session else None)
        if len(self.screen_stack) <= 1:
            self.push_screen(screen)
        else:
            self.switch_screen(screen)
        self.call_later(self.refresh_shell_chrome)



    def create_session_note(self) -> None:
        from .notes_screen import NoteEditModal

        def done(note):
            if note is not None and self._submit_session_edit("note.add", self._note_form_data(note)):
                self.shell_tabs.major = "research"
                self.select_minor_tab("research-notes")

        self.push_screen(NoteEditModal(), done)

    @staticmethod
    def _note_form_data(note):
        return {"title": note.title, "text": note.text, "series": list(note.series),
                "from": note.from_, "to": note.to}

    def edit_session_note(self, note_id: str) -> None:
        from .notes_screen import NoteEditModal

        session = self._load_active_session()
        if session is None or note_id not in session.notes:
            self.notify(f"Unknown Note {note_id!r}", severity="warning")
            return

        def done(note):
            if note is not None:
                self._submit_session_edit("note.edit", {"note_id": note_id, **self._note_form_data(note)})

        self.push_screen(NoteEditModal(session.notes[note_id]), done)

    def open_sidebar_note(self, note_id: str) -> None:
        session = self._load_active_session()
        note = session.notes.get(note_id) if session else None
        if note is None:
            self.notify(f"Unknown Note {note_id!r}", severity="warning")
            return
        if session.note_view(note) is not None:
            self.open_note_analytical_pin(note_id)
            return
        self.edit_session_note(note_id)

    def open_note_context_menu(self, note_id: str, *, label: str = "") -> None:
        session = self._load_active_session()
        note = session.notes.get(note_id) if session else None
        if note is None:
            self.notify(f"Unknown Note {note_id!r}", severity="warning")
            return
        self.push_screen(
            NoteContextMenu(note_id=note_id, label=label or note.title or note_id),
            lambda result, nid=note_id: self._on_note_context_menu(nid, result),
        )

    def _on_note_context_menu(self, note_id: str, result: str | None) -> None:
        if result == "edit":
            self.edit_session_note(note_id)
        elif result == "delete":
            self.delete_session_note(note_id)

    def delete_session_note(self, note_id: str) -> None:
        self._submit_session_edit("note.remove", {"note_id": note_id})

    def open_note_analytical_pin(self, note_id: str) -> None:
        session = self._load_active_session()
        note = session.notes.get(note_id) if session else None
        config = session.note_view(note) if note is not None else None
        if config is None:
            self.notify("This Note has no view", severity="warning")
            return
        self.open_research_table_tab(query_id=config.query_id, config=config, note_id=note_id)

    def undo_last_session_change(self) -> None:
        if self._submit_session_edit("session.undo", {}) and self.shell_tabs.major == "history":
            self._show_history_screen()

    def _assistant_is_open(self) -> bool:
        from .assistant_screen import AssistantPanel

        screen = self.screen
        opener = getattr(screen, "query_one", None)
        if not callable(opener):
            return False
        try:
            panel = screen.query_one("#assistant-panel", AssistantPanel)
        except Exception:  # noqa: BLE001
            return False
        return bool(panel.is_open)

    def _close_assistant_panel(self) -> None:
        closer = getattr(self.screen, "cancel_assistant", None)
        if callable(closer):
            closer()

    def open_assistant(self) -> None:
        """Open the footer assistant bar (``:`` / Shift+A).

        Do not assign ``self._context`` on Textual widgets — MessagePump owns
        ``_context()``.
        """
        from ..debug_log import debug_exception, debug_log
        from ..ops.runner import reset_default_actor, set_default_actor

        debug_log(
            "open_assistant enter",
            app_dir=self.app_dir,
            screen=type(self.screen).__name__,
        )
        if self._invalid:
            return
        if isinstance(self.screen, CommandPalette):
            self.screen.dismiss("__cycle_assistant__")
            return
        if self._assistant_is_open():
            debug_log("open_assistant already open", app_dir=self.app_dir)
            try:
                from .assistant_screen import AssistantPanel

                self.screen.query_one("#assistant-panel", AssistantPanel).query_one(
                    "#asst-input"
                ).focus()
            except Exception:  # noqa: BLE001
                pass
            return

        open_panel = getattr(self.screen, "open_assistant_panel", None)
        if not callable(open_panel):
            self.notify(
                "Assistant needs a research screen (footer chrome).",
                severity="warning",
            )
            return

        session = self._load_active_session()
        context = {
            "session_id": self._session_id(),
            "major": self.shell_tabs.major,
            "active_query_id": self._active_query_id(),
            "queries": {qid: q.name for qid, q in session.queries.items()} if session else {},
            "notes": {nid: n.title for nid, n in session.notes.items()} if session else {},
        }

        def _dispatch(op: dict) -> str:
            token = set_default_actor("assistant")
            try:
                return self._dispatch_assistant_op(op)
            finally:
                reset_default_actor(token)

        def _propose(text, on_progress, should_cancel, reject=None):
            import re

            from .assistant_propose import propose_from_utterance
            from .local_llm import stream_json_op

            if re.match(r"(?i)^\s*(?:list|create|rename|delete|remove|edit|open|inspect|rerun|undo|save|add|move|evaluate|run)\b", text):
                op = stream_json_op(text, context=context, app_dir=self.app_dir,
                                    should_cancel=should_cancel, auto_setup=False)
                if op.get("op") not in {"clarify", "unavailable"}:
                    return op
                if not re.match(r"(?i)^\s*(?:open|run|evaluate|create)\b", text):
                    return op
            return propose_from_utterance(
                text,
                client=self.client,
                app_dir=self.app_dir,
                on_progress=on_progress,
                should_cancel=should_cancel,
                reject=reject,
            )

        open_panel(
            context=context,
            dispatch=_dispatch,
            propose=_propose,
            app_dir=self.app_dir,
        )
        debug_log("open_assistant panel opened", app_dir=self.app_dir)

    def on_assistant_panel_closed(self, event) -> None:  # noqa: ANN001
        refresh = getattr(self.screen, "refresh_assistant_chrome", None)
        if callable(refresh):
            refresh()

    def on_assistant_panel_cycle_palette(self, event) -> None:  # noqa: ANN001
        refresh = getattr(self.screen, "refresh_assistant_chrome", None)
        if callable(refresh):
            refresh()
        self.call_later(self._open_command_palette)

    def _dispatch_assistant_op(self, op: dict) -> str:
        from ..ops.result import OperationError
        from ..ops.session_commands import COMMANDS

        name = op.get("op")
        inputs = {key: value for key, value in op.items() if key != "op"}
        if name == "publish.preview" and self._session_runtime:
            self.call_later(self._cmd_publish)
            return "Review the publication and confirm to send it."
        if name == "save.view":
            result = self.save_current_view_as_note(actor="assistant")
            if not result:
                raise OperationError("Open a Research table before saving its view.")
            return f"Saved Note {result['note_id']}"
        if name == "query.add_resource":
            name = "query.patch"
            inputs = {"query_id": op.get("query_id") or self._active_query_id(), **{
                f"add_{kind}": op[kind] for kind in ("metric", "entity", "series") if op.get(kind)
            }}
        if name == "research.open_table":
            qid = op.get("query_id") or self._active_query_id()
            if self.analytical_query_for_table(qid) is None:
                raise OperationError("Choose a query first.")
            self.open_research_table_tab(kind=op.get("kind"), query_id=qid)
            return f"Opened query {qid}"
        if name == "query.propose":
            return self._accept_query_propose(op)
        if name == "release.propose":
            return self._accept_release_propose(op)
        if name not in COMMANDS:
            raise OperationError(f"Unsupported assistant operation {name!r}.")
        if not COMMANDS[name].writes:
            self._show_session_result(name, inputs, actor="assistant")
            return f"Running {name}…"
        result = self._run_session_command(name, inputs, actor="assistant")
        if result.data and name == "query.add":
            self.call_later(self.open_query_view, result.data["query_id"])
        return self._session_result_message(name, result.data)

    def _accept_query_propose(self, op: dict) -> str:
        from ..ops.result import OperationError
        from .naming import suggest_query_name

        metrics = [str(m) for m in (op.get("metric") or []) if m]
        entities = [str(e) for e in (op.get("entity") or []) if e]
        if not metrics or not entities:
            raise OperationError("Proposal missing metric/entity ids.")
        labels = op.get("labels") if isinstance(op.get("labels"), dict) else {}
        for rid, lab in labels.items():
            if rid and lab:
                self.remember_label(str(rid), str(lab))
        session = self._session_snapshot
        title = (op.get("title") or "").strip() or suggest_query_name(
            metrics, entities, labels=self.labels,
            existing_names=[query.name or "" for query in session.queries.values()] if session else [],
        )
        result = self._run_session_command("query.add", {
            "name": title, "metric": metrics, "entity": entities, "tail": 24,
        }, actor="assistant")
        qid = result.data["query_id"]
        self.open_query_view(qid)
        return f"Opened query {qid} ({len(metrics)} metrics × {len(entities)} entities)"

    def _accept_release_propose(self, op: dict) -> str:
        from ..ops.result import OperationError

        rid = str(op.get("release_id") or "").strip()
        if not rid:
            raise OperationError("Proposal missing release_id.")
        label = str(op.get("label") or op.get("title") or rid)
        self.remember_label(rid, label)
        self._open_data_resource("release", rid, label)
        return f"Opened release {label}"

    def open_history_event(self, event_id: str) -> None:
        if self._session_runtime:
            self._show_session_result("history.inspect", {"event_id": str(event_id)})
        else:
            from ..ops.discovery import inspect_event
            from .artifact_modal import ArtifactModal

            result = inspect_event(str(event_id), app_dir=self.app_dir)
            if result.status == "error":
                self.notify(result.error or "Could not inspect event", severity="error")
            else:
                self.push_screen(ArtifactModal(result.data))

    def rerun_history_event(self, event_id: str) -> None:
        self._show_session_result("history.rerun", {"event_id": str(event_id)})

    def list_history_events(self, *, actor=None, object_kind=None, limit=60, offset=0):
        from ..ops.session_commands import execute

        return execute("history.list", {"actor": actor, "object_kind": object_kind,
                                        "limit": limit, "offset": offset},
                       session_id=self._session_id(), app_dir=self.app_dir).data

    def action_show_activity(self) -> None:
        if self._session_runtime:
            self.switch_major_tab("history")
            return
        """Legacy Shift+L drawer — now routes to the History major tab."""
        self.switch_major_tab("history")

    def _open_workspace_drawer(self) -> None:
        """The old drawer survives only for guided legacy tutorials."""
        if self.coach is not None:
            self.push_screen(WorkspaceDrawer(self.workspace, labels=self.labels))

    def _open_search_drawer(self, resource_type: str, query: str) -> None:
        self.push_screen(
            SearchDrawer(
                self.client,
                self.workspace,
                resource_type=resource_type,  # type: ignore[arg-type]
                query=query,
            )
        )

    def _cmd_add(self, parsed: ParsedCommand) -> None:
        if not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        action_type = parsed.args[0]
        self._suppress_poll = True
        try:
            try:
                action = add_action(
                    self.investigation,
                    action_type,
                    parent_id=parsed.options.get("parent"),
                    args=parsed.options.get("args") or {},
                    activate=bool(parsed.options.get("activate", True)),
                    app_dir=self.app_dir,
                )
            except InvestigationError as exc:
                self.notify(str(exc), severity="error")
                return
            self._order = self.investigation.bfs_order()
            self.active = load_active(app_dir=self.app_dir)
            try:
                self._inv_mtime = self._inv_file().stat().st_mtime
                self._active_mtime = self._active_file().stat().st_mtime
                self._own_active_mtime = self._active_mtime
            except OSError:
                pass
            self.notify(
                f"Added action {action.id} ({action.type})"
                + (" — activated" if parsed.options.get("activate", True) else "")
            )
            if parsed.options.get("activate", True):
                self._leave_destination_for_action()
                self._show_current_action(reset=True)
        finally:
            self._suppress_poll = False

    def _cmd_rm(self, parsed: ParsedCommand, *, force: bool) -> None:
        if not self.investigation:
            self.notify("No investigation loaded", severity="error")
            return
        action_id = int(parsed.options["action_id"])
        try:
            removed = remove_action(
                self.investigation,
                action_id,
                force=force,
                app_dir=self.app_dir,
            )
        except InvestigationError as exc:
            msg = str(exc)
            if not force and "--force" in msg:
                self.push_screen(
                    ConfirmForceModal(msg),
                    lambda ok: self._cmd_rm(parsed, force=True) if ok else None,
                )
                return
            self.notify(msg, severity="error")
            return
        self._order = self.investigation.bfs_order()
        self.active = load_active(app_dir=self.app_dir)
        self.notify("Removed " + ", ".join(str(i) for i in removed))
        self._show_current_action(reset=True)

    def action_back(self) -> None:
        # Collapse footer bug form before other Esc behavior.
        cancel_bug = getattr(self.screen, "cancel_bug_report", None)
        if callable(cancel_bug) and cancel_bug():
            return
        # Cancel sidebar jump mode (Q/w → digit pick) before other Esc behavior.
        try:
            from .shell import ResearchSidebar

            sidebar = self.screen.query_one("#shell-sidebar", ResearchSidebar)
            if sidebar.cancel_jump():
                return
        except Exception:  # noqa: BLE001
            pass
        focused = self.focused
        screen = self.screen
        if getattr(focused, "id", None) in (
            "metrics-filter",
            "search-input",
            "rank-filter",
            "assoc-filter",
        ) and hasattr(screen, "action_leave_filter"):
            screen.action_leave_filter()
            return
        if focused and getattr(focused, "id", None) in (
            "inspector-search-input",
            "inspector-results-list",
        ):
            try:
                screen.query_one("#search-input", Input).focus()
            except Exception:
                pass
            return
        if self._session_runtime and self._route_back:
            base = self._route_back.pop()
            if base is None:
                self._activate_minor_tab(self.shell_tabs.active_id())
            else:
                self._route = base
                self._show_front()
            return
        if self._session_runtime:
            tab = self.shell_tabs.get(self.shell_tabs.active_id() or "")
            if self.shell_tabs.major == "data" and tab and tab.kind != "hub":
                self.select_minor_tab("data-hub")
            elif self.shell_tabs.major == "research" and tab and tab.kind != "overview":
                destination = "research-notes" if tab.payload.get("note_id") else "research-overview"
                self.select_minor_tab(destination)
            return
        if isinstance(self.screen, HomeScreen) and self._nav_dest:
            self.leave_destination()
            return
        if self._nav_dest:
            self._nav_dest = None
            self._nav_return = None
            if self.active and self.active.action != ROOT_ACTION_ID:
                self._activate_action(ROOT_ACTION_ID)
            else:
                self._show_front(reset=True)
            return
        if self._nav_return:
            dest = self._nav_return
            self.open_destination(dest)
            return
        if self.active and self.active.action != ROOT_ACTION_ID:
            self.action_go_home()

    def action_show_shortcuts_hint(self) -> None:
        """``?`` — shortcuts live next to on-screen controls, not a help dump."""
        self.notify(
            "Shortcuts appear beside their controls "
            "(Q/w jump · ! bug report · E/M/S add · r refresh · / search)",
            timeout=5,
        )

    def action_show_help(self) -> None:
        # Retained for older callers; prefer on-screen shortcut hints.
        self.action_show_shortcuts_hint()

    def delete_query(self, query_id: int, *, confirmed: bool = True) -> None:
        """Delete a query immediately (no confirm / arm step)."""
        del confirmed
        if not self.investigation:
            return
        try:
            self.investigation.get_query(query_id)
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self._confirm_delete_query(int(query_id))

    def _confirm_delete_query(self, query_id: int) -> None:
        if self._session_runtime:
            self._submit_session_edit("query.remove", {"query_id": query_id})
            return
        if not self.investigation:
            return
        try:
            remove_query(self.investigation, query_id, app_dir=self.app_dir)
        except InvestigationError as exc:
            self.notify(str(exc), severity="error")
            return
        self.active = load_active(app_dir=self.app_dir)
        self._order = self.investigation.bfs_order()
        self.notify(f"Deleted query {query_id}")
        self._show_front(reset=True)

    def _shell_sidebar(self):
        from .shell.widgets import ResearchSidebar

        for node in (self.screen, *list(getattr(self, "screen_stack", []) or [])):
            if node is None:
                continue
            try:
                return node.query_one("#shell-sidebar", ResearchSidebar)
            except Exception:  # noqa: BLE001
                continue
        return None

    def remove_workspace_resource(
        self,
        resource_type: str,
        resource_id: str,
        *,
        confirmed: bool = False,
    ) -> None:
        """Drop a workspace resource. Unconfirmed calls arm the sidebar ✕."""
        if self.workspace is None:
            return
        if not confirmed:
            sidebar = self._shell_sidebar()
            if sidebar is not None:
                sidebar.remove_resource(resource_type, resource_id)
                return
        try:
            from ..ops import workspace_ops as ws_ops

            self.persist_active_workspace()
            result = ws_ops.workspace_rm(
                [resource_id],
                project=self.project_id,
                investigation=(
                    self.active.investigation if self.active else None
                ),
                app_dir=self.app_dir,
            )
            self.resync_from_disk()
            removed_ids = (result.data or {}).get("removed") or []
            if not removed_ids:
                self.notify(
                    f"{resource_id} is not collected", severity="warning"
                )
                return
        except Exception as exc:  # noqa: BLE001
            self.notify(str(exc), severity="error")
            return
        self.labels.pop(resource_id, None)
        self.refresh_shell_chrome()
        self.notify(f"Removed {resource_id}")
        # If we're looking at that resource, step back to a safe screen.
        try:
            action = (
                self.investigation.get_action(self.active.action)
                if self.investigation and self.active
                else None
            )
        except Exception:  # noqa: BLE001
            action = None
        viewing = False
        if action is not None and action.type == resource_type:
            ctx = getattr(action, "context", None)
            bucket = getattr(ctx, resource_type, None) if ctx is not None else None
            if isinstance(bucket, list) and resource_id in bucket:
                viewing = True
            elif action.args.get("series_id") == resource_id:
                viewing = True
        if viewing:
            self._show_front(reset=True)
        else:
            self.refresh_shell_chrome()

    def action_remove_active_sidebar_target(self) -> None:
        """Shift+X — close tab in Shift+T menu; else remove query/resource."""
        try:
            from ..actions.screen import BaseScreen
            from .shell import PaneBar

            if isinstance(self.screen, BaseScreen):
                pane = self.screen.query_one("#shell-pane-bar", PaneBar)
                if pane._jumping:
                    pane.cancel_jump()
                    self.close_investigation_tab()
                    return
        except Exception:  # noqa: BLE001
            pass
        self.remove_active_sidebar_target()

    def remove_active_sidebar_target(self) -> None:
        if self._invalid or not self.investigation or not self.active:
            return
        try:
            action = self.investigation.get_action(self.active.action)
        except Exception:  # noqa: BLE001
            return
        if action.type == "query":
            qid = action.args.get("query_id")
            if qid is not None:
                self.delete_query(int(qid), confirmed=False)
            return
        if action.type in {"entity", "metric", "series", "release"}:
            ctx = getattr(action, "context", None)
            rid = None
            if action.type == "series":
                rid = action.args.get("series_id")
            if rid is None and ctx is not None:
                bucket = getattr(ctx, action.type, None)
                if isinstance(bucket, list) and bucket:
                    rid = bucket[0]
            if rid:
                self.remove_workspace_resource(
                    action.type, str(rid), confirmed=False
                )
            return
        self.notify("Nothing to remove here — open a query or resource", severity="warning")

    # --- Onboarding: tutorials ------------------------------------------

    def action_tutorials(self) -> None:
        """Tutorial menu: start, switch, or leave a coached tutorial."""
        self._open_tutorial_menu_screen(False)

    def _open_tutorial_menu_screen(self, first_run: bool) -> None:
        menu = TutorialMenu(
            list_tutorials(),
            completed_tutorials(self.onboarding_dir),
            first_run=first_run,
            active_id=self.coach.tutorial.id if self.coach else None,
        )
        # Defer until the modal has fully popped (same as command dispatch).
        self.push_screen(menu, lambda choice: self.call_later(self._on_tutorial_choice, choice))

    def _on_tutorial_choice(self, choice: str | None) -> None:
        if choice is None:
            return
        if choice == LEAVE_TUTORIAL:
            self.leave_tutorial()
        else:
            self.start_tutorial(load_tutorial(choice))

    def _switch_investigation(
        self,
        investigation_id: str,
        action: int,
        *,
        workspace: int = DEFAULT_WORKSPACE_ID,
    ) -> None:
        self._persist_workspace_if_dirty()
        if self.coach is not None and investigation_id != self.coach.tutorial.investigation_id:
            self.coach = None
            self._pre_tutorial = None
        set_active(
            investigation_id,
            project=self.project_id,
            action=action,
            workspace=workspace,
            app_dir=self.app_dir,
        )
        self._nav_dest = None
        self._reload_everything(force_screen=True)

    def start_tutorial(self, tutorial: Tutorial) -> None:
        """Install the tutorial investigation fresh and switch to it."""
        # Remember the user's own investigation; chaining tutorials keeps it.
        if self.active is not None and not self.active.investigation.startswith(
            TUTORIAL_PREFIX
        ):
            self._pre_tutorial = (
                self.active.investigation,
                self.active.action,
                self.project_id,
            )
        inv = tutorial.build_investigation()
        project = Project.new(
            inv.id,
            title=inv.title or inv.id,
            notes=inv.notes,
            investigation_ids=[inv.id],
        )
        save_project_investigation(
            inv.id, inv, app_dir=self.app_dir, project=project
        )
        self.project_id = inv.id
        self.coach = TutorialCoach(tutorial)
        self._switch_investigation(tutorial.investigation_id, tutorial.start_action)

    def leave_tutorial(self) -> None:
        """Reopen the investigation that was active before the tutorial."""
        self.coach = None
        back, self._pre_tutorial = self._pre_tutorial, None
        self._sync_coach_bar()
        if back is not None:
            inv_id, action, project_id = back[0], back[1], back[2] if len(back) > 2 else None
            try:
                from .session_store import session_exists

                if session_exists(inv_id, app_dir=self.app_dir):
                    self.project_id = inv_id
                    self._switch_investigation(inv_id, action)
                    return
                if project_id is None:
                    project_id = find_investigation_project(
                        inv_id, app_dir=self.app_dir
                    )
                if project_id is None:
                    raise InvestigationError("missing project")
                load_project_investigation(project_id, inv_id, app_dir=self.app_dir)
                self.project_id = project_id
                self._switch_investigation(inv_id, action)
                return
            except (InvestigationError, OSError):
                back = None
        if back is None:
            self.action_go_home()

    def coach_snapshot(self) -> CoachSnapshot:
        focus_ids: set[str] = set()
        node = self.focused
        while node is not None:
            if getattr(node, "id", None):
                focus_ids.add(node.id)
            node = getattr(node, "parent", None)
        screen = self.screen
        flags = getattr(screen, "coach_flags", None)
        return CoachSnapshot(
            metrics=tuple(self.workspace.metric),
            entities=tuple(self.workspace.entity),
            query_count=len(self.investigation.queries) if self.investigation else 0,
            active_action=self.active.action if self.active else None,
            focus_ids=frozenset(focus_ids),
            focus_in_input=isinstance(self.focused, Input),
            screen=type(screen).__name__,
            home_dest=self._nav_dest,
            screen_flags=frozenset(flags() if callable(flags) else ()),
        )

    def _poll_activity_marks(self) -> None:
        """Refresh tab ● marks from recent action-log activity."""
        if self._invalid or self._session_runtime or not self.project_id:
            return
        try:
            from ..ops.runner import get_store

            store = get_store(app_dir=self.app_dir)
            events = store.list_events(project_id=self.project_id, limit=30)
        except Exception:  # noqa: BLE001
            return
        marks: dict[str, str] = {}
        for event in events:
            inv_id = event.get("investigation_id")
            if not inv_id or inv_id in marks:
                continue
            if event.get("status") == "error":
                marks[inv_id] = "!"
            else:
                marks[inv_id] = "●"
        if marks != self._tab_activity_marks:
            self._tab_activity_marks = marks
            self.refresh_shell_chrome()

    def _poll_coach(self) -> None:
        snap = None
        if self.coach is not None:
            if self.active is None or (
                self.active.investigation != self.coach.tutorial.investigation_id
            ):
                # The user opened another investigation; the tutorial is over.
                self.coach = None
                self._pre_tutorial = None
            else:
                snap = self.coach_snapshot()
                if self.coach.advance(snap) and self.coach.is_finished:
                    self._finish_tutorial()
        self._sync_coach_bar(snap)
        self._sync_tip_bar(snap)

    def _finish_tutorial(self) -> None:
        """Last step done: record it, drop the coach, and ask what's next."""
        assert self.coach is not None
        tutorial = self.coach.tutorial
        phase = self.coach.current_phase
        mark_completed(self.onboarding_dir, tutorial.id)
        self.coach = None
        ids = [t.id for t in list_tutorials()]
        later = ids[ids.index(tutorial.id) + 1 :] if tutorial.id in ids else []
        next_tutorial = load_tutorial(later[0]) if later else None
        self.push_screen(
            TutorialComplete(tutorial, phase.text if phase else "", next_tutorial),
            lambda choice: self.call_later(self._on_complete_choice, choice),
        )

    def _on_complete_choice(self, choice: str | None) -> None:
        if choice == COMPLETE_MENU:
            self._open_tutorial_menu_screen(False)
        elif choice == COMPLETE_BACK:
            self.leave_tutorial()
        elif choice and choice != COMPLETE_STAY:
            self.start_tutorial(load_tutorial(choice))

    def _guide_screen(self, docked: Screen | None) -> Screen | None:
        """Screen a guide bar belongs on: the front screen, or the drawer /
        palette on top of it; other modals keep it on the screen beneath."""
        screen = self.screen
        if isinstance(screen, ModalScreen) and not isinstance(
            screen,
            (WorkspaceDrawer, SearchDrawer, ActivityDrawer, CommandPalette),
        ):
            return docked
        return screen

    # --- Onboarding: contextual tips ---------------------------------------

    def set_tips(self, enabled: bool) -> None:
        """Turn tips on or off (remembered across sessions)."""
        self._tips_on = enabled
        set_tips_enabled(self.onboarding_dir, enabled)
        self._sync_tip_bar()
        if enabled:
            self.notify("Tips on. Hide them with :tips off or the ✕ in the corner.")
        else:
            self.notify("Tips off. Bring them back with :tips on")

    def _sync_tip_bar(self, snap: CoachSnapshot | None = None) -> None:
        """Keep the tip box on the current screen while tips are on and no
        tutorial is running (the coach bar takes over during one)."""
        want = self._tips_on and self.coach is None and not self._invalid
        screen = self._guide_screen(self._tip_screen)
        bar = self._tip_bar
        if bar is not None and (not want or self._tip_screen is not screen):
            if bar.is_attached:
                bar.remove()
            self._tip_bar = self._tip_screen = None
            self._tip_shown = None
        if not want or screen is None:
            return
        text = tip_for(snap or self.coach_snapshot())
        if self._tip_bar is None:
            self._tip_bar = TipBox(text)
            self._tip_screen = screen
            screen.mount(self._tip_bar)
        elif text != self._tip_shown:
            self._tip_bar.update_text(text)
        self._tip_shown = text

    def _sync_coach_bar(self, snap: CoachSnapshot | None = None) -> None:
        """Keep the coach docked on the current action screen (or remove it).

        Action screens are swapped with ``switch_screen``, so the bar is
        remounted whenever the front screen changes. It follows the user into
        the drawers and the palette (tutorial steps happen there); other
        modals leave it on the screen beneath.
        """
        screen = self._guide_screen(self._coach_screen)
        bar = self._coach_bar
        if bar is not None and (self.coach is None or self._coach_screen is not screen):
            if bar.is_attached:
                bar.remove()
            self._coach_bar = self._coach_screen = None
            self._coach_shown = None
        if self.coach is None or screen is None or self._invalid:
            return
        text = self.coach.render(snap or self.coach_snapshot())
        if self._coach_bar is None:
            self._coach_bar = CoachBar(*text)
            self._coach_screen = screen
            screen.mount(self._coach_bar)
        elif text != self._coach_shown:
            self._coach_bar.update_text(*text)
        self._coach_shown = text


def run_investigation_host(
    client: JSTDataClient, *, app_dir: Optional[Path] = None
) -> None:
    """Launch the investigation TUI (after create/load has set active)."""
    ensure_bootstrap(app_dir=app_dir)
    host = InvestigationHost(client, app_dir=app_dir)
    host.run()
    finish_publish_after_exit(host)


def finish_publish_after_exit(host: InvestigationHost) -> None:
    """If the TUI closed mid-publish, wait here and print the link (JEF-170).

    The terminal is back by now; Ctrl+C stops waiting.
    """
    thread = host.publish_thread
    if thread is not None and thread.is_alive():
        print(
            "Still publishing… the link will be printed here. "
            "Press Ctrl+C to stop waiting.",
            flush=True,
        )
        try:
            while thread.is_alive():
                thread.join(0.2)
        except KeyboardInterrupt:
            print(
                "\nStopped waiting. The page may still be created: check "
                "Publications on your dashboard before publishing again."
            )
            return
    outcome = host.publish_outcome
    if outcome is None:
        return
    if outcome.error is not None:
        error = outcome.error
        if not error.startswith("Publish failed"):
            error = f"Publish failed: {error}"
        print(error)
    else:
        verb = "Updated" if outcome.updated else "Published"
        print(f"{verb}: {outcome.url}")
