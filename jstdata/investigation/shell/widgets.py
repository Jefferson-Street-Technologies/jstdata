"""Shell chrome for the Session's Data, Research, and History views."""

from __future__ import annotations

from typing import Any, Literal, Optional, Union

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.message import Message
from textual.reactive import reactive
from textual.timer import Timer
from textual.widgets import Input, Label, Static

from ..ui_primitives import ActionButton
from .tabs import MAJOR_LABELS, MAJOR_ORDER, PINNED_MINOR_IDS, MajorTab

JumpKind = Literal["queries", "workspace"]  # workspace jump aliases to queries
# ("query", query_id) or ("resource", resource_type, resource_id)
ArmedRemove = Union[tuple[str, int], tuple[str, str, str]]


class MajorTabBar(Static):
    """Session major tabs: Data · Research · History (click or 1/2/3)."""

    class Selected(Message):
        def __init__(self, major: MajorTab) -> None:
            self.major = major
            super().__init__()

    COMPONENT_CLASSES = {"major-tab--active", "major-tab--rule"}

    DEFAULT_CSS = """
    MajorTabBar {
        height: 2;
        width: 100%;
        background: $background;
        color: $secondary;
        padding: 0 1;
    }
    MajorTabBar > .major-tab--active {
        color: $primary;
        text-style: bold;
    }
    MajorTabBar > .major-tab--rule {
        color: $border-blurred;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", markup=True, **kwargs)
        self._active: MajorTab = "research"
        self._hits: list[tuple[int, int, MajorTab]] = []

    def set_active(self, major: MajorTab) -> None:
        self._active = major
        if self.is_mounted:
            self._paint()

    def on_mount(self) -> None:
        self._paint()

    def _paint(self) -> None:
        hits: list[tuple[int, int, MajorTab]] = []
        col = 0
        for major in MAJOR_ORDER:
            end = col + cell_len(MAJOR_LABELS[major]) + 4
            hits.append((col, end, major))
            col = end
        self._hits = hits
        self.refresh()

    def render(self) -> Text:
        active = self.get_component_rich_style("major-tab--active")
        rule = self.get_component_rich_style("major-tab--rule")
        labels = Text(no_wrap=True, overflow="crop")
        underline = Text(no_wrap=True, overflow="crop")
        end = 0
        for start, end, major in self._hits:
            selected = major == self._active
            labels.append(f"  {MAJOR_LABELS[major]}  ", style=active if selected else None)
            underline.append(
                ("━" if selected else "─") * (end - start),
                style=active if selected else rule,
            )
        underline.append("─" * max(0, self.content_size.width - end), style=rule)
        return labels.append("\n").append_text(underline)

    def on_click(self, event) -> None:  # noqa: ANN001
        try:
            local_x = event.screen_x - self.region.x - 1
        except Exception:  # noqa: BLE001
            return
        if local_x < 0:
            return
        for start, end, major in self._hits:
            if start <= local_x < end:
                self.post_message(self.Selected(major))
                event.stop()
                return


class ProjectHeader(Horizontal):
    """Top report identity strip with inline rename (edit icon only)."""

    class RenameCommitted(Message):
        def __init__(self, title: str) -> None:
            self.title = title
            super().__init__()

    DEFAULT_CSS = """
    ProjectHeader {
        height: 1;
        width: 100%;
        background: $background;
        color: $foreground;
        padding: 0 1;
        align: left middle;
    }
    #shell-header-title {
        width: auto;
        max-width: 80%;
        height: 1;
        color: $foreground;
        text-style: bold;
        padding: 0 1 0 0;
    }
    #shell-header-edit {
        width: auto;
        height: 1;
        color: $secondary;
        padding: 0 1;
    }
    #shell-header-edit:hover {
        color: $primary;
    }
    #shell-header-input {
        display: none;
        width: 1fr;
        height: 1;
        background: $panel;
        color: $foreground;
        border: none;
        padding: 0 1;
    }
    ProjectHeader.-editing #shell-header-title,
    ProjectHeader.-editing #shell-header-edit {
        display: none;
    }
    ProjectHeader.-editing #shell-header-input {
        display: block;
    }
    """

    def __init__(self, title: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._title = title or ""
        self._editing = False

    def compose(self) -> ComposeResult:
        yield Label(Text(self._title or "Untitled"), id="shell-header-title", markup=False)
        yield Label("✎", id="shell-header-edit", markup=False)
        # Hidden until edit — must not be focusable or it steals autofocus and
        # Input.check_consume_key swallows T/Q/W/digits (jump bindings).
        field = Input(
            value=self._title,
            placeholder="Report name",
            id="shell-header-input",
        )
        field.can_focus = False
        yield field

    def set_project(self, title: str, *, commands_hint: bool = False) -> None:
        del commands_hint  # Commands are advertised in the shared footer.
        self._title = (title or "").strip() or "Untitled"
        if self._editing:
            return
        if self.is_mounted:
            self.query_one("#shell-header-title", Label).update(Text(self._title))
            self.query_one("#shell-header-input", Input).value = self._title

    def begin_edit(self) -> None:
        """Swap the title for an inline Input (no modal)."""
        if self._editing:
            return
        self._editing = True
        self.add_class("-editing")
        field = self.query_one("#shell-header-input", Input)
        field.can_focus = True
        field.value = self._title if self._title != "Untitled" else ""
        field.focus()
        try:
            field.action_end()
        except Exception:  # noqa: BLE001
            pass

    def cancel_edit(self) -> None:
        if not self._editing:
            return
        self._editing = False
        self.remove_class("-editing")
        field = self.query_one("#shell-header-input", Input)
        field.value = self._title
        field.can_focus = False
        self.query_one("#shell-header-title", Label).update(Text(self._title))
        self._blur_if_focused(field)

    def _commit_edit(self, value: str) -> None:
        title = value.strip()
        self._editing = False
        self.remove_class("-editing")
        field = self.query_one("#shell-header-input", Input)
        if not title or title == self._title:
            field.value = self._title
            field.can_focus = False
            self.query_one("#shell-header-title", Label).update(Text(self._title))
            self._blur_if_focused(field)
            return
        self._title = title
        self.query_one("#shell-header-title", Label).update(Text(title))
        field.value = title
        field.can_focus = False
        self._blur_if_focused(field)
        self.post_message(self.RenameCommitted(title))

    @staticmethod
    def _blur_if_focused(field: Input) -> None:
        try:
            screen = field.screen
        except Exception:  # noqa: BLE001
            return
        if screen is not None and screen.focused is field:
            screen.set_focus(None)

    def on_click(self, event) -> None:  # noqa: ANN001
        widget = getattr(event, "widget", None)
        while widget is not None:
            if getattr(widget, "id", None) == "shell-header-edit":
                event.stop()
                self.begin_edit()
                return
            widget = getattr(widget, "parent", None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "shell-header-input":
            return
        event.stop()
        self._commit_edit(event.value)

    def on_key(self, event) -> None:  # noqa: ANN001
        if not self._editing:
            return
        if event.key == "escape":
            event.stop()
            self.cancel_edit()


class _InvTabChip(Static):
    """One investigation tab chip (neovim-style)."""

    DEFAULT_CSS = """
    _InvTabChip {
        width: auto;
        height: 1;
        padding: 0 1;
        margin-right: 1;
        color: $secondary;
        background: $panel;
    }
    _InvTabChip.-active {
        color: $background;
        background: $primary;
        text-style: bold;
    }
    _InvTabChip.-jump {
        text-style: bold;
    }
    """

    def __init__(
        self,
        investigation_id: str,
        label: str,
        *,
        active: bool = False,
        mark: str = "",
    ) -> None:
        super().__init__(markup=True)
        self.investigation_id = investigation_id
        self._label = label
        self._mark = mark
        self.active = active
        self.jump_index: Optional[int] = None

    def on_mount(self) -> None:
        self.set_class(self.active, "-active")
        self._paint()

    def set_jump(self, index: Optional[int]) -> None:
        self.jump_index = index
        self.set_class(index is not None, "-jump")
        self._paint()

    def _paint(self) -> None:
        mark = self._mark or ""
        name = f"{self._label}{mark}"
        if self.jump_index is not None:
            text = f"[bold]{self.jump_index}[/] {name}"
        else:
            text = name
        self.update(text)

    def on_click(self) -> None:
        strip = self.parent
        while strip is not None and not isinstance(strip, TabBar):
            strip = strip.parent
        if isinstance(strip, TabBar):
            strip.post_message(TabBar.TabSelected(self.investigation_id))


class TabBar(Horizontal):
    """Investigation tabs for the pane chrome (hidden when only one tab)."""

    class TabSelected(Message):
        def __init__(self, investigation_id: str) -> None:
            self.investigation_id = investigation_id
            super().__init__()

    DEFAULT_CSS = """
    TabBar {
        height: 1;
        width: 1fr;
        layout: horizontal;
        align: right middle;
        background: $surface;
        padding: 0 0 0 1;
        overflow-x: auto;
    }
    TabBar.-empty {
        display: none;
    }
    TabBar.-jump _InvTabChip {
        color: $foreground;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._order: list[str] = []
        self._labels: dict[str, str] = {}
        self._active: Optional[str] = None
        self._marks: dict[str, str] = {}
        self._jumping = False
        self._jump_targets: list[_InvTabChip] = []
        self._rebuild_token = 0
        self._rebuild_running = False

    def set_tabs(
        self,
        order: list[str],
        *,
        labels: dict[str, str],
        active: Optional[str],
        marks: Optional[dict[str, str]] = None,
    ) -> None:
        self._order = list(order)
        self._labels = dict(labels)
        self._active = active
        self._marks = dict(marks or {})
        # Single tab → no strip (neovim-style multi-tab only).
        show = len(self._order) > 1
        self.set_class(not show, "-empty")
        if self.is_mounted:
            self._schedule_rebuild()

    def on_mount(self) -> None:
        self._schedule_rebuild()

    def _schedule_rebuild(self) -> None:
        self._rebuild_token += 1
        self.call_later(self._launch_rebuild)

    def _launch_rebuild(self) -> None:
        if self.app is None or not self.is_mounted:
            return
        if self._rebuild_running:
            return
        self._rebuild_running = True
        self.run_worker(
            self._rebuild_tabs,
            exclusive=False,
            group=f"tab-bar-{id(self)}",
            name="tab-bar-rebuild",
            exit_on_error=False,
        )

    async def _rebuild_tabs(self) -> None:
        try:
            while self.is_mounted:
                token = self._rebuild_token
                was_jumping = self._jumping
                self.cancel_jump()
                await self.remove_children()
                if not self.is_mounted:
                    return
                if token != self._rebuild_token:
                    continue
                if len(self._order) <= 1:
                    self.set_class(True, "-empty")
                    return
                self.set_class(False, "-empty")
                for inv_id in self._order:
                    if not self.is_mounted or token != self._rebuild_token:
                        break
                    label = self._labels.get(inv_id, inv_id)
                    await self.mount(
                        _InvTabChip(
                            inv_id,
                            label,
                            active=inv_id == self._active,
                            mark=self._marks.get(inv_id, ""),
                        )
                    )
                else:
                    if was_jumping and self.is_mounted:
                        self.start_jump()
                    return
                # Token changed mid-mount — rebuild again.
        finally:
            self._rebuild_running = False

    def start_jump(self) -> bool:
        """Number tabs for Shift+T jump. Return False if nothing to jump to."""
        if len(self._order) <= 1:
            return False
        self._jumping = True
        self.add_class("-jump")
        self._jump_targets = []
        chips = [c for c in self.children if isinstance(c, _InvTabChip)]
        for i, chip in enumerate(chips[:9], start=1):
            chip.set_jump(i)
            self._jump_targets.append(chip)
        for chip in chips[9:]:
            chip.set_jump(None)
        return bool(self._jump_targets)

    def cancel_jump(self) -> bool:
        if not self._jumping:
            return False
        self._jumping = False
        self.remove_class("-jump")
        for chip in self.query(_InvTabChip):
            if isinstance(chip, _InvTabChip):
                chip.set_jump(None)
        self._jump_targets = []
        return True

    def handle_digit(self, digit: int) -> bool:
        if not self._jumping:
            return False
        if digit < 0 or digit > 9:
            return False
        index = 10 if digit == 0 else digit
        if index < 1 or index > len(self._jump_targets):
            try:
                self.app.notify(f"No tab {index}", severity="warning")
            except Exception:  # noqa: BLE001
                pass
            return True
        chip = self._jump_targets[index - 1]
        self.cancel_jump()
        self.post_message(self.TabSelected(chip.investigation_id))
        return True

    def render(self):  # noqa: ANN201
        # Unit-test helper when unmounted: mimic the old Static text.
        if self.is_mounted:
            return super().render()
        parts: list[str] = []
        for i, inv_id in enumerate(self._order, start=1):
            label = self._labels.get(inv_id, inv_id)
            mark = self._marks.get(inv_id, "")
            text = f"{i} {label}{mark}"
            if inv_id == self._active:
                parts.append(f"[{text}]")
            else:
                parts.append(f"[{text}]")
        return "  ".join(parts)


class PaneBar(Static):
    """Vertical minor-view rail (Data and Research, not History)."""

    class Commands(Message):
        pass

    class NewTab(Message):
        pass

    class TabSelected(Message):
        def __init__(self, investigation_id: str) -> None:
            self.investigation_id = investigation_id
            super().__init__()

    class TabClose(Message):
        def __init__(self, investigation_id: str) -> None:
            self.investigation_id = investigation_id
            super().__init__()

    COMPONENT_CLASSES = {"pane-bar--active", "pane-bar--caption", "pane-bar--hover"}

    DEFAULT_CSS = """
    PaneBar {
        height: auto;
        width: 100%;
        background: $surface;
        color: $foreground;
    }
    PaneBar > .pane-bar--active {
        background: $surface-active;
        color: $primary;
        text-style: bold;
    }
    PaneBar > .pane-bar--caption {
        color: $secondary;
    }
    PaneBar > .pane-bar--hover {
        background: $boost;
        color: $foreground;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", markup=True, **kwargs)
        self._order: list[str] = []
        self._labels: dict[str, str] = {}
        self._active: Optional[str] = None
        self._marks: dict[str, str] = {}
        self._jumping = False
        self._jump_targets: list[str] = []
        self._hover_row: Optional[int] = None

    def on_mount(self) -> None:
        self._sync_visibility()

    def set_tabs(
        self,
        order: list[str],
        *,
        labels: dict[str, str],
        active: Optional[str],
        marks: Optional[dict[str, str]] = None,
    ) -> None:
        marks = marks or {}
        if (order, labels, active, marks) == (self._order, self._labels, self._active, self._marks):
            self._sync_visibility()
            return
        self._order = list(order)
        self._labels = dict(labels)
        self._active = active
        self._marks = dict(marks)
        if self._jumping:
            if self._order:
                self._jump_targets = list(self._order[:9])
            else:
                self.cancel_jump()
        self._sync_visibility()
        self.refresh(layout=True)

    def _sync_visibility(self) -> None:
        self.display = bool(self._order)
        for ancestor in self.ancestors:
            if ancestor.id == "shell-navigation":
                ancestor.set_class(not self._order, "-no-minors")
                break

    def start_jump(self) -> bool:
        """Number the minor views when the current major supports them."""
        if not self._order:
            return False
        self._jumping = True
        self._jump_targets = list(self._order[:9])
        self.refresh()
        return True

    def cancel_jump(self) -> bool:
        if not self._jumping:
            return False
        self._jumping = False
        self._jump_targets = []
        self.refresh()
        return True

    def handle_digit(self, digit: int) -> bool:
        if not self._jumping:
            return False
        if digit < 0 or digit > 9:
            return False
        index = 10 if digit == 0 else digit
        if index < 1 or index > len(self._jump_targets):
            try:
                self.app.notify(f"No tab {index}", severity="warning")
            except Exception:  # noqa: BLE001
                pass
            return True
        inv_id = self._jump_targets[index - 1]
        self.cancel_jump()
        self.post_message(self.TabSelected(inv_id))
        return True

    def render(self) -> Text:
        # Text is constructed at render time so theme changes and terminal
        # resizes update both highlighted rows and clipped Unicode labels.
        width = self.content_size.width or 24
        active = self.get_component_rich_style("pane-bar--active")
        caption = self.get_component_rich_style("pane-bar--caption")
        hover = self.get_component_rich_style("pane-bar--hover")
        rows = [Text("  VIEWS", style=caption)]
        for i, view_id in enumerate(self._order, start=1):
            can_close = len(self._order) > 1 and view_id not in PINNED_MINOR_IDS
            selected = view_id == self._active
            style = active if selected else hover if i == self._hover_row else None
            marker = "▌" if selected else " "
            key = f"{i} " if self._jumping and i <= 9 else ""
            label = " ".join(
                f"{self._labels.get(view_id, view_id)}{self._marks.get(view_id, '')}".split()
            )
            row = Text(f"{marker} {key}{label}", style=style)
            row.truncate(max(0, width - (3 if can_close else 1)), overflow="ellipsis", pad=True)
            row.append(" × " if can_close else " ")
            rows.append(row)
        if "research-overview" not in self._order:
            rows.append(
                Text("  + New view", style=hover if self._hover_row == len(rows) else caption)
            )
        return Text("\n", no_wrap=True, overflow="crop").join(rows)

    def on_mouse_move(self, event) -> None:  # noqa: ANN001
        row = event.screen_y - self.content_region.y
        if row != self._hover_row:
            self._hover_row = row
            self.refresh()

    def on_leave(self) -> None:
        self._hover_row = None
        self.refresh()

    def on_click(self, event) -> None:  # noqa: ANN001
        row = event.screen_y - self.content_region.y
        n = len(self._order)
        if not 1 <= row <= n + 1 or not n:
            return
        self.cancel_jump()
        if row == n + 1:
            if "research-overview" in self._order:
                return
            self.post_message(self.NewTab())
        else:
            view_id = self._order[row - 1]
            local_x = event.screen_x - self.content_region.x
            if n > 1 and view_id not in PINNED_MINOR_IDS and local_x >= self.content_size.width - 3:
                self.post_message(self.TabClose(view_id))
            else:
                self.post_message(self.TabSelected(view_id))
        event.stop()


def _sidebar_owner(node: Any) -> Optional["ResearchSidebar"]:
    parent = getattr(node, "parent", None)
    while parent is not None and not isinstance(parent, ResearchSidebar):
        parent = getattr(parent, "parent", None)
    return parent if isinstance(parent, ResearchSidebar) else None


def _clicked_remove(event: Any) -> bool:
    widget = getattr(event, "widget", None)
    while widget is not None:
        classes = getattr(widget, "classes", None) or ()
        if "sidebar-remove" in classes or "sidebar-query-menu" in classes:
            return True
        widget = getattr(widget, "parent", None)
    return False


class _SidebarQueryRow(Static):
    """Clickable Session query row.

    Chevron toggles nested membership; title click opens analytical Research.
    """

    def __init__(
        self,
        query_id: int,
        label: str,
        *,
        active: bool = False,
        expanded: bool = False,
    ) -> None:
        super().__init__()
        self.query_id = query_id
        self.active = active
        self.expanded = expanded
        self._label = label
        self.jump_index: Optional[int] = None

    def compose(self) -> ComposeResult:
        with Horizontal(classes="sidebar-row"):
            yield Label(" ", classes="sidebar-jump-num", markup=True)
            yield Label(
                "▾" if self.expanded else "▸",
                classes="sidebar-q-chevron",
                markup=False,
            )
            yield Label(
                Text(self._label),
                classes="sidebar-q-title",
                markup=False,
            )
            yield Label("···", classes="sidebar-query-menu")

    def on_mount(self) -> None:
        self.set_class(self.active, "-active")
        self.set_class(self.expanded, "-expanded")
        self._paint_jump(None)

    def set_jump(self, index: Optional[int]) -> None:
        self.jump_index = index
        self._paint_jump(index)

    def _paint_jump(self, index: Optional[int]) -> None:
        try:
            num = self.query_one(".sidebar-jump-num", Label)
        except Exception:  # noqa: BLE001
            return
        if index is None:
            num.update(" ")
            self.remove_class("-jump")
        else:
            num.update(f"[bold]{index}[/]")
            self.add_class("-jump")

    def on_click(self, event) -> None:  # noqa: ANN001
        sidebar = _sidebar_owner(self)
        if sidebar is None:
            return
        if _clicked_remove(event):
            event.stop()
            sidebar.open_query_menu(self.query_id, self._label)
            return
        # Chevron (or its cell) toggles expand without opening Research.
        try:
            chevron = self.query_one(".sidebar-q-chevron", Label)
            if event.widget is chevron or (
                hasattr(event, "control") and event.control is chevron
            ):
                event.stop()
                sidebar.toggle_query_expand(self.query_id)
                return
        except Exception:  # noqa: BLE001
            pass
        # Also treat clicks near the left edge (chevron column) as expand.
        try:
            if event.screen_x - self.region.x <= 5:
                event.stop()
                sidebar.toggle_query_expand(self.query_id)
                return
        except Exception:  # noqa: BLE001
            pass
        event.stop()
        sidebar.activate_query(self.query_id)


class _SidebarNoteRow(Static):
    """One note in the Research sidebar."""

    DEFAULT_CSS = """
    _SidebarNoteRow {
        height: 1;
        width: 100%;
        padding: 0 1;
        background: $panel;
        border-left: solid $panel;
        margin-bottom: 0;
    }
    _SidebarNoteRow:hover {
        background: $boost;
        border-left: solid $border-blurred;
    }
    _SidebarNoteRow.-active {
        background: $surface-active;
        border-left: solid $primary;
    }
    """

    def __init__(
        self,
        note_id: str,
        label: str,
        *,
        active: bool = False,
    ) -> None:
        super().__init__()
        self.note_id = note_id
        self.active = active
        self._label = label

    def compose(self) -> ComposeResult:
        with Horizontal(classes="sidebar-row"):
            yield Label(
                Text(self._label),
                classes="sidebar-q-title",
                markup=False,
            )
            yield Label("···", classes="sidebar-note-menu")

    def on_mount(self) -> None:
        self.set_class(self.active, "-active")

    def on_click(self, event) -> None:  # noqa: ANN001
        sidebar = _sidebar_owner(self)
        if sidebar is None:
            return
        try:
            menu = self.query_one(".sidebar-note-menu", Label)
            if event.widget is menu or (
                hasattr(event, "control") and event.control is menu
            ):
                event.stop()
                sidebar.open_note_menu(self.note_id, self._label)
                return
        except Exception:  # noqa: BLE001
            pass
        event.stop()
        sidebar.activate_note(self.note_id)


class _SidebarSectionHeader(Static):
    """Subheader between flat workspace resource groups."""

    def __init__(self, title: str, *, emphasis: bool = False) -> None:
        classes = "sidebar-section sidebar-section-strong" if emphasis else "sidebar-section"
        text = f"[bold]{title}[/]" if emphasis else f"[dim]{title}[/]"
        super().__init__(text, markup=True, classes=classes)


class _SidebarActiveKindHeader(Static):
    """Entities / Metrics / Series subheader with ``+ Add`` for the open query."""

    DEFAULT_CSS = """
    _SidebarActiveKindHeader {
        height: 1;
        width: 100%;
        padding: 0 1 0 2;
        background: $surface;
        border-left: solid $border-blurred;
    }
    _SidebarActiveKindHeader .sqc-kind-row {
        height: 1;
        width: 100%;
    }
    _SidebarActiveKindHeader .sqc-kind-label {
        width: 1fr;
        color: $secondary;
        text-style: bold;
        height: 1;
    }
    _SidebarActiveKindHeader ActionButton.-ghost {
        color: $primary;
        background: $surface;
        text-style: none;
        height: 1;
    }
    _SidebarActiveKindHeader ActionButton.-ghost:hover {
        color: $primary;
        text-style: bold;
    }
    """

    def __init__(self, title: str, kind: str, *, query_id: int) -> None:
        super().__init__()
        self.kind = kind
        self.query_id = query_id
        self._title = title

    def compose(self) -> ComposeResult:
        with Horizontal(classes="sqc-kind-row"):
            yield Label(self._title.upper(), classes="sqc-kind-label")
            yield ActionButton(
                "+ Add",
                action_id=f"add_{self.kind}",
                shortcut={"entity": "E", "metric": "M", "series": "S"}[self.kind],
                variant="ghost",
            )

    def on_action_button_pressed(self, event: ActionButton.Pressed) -> None:
        if event.button_id != f"add_{self.kind}":
            return
        event.stop()
        sidebar = _sidebar_owner(self)
        if sidebar is not None:
            sidebar.post_message(
                ResearchSidebar.QueryAddResource(self.kind, self.query_id)
            )


class _SidebarActiveItem(Static):
    """One active-query resource row (remove drops it from the query)."""

    DEFAULT_CSS = """
    _SidebarActiveItem {
        height: 1;
        min-height: 1;
        max-height: 1;
        width: 100%;
        padding: 0 1 0 2;
        background: $surface;
        border-left: solid $border-blurred;
    }
    _SidebarActiveItem:hover {
        background: $boost;
    }
    _SidebarActiveItem .sqc-item-row {
        height: 100%;
        width: 100%;
    }
    _SidebarActiveItem .sqc-item-mark {
        width: 2;
        height: 1;
        color: $secondary;
        content-align: left middle;
    }
    _SidebarActiveItem .sqc-item-label {
        width: 1fr;
        color: $secondary;
        height: 1;
        content-align: left middle;
    }
    _SidebarActiveItem .sidebar-remove {
        width: auto;
        color: $secondary;
        height: 1;
        padding: 0 1;
        content-align: right middle;
    }
    _SidebarActiveItem:hover .sqc-item-label {
        color: $foreground;
    }
    _SidebarActiveItem:hover .sidebar-remove {
        color: $error;
    }
    """

    def __init__(
        self, kind: str, resource_id: str, label: str, *, query_id: int
    ) -> None:
        super().__init__()
        self.kind = kind
        self.resource_id = resource_id
        self.query_id = query_id
        self._label = label or resource_id

    def compose(self) -> ComposeResult:
        with Horizontal(classes="sqc-item-row"):
            yield Label("·", classes="sqc-item-mark", markup=False)
            yield Label(Text(self._label), classes="sqc-item-label", markup=False)
            yield Label("✕", classes="sidebar-remove")

    def on_click(self, event) -> None:  # noqa: ANN001
        if not _clicked_remove(event):
            return
        event.stop()
        sidebar = _sidebar_owner(self)
        if sidebar is not None:
            sidebar.post_message(
                ResearchSidebar.QueryRemoveResource(
                    self.kind, self.resource_id, self.query_id
                )
            )


class _SidebarActiveEmpty(Static):
    """Placeholder when a kind has no active resources."""

    DEFAULT_CSS = """
    _SidebarActiveEmpty {
        height: 1;
        width: 100%;
        color: $secondary;
        padding: 0 1 0 5;
        background: $surface;
        border-left: solid $border-blurred;
    }
    """

    def __init__(self) -> None:
        super().__init__("none", markup=False)


class _SidebarResourceRow(Static):
    """Clickable flat workspace resource (entity / metric / series)."""

    def __init__(
        self,
        resource_type: str,
        resource_id: str,
        label: str,
        *,
        removable: bool = True,
    ) -> None:
        super().__init__()
        self.resource_type = resource_type
        self.resource_id = resource_id
        self.removable = removable
        self._label = label or resource_id
        self.jump_index: Optional[int] = None

    def compose(self) -> ComposeResult:
        with Horizontal(classes="sidebar-row"):
            yield Label(" ", classes="sidebar-jump-num", markup=True)
            yield Label(Text(self._label), classes="sidebar-res-title", markup=False)
            if self.removable:
                yield Label("✕", classes="sidebar-remove")

    def on_mount(self) -> None:
        self._paint_jump(None)

    def set_jump(self, index: Optional[int]) -> None:
        self.jump_index = index
        self._paint_jump(index)

    def _paint_jump(self, index: Optional[int]) -> None:
        try:
            num = self.query_one(".sidebar-jump-num", Label)
        except Exception:  # noqa: BLE001
            return
        if index is None:
            num.update(" ")
            self.remove_class("-jump")
        else:
            num.update(f"[bold]{index}[/]")
            self.add_class("-jump")

    def on_click(self, event) -> None:  # noqa: ANN001
        sidebar = _sidebar_owner(self)
        if sidebar is None:
            return
        if _clicked_remove(event):
            event.stop()
            sidebar.remove_resource(self.resource_type, self.resource_id)
            return
        sidebar.activate_resource(self.resource_type, self.resource_id)


class ResearchSidebar(Static):
    """Left sidebar: click to open; ``1``/``2`` then a digit to jump."""

    class QuerySelected(Message):
        def __init__(self, query_id: int) -> None:
            self.query_id = query_id
            super().__init__()

    class ResourceSelected(Message):
        def __init__(self, resource_type: str, resource_id: str) -> None:
            self.resource_type = resource_type
            self.resource_id = resource_id
            super().__init__()

    class QueryRemoved(Message):
        def __init__(self, query_id: int) -> None:
            self.query_id = query_id
            super().__init__()

    class ResourceRemoved(Message):
        def __init__(self, resource_type: str, resource_id: str) -> None:
            self.resource_type = resource_type
            self.resource_id = resource_id
            super().__init__()

    class QueryAddResource(Message):
        def __init__(self, kind: str, query_id: int) -> None:
            self.kind = kind
            self.query_id = query_id
            super().__init__()

    class QueryRemoveResource(Message):
        def __init__(self, kind: str, resource_id: str, query_id: int) -> None:
            self.kind = kind
            self.resource_id = resource_id
            self.query_id = query_id
            super().__init__()

    class QueryMenu(Message):
        def __init__(self, query_id: int, label: str) -> None:
            self.query_id = query_id
            self.label = label
            super().__init__()

    class NewQuery(Message):
        """User asked to create a query."""

    class NoteSelected(Message):
        def __init__(self, note_id: str) -> None:
            self.note_id = note_id
            super().__init__()

    class NoteMenu(Message):
        def __init__(self, note_id: str, label: str) -> None:
            self.note_id = note_id
            self.label = label
            super().__init__()

    class NewNote(Message):
        """User asked to create a note."""

    class QueryExpandToggled(Message):
        def __init__(self, query_id: int, expanded: bool) -> None:
            self.query_id = query_id
            self.expanded = expanded
            super().__init__()

    sidebar_collapsed: reactive[bool] = reactive(False)

    DEFAULT_CSS = """
    ResearchSidebar {
        width: 34;
        height: 100%;
        background: $surface;
        border-right: solid $border-blurred;
        padding: 0 0 0 0;
    }
    ResearchSidebar.-collapsed {
        width: 0;
        min-width: 0;
        border-right: none;
        display: none;
    }
    ResearchSidebar.-jump-queries #sidebar-queries-kicker {
        color: $warning;
        text-style: bold;
    }
    #sidebar-queries-header {
        height: 1;
        width: 100%;
        padding: 0 1;
        margin-top: 1;
        align: left middle;
    }
    #sidebar-queries-kicker {
        color: $secondary;
        text-style: bold;
        height: 1;
        width: 1fr;
    }
    #sidebar-new-query {
        height: 1;
    }
    #sidebar-query-list {
        height: 1fr;
        background: $surface;
        padding: 0 0 0 0;
    }
    #sidebar-notes-header {
        height: 1;
        width: 100%;
        padding: 0 1;
        margin-top: 1;
        align: left middle;
    }
    #sidebar-notes-kicker {
        color: $secondary;
        text-style: bold;
        height: 1;
        width: 1fr;
    }
    #sidebar-new-note {
        height: 1;
    }
    #sidebar-note-list {
        height: auto;
        max-height: 10;
        background: $surface;
        padding: 0 0 0 0;
    }
    .sidebar-note-menu {
        width: 3;
        height: 1;
        color: $secondary;
        text-style: bold;
        content-align: center middle;
        dock: right;
    }
    .sidebar-note-menu:hover {
        color: $foreground;
        background: $boost;
    }
    .sidebar-q-chevron {
        width: 2;
        height: 1;
        color: $secondary;
        content-align: center middle;
    }
    _SidebarQueryRow.-expanded .sidebar-q-chevron {
        color: $primary;
    }
    .sidebar-row {
        height: 100%;
        width: 100%;
    }
    .sidebar-jump-num {
        width: 3;
        height: 1;
        color: $warning;
        text-style: bold;
        content-align: center middle;
    }
    _SidebarQueryRow {
        height: 1;
        width: 100%;
        padding: 0 1;
        background: $panel;
        border-left: solid $panel;
        margin-bottom: 0;
    }
    _SidebarQueryRow:hover {
        background: $boost;
        border-left: solid $border-blurred;
    }
    _SidebarQueryRow.-active {
        background: $surface-active;
        border-left: solid $primary;
    }
    _SidebarQueryRow.-jump {
        background: $warning-muted;
        border-left: solid $warning;
    }
    .sidebar-q-title {
        height: 1;
        width: 1fr;
        color: $foreground;
        text-style: bold;
    }
    .sidebar-section {
        height: 1;
        width: 100%;
        color: $secondary;
        padding: 0 1 0 4;
        margin-top: 1;
    }
    .sidebar-section-strong {
        color: $primary;
        padding: 0 1 0 1;
        margin-top: 0;
        text-style: bold;
    }
    _SidebarResourceRow {
        height: 2;
        min-height: 2;
        max-height: 2;
        width: 100%;
        padding: 0 1;
        border-left: solid $surface;
    }
    _SidebarResourceRow:hover {
        background: $panel;
        border-left: solid $secondary;
    }
    _SidebarResourceRow.-jump {
        background: $warning-muted;
        border-left: solid $warning;
    }
    .sidebar-res-title {
        width: 1fr;
        height: 1;
        color: $foreground;
        content-align: left middle;
    }
    .sidebar-remove {
        width: 3;
        height: 1;
        color: $error;
        text-style: bold;
        content-align: center middle;
        dock: right;
    }
    .sidebar-remove:hover {
        color: $error;
        background: $error-muted;
    }
    .sidebar-remove.-armed {
        width: auto;
        min-width: 7;
        color: $error;
        background: $error-muted;
        text-style: bold;
        padding: 0 1;
    }
    _SidebarQueryRow .sidebar-remove {
        margin-top: 0;
    }
    _SidebarQueryRow.-armed-remove, _SidebarResourceRow.-armed-remove {
        background: $error-muted;
        border-left: solid $error;
    }
    .sidebar-query-menu {
        width: 3;
        height: 1;
        color: $secondary;
        text-style: bold;
        content-align: center middle;
        dock: right;
    }
    .sidebar-query-menu:hover {
        color: $foreground;
        background: $boost;
    }
    """

    _ARM_SECONDS = 2.5

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._jump_kind: Optional[JumpKind] = None
        self._jump_targets: list[Any] = []
        self._active_query_id: Optional[int] = None
        self._pending_queries: Optional[list[dict[str, Any]]] = None
        self._pending_notes: Optional[list[dict[str, Any]]] = None
        self._expanded_query_ids: set[int] = set()
        self._queries_running = False
        self._queries_token = 0
        self._notes_running = False
        self._notes_token = 0
        self._active_note_id: Optional[str] = None
        self._armed_remove: Optional[ArmedRemove] = None
        self._armed_timer: Optional[Timer] = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="sidebar-queries-header"):
            yield Label("Queries", id="sidebar-queries-kicker")
            yield ActionButton(
                "+ New",
                action_id="new_query",
                variant="ghost",
                id="sidebar-new-query",
            )
        yield VerticalScroll(id="sidebar-query-list")
        with Horizontal(id="sidebar-notes-header"):
            yield Label("Notes", id="sidebar-notes-kicker")
            yield ActionButton(
                "+ New",
                action_id="new_note",
                variant="ghost",
                id="sidebar-new-note",
            )
        yield VerticalScroll(id="sidebar-note-list")

    def watch_sidebar_collapsed(self, collapsed: bool) -> None:
        self.set_class(collapsed, "-collapsed")

    def activate_query(self, query_id: int) -> None:
        self.cancel_jump()
        self.clear_armed_remove()
        # Opening a query expands its membership under the row.
        self._expanded_query_ids.add(int(query_id))
        self.post_message(self.QuerySelected(query_id))

    def activate_note(self, note_id: str) -> None:
        self.cancel_jump()
        self.clear_armed_remove()
        self.post_message(self.NoteSelected(note_id))

    def open_note_menu(self, note_id: str, label: str) -> None:
        self.cancel_jump()
        self.clear_armed_remove()
        self.post_message(self.NoteMenu(note_id, label or ""))

    def toggle_query_expand(self, query_id: int) -> None:
        qid = int(query_id)
        if qid in self._expanded_query_ids:
            self._expanded_query_ids.discard(qid)
            expanded = False
        else:
            self._expanded_query_ids.add(qid)
            expanded = True
        self._queries_token += 1
        self.call_later(self._launch_refresh_queries)
        self.post_message(self.QueryExpandToggled(qid, expanded))

    def activate_resource(self, resource_type: str, resource_id: str) -> None:
        self.cancel_jump()
        self.clear_armed_remove()
        self.post_message(self.ResourceSelected(resource_type, resource_id))

    def open_query_menu(self, query_id: int, label: str) -> None:
        """··· control — contextual rename / delete (Shift+X still deletes)."""
        self.cancel_jump()
        self.clear_armed_remove()
        self.post_message(self.QueryMenu(int(query_id), label or ""))

    def remove_query(self, query_id: int) -> None:
        """Delete immediately — no arm / confirm step (keyboard path)."""
        self.cancel_jump()
        self.clear_armed_remove()
        self.post_message(self.QueryRemoved(int(query_id)))

    def on_action_button_pressed(self, event: ActionButton.Pressed) -> None:
        if event.button_id == "new_query":
            event.stop()
            self.post_message(self.NewQuery())
        elif event.button_id == "new_note":
            event.stop()
            self.post_message(self.NewNote())

    def remove_resource(self, resource_type: str, resource_id: str) -> None:
        """First ✕ arms the tile; second confirms remove (no modal)."""
        self.cancel_jump()
        key: ArmedRemove = ("resource", resource_type, resource_id)
        if self._armed_remove == key:
            self.clear_armed_remove()
            self.post_message(self.ResourceRemoved(resource_type, resource_id))
            return
        self._arm_remove(key)

    def clear_armed_remove(self) -> None:
        if self._armed_timer is not None:
            self._armed_timer.stop()
            self._armed_timer = None
        prev = self._armed_remove
        self._armed_remove = None
        if prev is not None:
            self._paint_armed_remove(prev, armed=False)

    def _arm_remove(self, key: ArmedRemove) -> None:
        if self._armed_remove is not None and self._armed_remove != key:
            self._paint_armed_remove(self._armed_remove, armed=False)
        self._armed_remove = key
        self._paint_armed_remove(key, armed=True)
        if self._armed_timer is not None:
            self._armed_timer.stop()
        self._armed_timer = self.set_timer(
            self._ARM_SECONDS, self.clear_armed_remove
        )

    def _paint_armed_remove(self, key: ArmedRemove, *, armed: bool) -> None:
        row: Optional[Static] = None
        if key[0] == "query":
            qid = int(key[1])
            for candidate in self.query(_SidebarQueryRow):
                if isinstance(candidate, _SidebarQueryRow) and candidate.query_id == qid:
                    row = candidate
                    break
        else:
            rtype, rid = key[1], key[2]
            # Prefer a removable (Saved) row when Active + Saved share an id.
            fallback: Optional[Static] = None
            for candidate in self.query(_SidebarResourceRow):
                if not (
                    isinstance(candidate, _SidebarResourceRow)
                    and candidate.resource_type == rtype
                    and candidate.resource_id == rid
                ):
                    continue
                if candidate.removable:
                    row = candidate
                    break
                if fallback is None:
                    fallback = candidate
            if row is None:
                row = fallback
        if row is None:
            return
        row.set_class(armed, "-armed-remove")
        try:
            btn = row.query_one(".sidebar-remove", Label)
        except Exception:  # noqa: BLE001
            return
        btn.set_class(armed, "-armed")
        btn.update("again" if armed else "✕")

    def handle_digit(self, digit: int) -> bool:
        """Pick a numbered jump target. Return True if consumed.

        Enter jump mode with ``Q`` / ``w`` first — digits alone do nothing.
        """
        if digit < 0 or digit > 9:
            return False
        if self._jump_kind is None:
            return False
        index = 10 if digit == 0 else digit
        return self.pick_jump(index)

    def start_jump(self, kind: JumpKind) -> None:
        if self.sidebar_collapsed:
            # Queries only render on Research; Data/History keep the sidebar hidden.
            try:
                self.app.notify(
                    "Queries live on the Research tab (R)",
                    severity="information",
                )
            except Exception:  # noqa: BLE001
                pass
            return
        # Workspace jump retired — both keys jump queries.
        kind = "queries"
        self._jump_kind = kind
        self.set_class(True, "-jump-queries")
        self._apply_jump_numbers()
        n = len(self._jump_targets)
        if n == 0:
            try:
                self.app.notify("No queries to jump to", severity="warning")
            except Exception:  # noqa: BLE001
                pass
            self.cancel_jump()
            return
        try:
            self.app.notify(
                f"Jump: press 1–{min(n, 9)} (Esc cancels)",
                timeout=3,
            )
        except Exception:  # noqa: BLE001
            pass

    def cancel_jump(self) -> bool:
        """Clear jump mode. Return True if a mode was active."""
        if self._jump_kind is None:
            return False
        self._jump_kind = None
        self.remove_class("-jump-queries")
        for row in self.query("_SidebarQueryRow"):
            if isinstance(row, _SidebarQueryRow):
                row.set_jump(None)
        self._jump_targets = []
        return True

    def pick_jump(self, index: int) -> bool:
        if self._jump_kind is None or index < 1:
            return False
        if index > len(self._jump_targets):
            try:
                self.app.notify(f"No item {index}", severity="warning")
            except Exception:  # noqa: BLE001
                pass
            return True
        target = self._jump_targets[index - 1]
        self.cancel_jump()
        if isinstance(target, _SidebarQueryRow):
            self.post_message(self.QuerySelected(target.query_id))
        return True

    def _apply_jump_numbers(self) -> None:
        self._jump_targets = []
        for row in self.query("_SidebarQueryRow"):
            if isinstance(row, _SidebarQueryRow):
                row.set_jump(None)
        if self._jump_kind == "queries":
            rows = [
                r
                for r in self.query_one(
                    "#sidebar-query-list", VerticalScroll
                ).children
                if isinstance(r, _SidebarQueryRow)
            ]
        else:
            return
        for i, row in enumerate(rows[:9], start=1):
            row.set_jump(i)
            self._jump_targets.append(row)

    def refresh_queries(
        self,
        queries: list[dict[str, Any]],
        *,
        active_query_id: Optional[int] = None,
    ) -> None:
        """Show all queries and the membership of expanded rows."""
        if self._active_query_id == active_query_id and self._pending_queries == queries:
            return
        if active_query_id is not None and active_query_id != self._active_query_id:
            self._expanded_query_ids.add(int(active_query_id))
        self._active_query_id = active_query_id
        self._pending_queries = list(queries)
        n = len(queries)
        try:
            self.query_one("#sidebar-queries-kicker", Label).update(
                f"Queries ({n})" if n else "Queries"
            )
        except Exception:  # noqa: BLE001
            pass
        self._queries_token += 1
        # Defer worker start until the app event loop is ready.
        self.call_later(self._launch_refresh_queries)

    def refresh_notes(
        self,
        notes: list[dict[str, Any]],
        *,
        active_note_id: Optional[str] = None,
    ) -> None:
        """Show Session notes under the Notes heading."""
        if self._active_note_id == active_note_id and self._pending_notes == notes:
            return
        self._active_note_id = active_note_id
        self._pending_notes = list(notes)
        n = len(notes)
        try:
            self.query_one("#sidebar-notes-kicker", Label).update(
                f"Notes ({n})" if n else "Notes"
            )
        except Exception:  # noqa: BLE001
            pass
        self._notes_token += 1
        self.call_later(self._launch_refresh_notes)

    def _launch_refresh_notes(self) -> None:
        if self.app is None or not self.is_mounted:
            return
        if getattr(self, "_pending_notes", None) is None:
            return
        if self._notes_running:
            return
        self._notes_running = True
        self.run_worker(
            self._refresh_notes_async,
            exclusive=False,
            group="sidebar-notes",
            name="sidebar-notes",
            exit_on_error=False,
        )

    async def _refresh_notes_async(self) -> None:
        try:
            while self.is_mounted:
                token = self._notes_token
                notes = getattr(self, "_pending_notes", None)
                if notes is None:
                    return
                listing = self.query_one("#sidebar-note-list", VerticalScroll)
                await listing.remove_children()
                if not self.is_mounted:
                    return
                if token != self._notes_token:
                    continue
                widgets = [
                    _SidebarNoteRow(
                        str(note["id"]),
                        str(note.get("title") or note["id"]),
                        active=self._active_note_id == note["id"],
                    )
                    for note in notes
                ]
                if widgets:
                    await listing.mount(*widgets)
                if token == self._notes_token:
                    return
        finally:
            self._notes_running = False

    def _launch_refresh_queries(self) -> None:
        if self.app is None or not self.is_mounted:
            return
        if getattr(self, "_pending_queries", None) is None:
            return
        if self._queries_running:
            return
        # Guard before scheduling so overlapping call_later can't triple-mount.
        self._queries_running = True
        # Never exclusive-cancel DOM work — cancel mid-remove can blank-quit.
        self.run_worker(
            self._refresh_queries_async,
            exclusive=False,
            group="sidebar-queries",
            name="sidebar-queries",
            exit_on_error=False,
        )

    def _append_query_membership(
        self,
        widgets: list[Static],
        q: dict[str, Any],
    ) -> None:
        qid = int(q["id"])
        entities = list(q.get("entities") or [])
        metrics = list(q.get("metrics") or [])
        series = list(q.get("series") or [])

        def _kind(
            title: str, kind: str, rows: list[tuple[str, str]]
        ) -> None:
            count = f"{title} ({len(rows)})" if rows else title
            widgets.append(
                _SidebarActiveKindHeader(count, kind, query_id=qid)
            )
            if not rows:
                widgets.append(_SidebarActiveEmpty())
                return
            for rid, label in rows:
                widgets.append(
                    _SidebarActiveItem(kind, rid, label or rid, query_id=qid)
                )

        _kind("Entities", "entity", entities)
        _kind("Metrics", "metric", metrics)
        _kind("Series", "series", series)

    async def _refresh_queries_async(self) -> None:
        try:
            while self.is_mounted:
                token = self._queries_token
                queries = getattr(self, "_pending_queries", None)
                if queries is None:
                    return
                # Dom rebuild drops query ✕ widgets — drop an armed query only.
                if self._armed_remove and self._armed_remove[0] == "query":
                    self.clear_armed_remove()
                active_query_id = self._active_query_id
                listing = self.query_one("#sidebar-query-list", VerticalScroll)
                await listing.remove_children()
                if not self.is_mounted:
                    return
                if token != self._queries_token:
                    continue
                self._expanded_query_ids.intersection_update(
                    int(q["id"]) for q in queries
                )
                widgets: list[Static] = []
                for q in queries:
                    qid = int(q["id"])
                    label = str(q.get("name") or f"Query {qid}")
                    expanded = qid in self._expanded_query_ids
                    widgets.append(
                        _SidebarQueryRow(
                            qid,
                            label,
                            active=active_query_id == qid,
                            expanded=expanded,
                        )
                    )
                    if expanded:
                        self._append_query_membership(widgets, q)

                if widgets:
                    await listing.mount(*widgets)
                if self._jump_kind == "queries":
                    self._apply_jump_numbers()
                if token == self._queries_token:
                    return
        finally:
            self._queries_running = False
