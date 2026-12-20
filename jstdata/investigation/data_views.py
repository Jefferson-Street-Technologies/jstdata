"""Local SQLite persistence for Data minor-tab views.

These views are workstation state, not Session or Investigation content.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

from ..ops.logstore import default_db_path
from .shell.tabs import MinorTab

_SKIP_PAYLOAD_KEYS = frozenset({"rows"})


def _connect(app_dir: Optional[Path]) -> sqlite3.Connection:
    path = default_db_path(app_dir=app_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS data_views (
            session_id TEXT NOT NULL,
            tab_id TEXT NOT NULL,
            label TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            position INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (session_id, tab_id)
        )
        """
    )
    return conn


def _payload_for_store(payload: dict[str, Any] | None) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in (payload or {}).items():
        if key in _SKIP_PAYLOAD_KEYS:
            continue
        if key == "config" and hasattr(value, "to_dict"):
            value = value.to_dict()
        try:
            json.dumps(value)
        except TypeError:
            continue
        clean[key] = value
    return clean


def save_data_views(
    session_id: str,
    tabs: list[MinorTab],
    active_id: Optional[str],
    *,
    app_dir: Optional[Path] = None,
) -> None:
    """Replace the saved Data views for one Session."""
    rows = [
        tab
        for tab in tabs
        if tab.kind != "hub" and tab.id != "data-hub"
    ]
    conn = _connect(app_dir)
    try:
        conn.execute("DELETE FROM data_views WHERE session_id = ?", (session_id,))
        for position, tab in enumerate(rows):
            conn.execute(
                """
                INSERT INTO data_views(
                    session_id, tab_id, label, kind, payload_json, position, active
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    tab.id,
                    tab.label,
                    tab.kind,
                    json.dumps(_payload_for_store(tab.payload), sort_keys=True),
                    position,
                    1 if tab.id == active_id else 0,
                ),
            )
        if active_id == "data-hub" or not rows:
            conn.execute(
                """
                INSERT INTO data_views(
                    session_id, tab_id, label, kind, payload_json, position, active
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, "data-hub", "Catalog", "hub", "{}", -1, 1),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def migrate_observation_tabs(
    tabs: list[MinorTab],
    active_id: Optional[str],
) -> tuple[list[MinorTab], Optional[str]]:
    """Fold legacy observation tabs into the matching entity or metric page."""
    migrated: list[MinorTab] = []
    by_id: dict[str, MinorTab] = {}
    new_active = active_id
    for tab in tabs:
        kind = str((tab.payload or {}).get("kind") or "")
        resource_id = str((tab.payload or {}).get("id") or "")
        if tab.kind == "observations" and kind in {"entity", "metric"} and resource_id:
            tab_id = f"{kind}:{resource_id}"
            if tab.id == active_id:
                new_active = tab_id
            existing = by_id.get(tab_id)
            if existing is not None:
                existing.payload["pane"] = "observations"
                continue
            folded = MinorTab(
                id=tab_id,
                label=tab.label,
                kind=kind,
                payload={"id": resource_id, "pane": "observations"},
            )
            migrated.append(folded)
            by_id[tab_id] = folded
            continue
        if tab.id in by_id:
            if tab.kind == "observations" or (tab.payload or {}).get("pane") == "observations":
                by_id[tab.id].payload["pane"] = "observations"
            continue
        migrated.append(tab)
        by_id[tab.id] = tab
    return migrated, new_active


def load_data_views(
    session_id: str,
    *,
    app_dir: Optional[Path] = None,
) -> tuple[list[MinorTab], Optional[str]]:
    """Return saved Data views and the active tab id, if any."""
    conn = _connect(app_dir)
    try:
        rows = conn.execute(
            """
            SELECT tab_id, label, kind, payload_json, active
            FROM data_views
            WHERE session_id = ?
            ORDER BY position ASC, tab_id ASC
            """,
            (session_id,),
        ).fetchall()
    finally:
        conn.close()
    tabs: list[MinorTab] = []
    active_id: Optional[str] = None
    for row in rows:
        if row["active"]:
            active_id = str(row["tab_id"])
        if row["kind"] == "hub" or row["tab_id"] == "data-hub":
            continue
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        tabs.append(
            MinorTab(
                id=str(row["tab_id"]),
                label=str(row["label"]),
                kind=str(row["kind"]),
                payload=payload,
            )
        )
    return tabs, active_id
