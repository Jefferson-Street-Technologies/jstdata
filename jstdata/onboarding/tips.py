"""Contextual tips: a short tip per screen saying what you can do there.

Shown outside tutorials (the coach bar takes over during one). Keyed off the
same :class:`CoachSnapshot` the coach uses, so screens need no hooks. Write
each tip as instructions: name the key in quotes and say what it does
(``Press "2" to open Search``). Avoid ``[...]``; Textual parses it as markup.
"""

from __future__ import annotations

from .tutorials import CoachSnapshot

_TYPING = (
    'You\'re typing in a text box. Press "Enter" to jump to the results, or '
    '"Esc" to leave the box so the other keys work again.'
)

_HOME = {
    None: (
        'Press "/" to search, "Q" to jump Queries. '
        '"t" opens tutorials.'
    ),
    "recent": (
        'These are the newest filings and data releases. Press "j"/"k" to move '
        'and "Enter" to open one.'
    ),
    "search": (
        'Press "Space" to collect onto the query, or "Enter" to open it. '
        'Press "/" to search again.'
    ),
    "actions": (
        'Views in this investigation. Press "Enter" to reopen one.'
    ),
    "queries": (
        'One draft lives in the sidebar. Press "s" to save it into the report.'
    ),
}

_SCREENS = {
    "ResearchOverview": (
        'Press "N" to start a query, or choose one in the query rail. '
        'Press ":" to add Notes or queries to the Investigation.'
    ),
    "ResearchRootScreen": (
        'Overview. Press "N" for a new query. '
        '"Q" jumps queries; "/" searches.'
    ),
    "MetricScreen": (
        'Tab switches Definition / Observations / Entities / Releases. "Enter" on an entity opens '
        'a Data view; on a release opens that filing. "f" filters. '
        'Press "a" or Add to query to put this metric on a query.'
    ),
    "EntityScreen": (
        'Tab switches Metrics / Observations / Relationships / Releases. "Enter" on a metric opens '
        'a Data view; on a release opens that filing. "f" filters metrics. '
        'Press "a" or Add to query to put this entity on a query.'
    ),
    "MetricsScreen": (
        'Press "r" to load metrics. "Space" adds to a query; "Enter" opens one.'
    ),
    "QueryScreen": (
        'Legacy chart workbench. Prefer Research tables: open a query from the '
        'sidebar for TS/CS/MM kinds.'
    ),
    "SeriesScreen": (
        'Press "Enter" to create a query for this series. Use "m" or "e" for metadata.'
    ),
    "TableScreen": (
        'The view updates when selections change. Use the CS/TS/MM controls for layout. '
        'Press "s" to save the view as a Note.'
    ),
    "NotesScreen": (
        'Press "n" for a new note. Cites are series/time filters, not value snapshots. '
        'Press "Enter" to open its view or "e" to edit the same Note.'
    ),
    "DataHubScreen": (
        'Entities, Metrics, and Releases are the catalog tabs. Press "e", "m", or "l" '
        'to switch, and "Enter" to open a tile. Press "/" to search. '
        'Use Previous and Next to move through the list.'
    ),
    "LatestObservationsScreen": (
        'Click a column heading to sort. "Esc" returns to the catalog.'
    ),
    "LatestObservationsPanel": (
        'Click a column heading to sort the latest observations.'
    ),
    "HistoryScreen": (
        'Activity trail for this Session — no query list here. Press "u" to undo '
        'the last save; "a" filters actors; "r" reruns a data request.'
    ),
    "ReleaseScreen": (
        'Press "r" to load this release\'s details.'
    ),
    "WorkspaceScreen": (
        'Press "/" to search and collect onto the active query.'
    ),
    "DiscoverScreen": (
        '"Enter" previews numbers; "Space" collects onto the query; "/" filters.'
    ),
    "RankScreen": (
        'Highlight a metric to rank by it, then "Enter" on a row to collect.'
    ),
    "WorkspaceDrawer": (
        'Press "Esc", then "Q" for queries.'
    ),
    "SearchDrawer": (
        'Type to search. "Space" adds to a query (on Data, pick which); "Esc" closes.'
    ),
    "QueryPickDrawer": (
        'Choose which query gets this resource, or "n" / New query. "Esc" cancels.'
    ),
    "CommandPalette": (
        'Type a command and press "Enter". "tips on" restores contextual tips. '
        '"Esc" closes.'
    ),
}

_FALLBACK = (
    'Press "/" to search, "Q" to jump queries, "Ctrl+o" to go back, '
    '":" for commands, or "?" for keys.'
)


# Where "next step" nudges replace the screen tip: places you collect from.
_NUDGE_SCREENS = frozenset({"HomeScreen", "SearchDrawer", "WorkspaceDrawer", "WorkspaceScreen"})


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def next_step_nudge(snap: CoachSnapshot) -> str | None:
    """Suggest the next thing to collect onto the query."""
    n_ent, n_met = len(snap.entities), len(snap.metrics)
    in_search = snap.screen == "HomeScreen" and snap.home_dest == "search"
    if in_search:
        # "/" keeps the previous query in the box; say how to clear it.
        search_how = 'press "/" then "Ctrl+U" to clear the box'
    elif snap.screen == "HomeScreen":
        search_how = 'press "2" to open Search'
    else:
        search_how = 'press "/"'

    if n_ent >= 2 and n_met == 0:
        return (
            f"You've collected {_count(n_ent, 'entity', 'entities')}. "
            f"Next, add a metric to compare them on: {search_how}, type a measure "
            'such as revenue or GDP, then "Space" on a METRIC row ("f" shows only metrics).'
        )
    if n_met >= 1 and n_ent == 0:
        return (
            f"You've collected {_count(n_met, 'metric', 'metrics')}. Next, add the "
            f"companies or countries to compare: {search_how}, type a name, then "
            '"Space" to add it. Or open the metric and press "r" to list who reports it.'
        )
    if n_met >= 1 and n_ent >= 1 and snap.query_count == 0 and snap.screen == "HomeScreen":
        have = (
            f"You have {_count(n_met, 'metric', 'metrics')} and "
            f"{_count(n_ent, 'entity', 'entities')}, enough to compare."
        )
        if snap.home_dest == "queries":
            return f'{have} Press "c" to open the draft as a Research table.'
        if snap.home_dest == "search":
            return (
                f'{have} Keep adding with "Space", or press "Q" for Queries '
                "and open the draft."
            )
        return f'{have} Press "Q" to open Queries and review the draft.'
    return None


def tip_for(snap: CoachSnapshot) -> str:
    """The tip for what's on screen right now."""
    if snap.focus_in_input and snap.screen != "CommandPalette":
        return _TYPING
    if snap.screen in _NUDGE_SCREENS:
        nudge = next_step_nudge(snap)
        if nudge:
            return nudge
    if snap.screen == "HomeScreen":
        return _HOME.get(snap.home_dest, _HOME[None])
    return _SCREENS.get(snap.screen, _FALLBACK)
