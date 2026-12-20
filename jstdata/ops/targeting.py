"""Explicit project / investigation targeting for research ops."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..investigation.active import try_load_active
from ..investigation.model import Investigation, InvestigationError
from ..investigation.project_store import (
    find_investigation_project,
    load_project,
    load_project_investigation,
)
from ..investigation.session_store import (
    find_session_for_investigation,
    load_session,
    session_exists,
)
from .result import OperationError

active_session_override: ContextVar[Optional[str]] = ContextVar(
    "jst_session_target", default=None
)


@dataclass(frozen=True)
class ResearchTarget:
    project_id: str
    investigation_id: str
    investigation: Optional[Investigation]
    session_id: Optional[str] = None


def resolve_target(
    *,
    project: Optional[str] = None,
    investigation: Optional[str] = None,
    app_dir: Optional[Path] = None,
    require: bool = True,
) -> Optional[ResearchTarget]:
    """Resolve ``--project`` / ``--investigation``, or the active context.

    After Session migration, ``project`` / ``investigation`` often equal the
    session id. Agents should still pass explicit flags. Bare human CLIs may
    fall back to ``.active.yaml``. When ``require`` is False and nothing is
    targeted, returns None (discovery ops that don't need research state).
    """
    session_id: Optional[str] = active_session_override.get()
    if session_id is not None:
        if project is not None or investigation is not None:
            raise OperationError("Use --session or legacy targeting flags, not both.")
        if not session_exists(session_id, app_dir=app_dir):
            raise OperationError(f"Unknown Session {session_id!r}.")
        # A caller explicitly using the new interface always gets canonical
        # event IDs, irrespective of how this Session was imported.
        session = load_session(session_id, app_dir=app_dir)
        return ResearchTarget(session_id, session_id, session.to_investigation(), session_id)
    if project is None and investigation is None:
        active = try_load_active(app_dir=app_dir)
        if active is None:
            if require:
                raise OperationError(
                    "No project/investigation targeted. Pass --project and "
                    "--investigation, or run `jst open <project>` first."
                )
            return None
        project = active.project
        investigation = active.investigation
        session_id = active.session
        if project is None and investigation:
            project = find_investigation_project(investigation, app_dir=app_dir)

    # Resolve exact import lineage when a legacy project is specified, so
    # similarly named tabs in different projects never share a write target.
    candidate = session_id
    if candidate is None and investigation:
        candidate = find_session_for_investigation(investigation, project_id=project, app_dir=app_dir)
    if candidate is None and not investigation and project and session_exists(project, app_dir=app_dir):
        candidate = project
    if candidate and session_exists(candidate, app_dir=app_dir):
        try:
            session = load_session(candidate, app_dir=app_dir)
        except InvestigationError as exc:
            if require:
                raise OperationError(str(exc)) from exc
            return None
        inv = session.to_investigation()
        pid = project or (session.migrated_from or {}).get("project") or session.id
        iid = (
            investigation
            or (session.migrated_from or {}).get("investigation")
            or session.id
        )
        return ResearchTarget(
            project_id=pid,
            investigation_id=iid,
            investigation=inv,
            session_id=session.id,
        )

    if investigation is None and project is not None:
        try:
            proj = load_project(project, app_dir=app_dir)
        except InvestigationError as exc:
            raise OperationError(str(exc)) from exc
        investigation = proj.investigations[0]
    if project is None and investigation is not None:
        project = find_investigation_project(investigation, app_dir=app_dir)

    if not project or not investigation:
        if require:
            raise OperationError(
                "Could not resolve project/investigation. Pass --project and "
                "--investigation explicitly."
            )
        return None

    try:
        inv = load_project_investigation(
            project, investigation, app_dir=app_dir
        )
    except InvestigationError as exc:
        if require:
            raise OperationError(str(exc)) from exc
        # Stale .active.yaml or tests with isolated app_dir — discovery ops
        # can proceed without a research target.
        return None
    return ResearchTarget(
        project_id=project,
        investigation_id=investigation,
        investigation=inv,
        session_id=find_session_for_investigation(
            investigation, project_id=project, app_dir=app_dir
        ),
    )
