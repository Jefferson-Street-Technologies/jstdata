"""Session shell major/minor tab model (Milestone 2–3)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

MajorTab = Literal["data", "research", "history"]
MAJOR_ORDER: tuple[MajorTab, ...] = ("data", "research", "history")
MAJOR_LABELS: dict[MajorTab, str] = {
    "data": "Data",
    "research": "Research",
    "history": "History",
}
MAX_MINOR_TABS = 9


@dataclass
class MinorTab:
    """One minor tab under Data or Research."""

    id: str
    label: str
    kind: str  # hub | entity | metric | release | query | action | overview
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class ShellTabState:
    """In-memory tab chrome for one Session (not persisted in M2)."""

    major: MajorTab = "research"
    minors: dict[MajorTab, list[MinorTab]] = field(
        default_factory=lambda: {
            "data": [],
            "research": [],
            "history": [],
        }
    )
    active_minor: dict[MajorTab, Optional[str]] = field(
        default_factory=lambda: {
            "data": None,
            "research": None,
            "history": None,
        }
    )

    def ensure_data_hub(self) -> MinorTab:
        tabs = self.minors["data"]
        for tab in tabs:
            if tab.kind == "hub":
                return tab
        hub = MinorTab(id="data-hub", label="Data", kind="hub")
        tabs.insert(0, hub)
        if self.active_minor["data"] is None:
            self.active_minor["data"] = hub.id
        return hub

    def ensure_research_overview(self) -> MinorTab:
        tabs = self.minors["research"]
        for tab in tabs:
            if tab.kind == "overview":
                return tab
        overview = MinorTab(id="research-overview", label="Overview", kind="overview")
        tabs.insert(0, overview)
        if self.active_minor["research"] is None:
            self.active_minor["research"] = overview.id
        return overview

    def ensure_research_table(self) -> MinorTab:
        """Sticky table-first analytical surface under Research."""
        tabs = self.minors["research"]
        for tab in tabs:
            if tab.kind == "table":
                return tab
        # Place Table after Overview when present.
        table = MinorTab(id="research-table", label="Table", kind="table")
        insert_at = 0
        for i, tab in enumerate(tabs):
            if tab.kind == "overview":
                insert_at = i + 1
                break
        tabs.insert(insert_at, table)
        # Prefer Table as the default Research landing (table-first).
        if self.active_minor["research"] in {None, "research-overview"}:
            self.active_minor["research"] = table.id
        return table

    def list_minors(self, major: Optional[MajorTab] = None) -> list[MinorTab]:
        key = major or self.major
        return list(self.minors.get(key, []))

    def active_id(self, major: Optional[MajorTab] = None) -> Optional[str]:
        key = major or self.major
        return self.active_minor.get(key)

    def get(self, tab_id: str, *, major: Optional[MajorTab] = None) -> Optional[MinorTab]:
        for tab in self.list_minors(major):
            if tab.id == tab_id:
                return tab
        return None

    def select_minor(self, tab_id: str, *, major: Optional[MajorTab] = None) -> bool:
        key = major or self.major
        if self.get(tab_id, major=key) is None:
            return False
        self.active_minor[key] = tab_id
        return True

    def select_minor_index(self, index: int, *, major: Optional[MajorTab] = None) -> Optional[MinorTab]:
        """1-based index into the current minor strip (max 9)."""
        tabs = self.list_minors(major)[:MAX_MINOR_TABS]
        if index < 1 or index > len(tabs):
            return None
        tab = tabs[index - 1]
        self.active_minor[major or self.major] = tab.id
        return tab

    def add_minor(
        self,
        tab: MinorTab,
        *,
        major: MajorTab,
        activate: bool = True,
    ) -> MinorTab:
        tabs = self.minors[major]
        for existing in tabs:
            if existing.id == tab.id:
                if activate:
                    self.active_minor[major] = existing.id
                return existing
        if len(tabs) >= MAX_MINOR_TABS:
            # Drop oldest non-hub/overview to make room.
            for i, existing in enumerate(tabs):
                if existing.kind not in {"hub", "overview"}:
                    tabs.pop(i)
                    break
            else:
                raise ValueError(f"Minor tab limit ({MAX_MINOR_TABS}) reached.")
        tabs.append(tab)
        if activate:
            self.active_minor[major] = tab.id
        return tab

    def close_minor(self, tab_id: str, *, major: Optional[MajorTab] = None) -> Optional[str]:
        key = major or self.major
        tabs = self.minors[key]
        idx = next((i for i, t in enumerate(tabs) if t.id == tab_id), None)
        if idx is None:
            return None
        removed = tabs.pop(idx)
        if removed.kind in {"hub", "overview", "table"} and not any(
            t.kind == removed.kind for t in tabs
        ):
            # Never leave Data/Research without sticky landing tabs.
            if removed.kind == "hub":
                tabs.insert(0, MinorTab(id="data-hub", label="Data", kind="hub"))
            elif removed.kind == "overview":
                tabs.insert(
                    0,
                    MinorTab(
                        id="research-overview",
                        label="Overview",
                        kind="overview",
                    ),
                )
            else:
                self.ensure_research_table()
        if self.active_minor[key] == tab_id:
            if tabs:
                pick = tabs[min(idx, len(tabs) - 1)]
                self.active_minor[key] = pick.id
            else:
                self.active_minor[key] = None
        return self.active_minor[key]

    def pane_order_labels(self) -> tuple[list[str], dict[str, str], Optional[str]]:
        """Values for PaneBar.set_tabs under the active major tab."""
        if self.major == "history":
            return [], {}, None
        tabs = self.list_minors()[:MAX_MINOR_TABS]
        order = [t.id for t in tabs]
        labels = {t.id: t.label for t in tabs}
        return order, labels, self.active_id()
