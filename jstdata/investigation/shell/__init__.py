"""Persistent research shell chrome (header, tabs, sidebar)."""

from .tabs import (
    MAJOR_LABELS,
    MAJOR_ORDER,
    MAX_MINOR_TABS,
    MajorTab,
    MinorTab,
    ShellTabState,
)
from .widgets import MajorTabBar, PaneBar, ProjectHeader, ResearchSidebar, TabBar

__all__ = [
    "MAJOR_LABELS",
    "MAJOR_ORDER",
    "MAX_MINOR_TABS",
    "MajorTab",
    "MajorTabBar",
    "MinorTab",
    "PaneBar",
    "ProjectHeader",
    "ResearchSidebar",
    "ShellTabState",
    "TabBar",
]
