"""Session note mutations and one-level Session undo (Milestone 5 thin)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Sequence

from ..investigation.analytical import ObservationCite
from ..investigation.session import Note
from ..investigation.session_store import (
    load_session,
    restore_session_from_backup,
    save_session,
    session_backup_path,
)
from .result import OperationError
from .runner import run_operation
from .targeting import resolve_target


def _session_id_from_target(target) -> str:
    if target.session_id:
        return target.session_id
    if target.investigation_id:
        return target.investigation_id
    return target.project_id


def note_add(
    *,
    title: Optional[str] = None,
    text: str = "",
    series: Optional[Sequence[str]] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    citations: Optional[Sequence[ObservationCite]] = None,
    query_id: Optional[int] = None,
    analytical_config_id: Optional[str] = None,
    source: Optional[str] = None,
    project: Optional[str] = None,
    investigation: Optional[str] = None,
    app_dir: Optional[Path] = None,
):
    """Create a Session note and log ``note.add``."""
    target = resolve_target(
        project=project,
        investigation=investigation,
        app_dir=app_dir,
        require=True,
    )
    assert target is not None
    sid = _session_id_from_target(target)
    body = (text or "").strip()
    if not body:
        raise OperationError("note.add requires non-empty text.")
    pin = (analytical_config_id or "").strip() or None

    def _run():
        session = load_session(sid, app_dir=app_dir)
        if pin is not None and pin not in session.analytical_configs:
            raise OperationError(
                f"analytical_config_id {pin!r} not found in Session."
            )
        note_id = session.next_note_id()
        note = Note(
            id=note_id,
            title=title,
            text=body,
            query_id=query_id,
            analytical_config_id=pin,
            series=list(series or []),
            from_=from_,
            to=to,
            citations=list(citations or []),
            source=source,
        )
        session.notes[note_id] = note
        save_session(session, app_dir=app_dir)
        return {"note_id": note_id, "note": note.to_dict(), "session_id": sid}

    return run_operation(
        "note.add",
        _run,
        inputs={
            "title": title,
            "text": body[:200],
            "series": list(series or []),
            "from": from_,
            "to": to,
            "analytical_config_id": pin,
        },
        target=target,
        app_dir=app_dir,
        use_cache=False,
    )


def note_edit(
    note_id: str,
    *,
    title: Optional[str] = None,
    text: str = "",
    series: Optional[Sequence[str]] = None,
    from_: Optional[str] = None,
    to: Optional[str] = None,
    citations: Optional[Sequence[ObservationCite]] = None,
    query_id: Optional[int] = None,
    analytical_config_id: Optional[str] = None,
    source: Optional[str] = None,
    project: Optional[str] = None,
    investigation: Optional[str] = None,
    app_dir: Optional[Path] = None,
):
    """Replace a Session note and log ``note.edit``."""
    target = resolve_target(
        project=project,
        investigation=investigation,
        app_dir=app_dir,
        require=True,
    )
    assert target is not None
    sid = _session_id_from_target(target)
    body = (text or "").strip()
    if not body:
        raise OperationError("note.edit requires non-empty text.")
    pin = (analytical_config_id or "").strip() or None

    def _run():
        session = load_session(sid, app_dir=app_dir)
        if note_id not in session.notes:
            raise OperationError(f"Note {note_id!r} not found.")
        if pin is not None and pin not in session.analytical_configs:
            raise OperationError(
                f"analytical_config_id {pin!r} not found in Session."
            )
        note = Note(
            id=note_id,
            title=title,
            text=body,
            query_id=query_id,
            analytical_config_id=pin,
            series=list(series or []),
            from_=from_,
            to=to,
            citations=list(citations or []),
            source=source,
        )
        session.notes[note_id] = note
        save_session(session, app_dir=app_dir)
        return {"note_id": note_id, "note": note.to_dict(), "session_id": sid}

    return run_operation(
        "note.edit",
        _run,
        inputs={
            "note_id": note_id,
            "title": title,
            "text": body[:200],
            "analytical_config_id": pin,
        },
        target=target,
        app_dir=app_dir,
        use_cache=False,
    )


def session_undo(
    *,
    project: Optional[str] = None,
    investigation: Optional[str] = None,
    app_dir: Optional[Path] = None,
):
    """One-level undo: restore ``session.yaml`` from ``session.yaml.bak``."""
    target = resolve_target(
        project=project,
        investigation=investigation,
        app_dir=app_dir,
        require=True,
    )
    assert target is not None
    sid = _session_id_from_target(target)
    bak = session_backup_path(sid, app_dir=app_dir)
    if not bak.is_file():
        raise OperationError(
            f"No Session backup to undo for {sid!r} "
            "(only one undo level after a save)."
        )

    def _run():
        session = restore_session_from_backup(sid, app_dir=app_dir)
        return {
            "session_id": sid,
            "note_ids": sorted(session.notes),
            "analytical_config_ids": sorted(session.analytical_configs),
        }

    return run_operation(
        "session.undo",
        _run,
        inputs={"session_id": sid},
        target=target,
        app_dir=app_dir,
        use_cache=False,
    )
