"""Investigation domain API (create/load + V1 mutation helpers).

CLI and (later) TUI command mode call into this module rather than
manipulating YAML ad hoc.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from ..client import JSTDataClient

from .active import ActiveContext, load_active, save_active, try_load_active
from .bootstrap import ensure_bootstrap
from .model import (
    DEFAULT_WORKSPACE_ID,
    Action,
    Investigation,
    InvestigationError,
    Query,
    ResearchContext,
    ROOT_ACTION_ID,
    Workspace,
)
from .project import Project
from .project_store import (
    add_investigation_to_project,
    create_project_with_investigation,
    find_investigation_project,
    list_all_investigations,
    list_projects,
    load_project,
    load_project_investigation,
    project_exists,
    save_project_investigation,
)
from .session import Session
from .session_store import (
    create_session,
    find_session_for_investigation,
    list_sessions,
    load_session,
    persist_investigation_as_session,
    save_session,
    session_exists,
    try_load_session,
)
from .store import (
    list_investigations,
    validate_investigation_id,
)


def _inv_root(app_dir: Optional[Path]) -> Optional[Path]:
    """Legacy flat investigations root (tests / direct store callers)."""
    return None if app_dir is None else app_dir / "investigations"


def _resolve_project_for_investigation(
    investigation_id: str, *, app_dir: Optional[Path] = None
) -> str:
    pid = find_investigation_project(investigation_id, app_dir=app_dir)
    if pid is not None:
        return pid
    # Late-arriving legacy flat YAML (written after an earlier bootstrap).
    from .project_store import migrate_legacy_investigations

    migrate_legacy_investigations(app_dir=app_dir)
    pid = find_investigation_project(investigation_id, app_dir=app_dir)
    if pid is None:
        raise InvestigationError(
            f"Investigation {investigation_id!r} not found in any project."
        )
    return pid


def create_investigation(
    investigation_id: Optional[str] = None,
    *,
    title: Optional[str] = None,
    notes: Optional[str] = None,
    app_dir: Optional[Path] = None,
    activate: bool = True,
    open_tui: bool = False,
    project_id: Optional[str] = None,
) -> Investigation:
    """Create a Session (and a 1:1 project mirror for legacy tooling).

    Without ``project_id``, creates a new Session. When ``investigation_id`` is
    provided it becomes the session id. Title defaults to ``Untitled`` for
    generated ids. ``open_tui`` is ignored here — the CLI launches the host.

    Passing ``project_id`` still appends a legacy investigation tab and also
    materializes a Session for that tab.
    """
    ensure_bootstrap(app_dir=app_dir)

    if project_id is not None:
        from .session_store import allocate_session_id

        inv = add_investigation_to_project(
            project_id,
            investigation_id=investigation_id,
            title=title,
            notes=notes,
            app_dir=app_dir,
        )
        sid = inv.id
        if session_exists(sid, app_dir=app_dir):
            sid = allocate_session_id(
                preferred=f"{project_id}-{inv.id}", app_dir=app_dir
            )
        session = Session.from_investigation(
            inv,
            session_id=sid,
            migrated_from={"project": project_id, "investigation": inv.id},
        )
        save_session(session, app_dir=app_dir)
        if activate:
            set_active(
                inv.id,
                project=project_id,
                session=session.id,
                workspace=DEFAULT_WORKSPACE_ID,
                action=ROOT_ACTION_ID,
                app_dir=app_dir,
            )
        return inv

    from .project_store import slugify_title
    from .session_store import allocate_session_id

    if investigation_id is None:
        if title is None:
            title = "Untitled"
        preferred = slugify_title(title) if title else None
        sid = allocate_session_id(preferred=preferred, app_dir=app_dir)
    else:
        validate_investigation_id(investigation_id)
        if session_exists(investigation_id, app_dir=app_dir):
            raise InvestigationError(
                f"Session {investigation_id!r} already exists."
            )
        if find_investigation_project(investigation_id, app_dir=app_dir):
            raise InvestigationError(
                f"Investigation {investigation_id!r} already exists."
            )
        if project_exists(investigation_id, app_dir=app_dir):
            raise InvestigationError(
                f"Project {investigation_id!r} already exists."
            )
        sid = investigation_id

    session = create_session(
        sid,
        title=title or sid,
        description=notes,
        app_dir=app_dir,
    )
    inv = session.to_investigation()
    # Mirror 1:1 project for publish/clone paths not yet fully session-aware.
    if not project_exists(sid, app_dir=app_dir):
        create_project_with_investigation(
            project_id=sid,
            title=title or sid,
            notes=notes,
            investigation_id=sid,
            investigation_title=title or sid,
            app_dir=app_dir,
        )
    persist_investigation_as_session(inv, app_dir=app_dir)

    if activate:
        set_active(
            inv.id,
            project=sid,
            session=sid,
            workspace=DEFAULT_WORKSPACE_ID,
            action=ROOT_ACTION_ID,
            app_dir=app_dir,
        )
    return inv


def open_investigation(
    investigation_id: str,
    *,
    app_dir: Optional[Path] = None,
    activate: bool = True,
    project_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Investigation:
    """Load a Session (preferred) or legacy investigation; optionally activate."""
    ensure_bootstrap(app_dir=app_dir)

    # Prefer explicit session, then session id == argument, then lineage.
    sid = session_id
    if sid is None and session_exists(investigation_id, app_dir=app_dir):
        sid = investigation_id
    if sid is None:
        sid = find_session_for_investigation(
            investigation_id, app_dir=app_dir
        )

    if sid is not None:
        session = load_session(sid, app_dir=app_dir)
        inv = session.to_investigation()
        if activate:
            current = try_load_active(app_dir=app_dir)
            workspace = DEFAULT_WORKSPACE_ID
            action = ROOT_ACTION_ID
            if current and (
                current.session == sid or current.investigation == inv.id
            ):
                workspace = current.workspace
                action = (
                    current.action
                    if current.action in inv.actions
                    else ROOT_ACTION_ID
                )
            set_active(
                inv.id,
                project=project_id
                or (session.migrated_from or {}).get("project")
                or sid,
                session=sid,
                workspace=workspace,
                action=action,
                app_dir=app_dir,
            )
        return inv

    # Allow ``jst open <project-id>``: open the first investigation in the project.
    if project_id is None and project_exists(investigation_id, app_dir=app_dir):
        project = load_project(investigation_id, app_dir=app_dir)
        project_id = project.id
        investigation_id = project.investigations[0]

    if project_id is None:
        project_id = _resolve_project_for_investigation(
            investigation_id, app_dir=app_dir
        )

    inv = load_project_investigation(
        project_id, investigation_id, app_dir=app_dir
    )
    if activate:
        current = try_load_active(app_dir=app_dir)
        workspace = DEFAULT_WORKSPACE_ID
        action = ROOT_ACTION_ID
        if (
            current
            and current.investigation == investigation_id
            and (current.project is None or current.project == project_id)
        ):
            if current.action in inv.actions:
                action = current.action
        set_active(
            investigation_id,
            project=project_id,
            session=find_session_for_investigation(
                investigation_id, app_dir=app_dir
            ),
            workspace=workspace,
            action=action,
            app_dir=app_dir,
        )
    return inv


def get_investigation(
    investigation_id: str,
    *,
    app_dir: Optional[Path] = None,
    project_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Investigation:
    sid = session_id
    if sid is None and session_exists(investigation_id, app_dir=app_dir):
        sid = investigation_id
    if sid is None:
        sid = find_session_for_investigation(
            investigation_id, app_dir=app_dir
        )
    if sid is not None:
        return load_session(sid, app_dir=app_dir).to_investigation()
    if project_id is None:
        project_id = _resolve_project_for_investigation(
            investigation_id, app_dir=app_dir
        )
    return load_project_investigation(
        project_id, investigation_id, app_dir=app_dir
    )


def persist_investigation(
    inv: Investigation,
    *,
    app_dir: Optional[Path] = None,
    project_id: Optional[str] = None,
) -> Path:
    ctx = try_load_active(app_dir=app_dir)
    sid: Optional[str] = None
    if ctx and ctx.session and (
        ctx.investigation == inv.id or ctx.session == inv.id
    ):
        sid = ctx.session
    if sid is None and session_exists(inv.id, app_dir=app_dir):
        sid = inv.id
    if sid is None:
        sid = find_session_for_investigation(inv.id, app_dir=app_dir)

    if sid is not None:
        path = persist_investigation_as_session(
            inv, app_dir=app_dir, session_id=sid
        )
        # Keep project mirror in sync when present.
        try:
            if project_id is None:
                if ctx and ctx.investigation == inv.id and ctx.project:
                    project_id = ctx.project
                else:
                    project_id = find_investigation_project(
                        inv.id, app_dir=app_dir
                    )
            if project_id and project_exists(project_id, app_dir=app_dir):
                save_project_investigation(
                    project_id, inv, app_dir=app_dir
                )
        except InvestigationError:
            pass
        return path

    if project_id is None:
        if ctx and ctx.investigation == inv.id and ctx.project:
            project_id = ctx.project
        else:
            project_id = _resolve_project_for_investigation(
                inv.id, app_dir=app_dir
            )
    return save_project_investigation(project_id, inv, app_dir=app_dir)


def update_investigation(
    inv: Investigation,
    *,
    title: Optional[str] = None,
    notes: Optional[str] = None,
    annotations: Optional[str] = None,
    app_dir: Optional[Path] = None,
    persist: bool = True,
) -> Investigation:
    """Set investigation title, description (``notes``), and/or annotations.

    ``title`` must be non-empty when provided. ``notes=""`` / ``annotations=""``
    clear those fields; ``None`` leaves them unchanged.
    """
    if title is not None:
        title = title.strip()
        if not title:
            raise InvestigationError("Investigation title cannot be empty.")
        inv.title = title
    if notes is not None:
        stripped = notes.strip()
        inv.notes = stripped or None
    if annotations is not None:
        stripped = annotations.strip()
        inv.annotations = stripped or None
    if persist:
        persist_investigation(inv, app_dir=app_dir)
    return inv


def _sync_edited_remarks(query: Query) -> None:
    """Refresh legacy mirrors after an explicit remarks edit.

    ``sync_legacy_annotation_fields`` leaves the mirrors alone when
    ``remarks`` is empty (so direct ``Query(annotations=...)`` construction
    still serializes). After an edit that removes every remark, the stale
    mirrors would be persisted and migrated back into a remark on reload,
    so clear them here.
    """
    if not query.remarks:
        query.annotations = None
        query.notes_on = []
    query.sync_legacy_annotation_fields()


def update_query(
    inv: Investigation,
    query_id: int,
    *,
    name: Optional[str] = None,
    annotations: Optional[str] = None,
    remarks: Optional[list] = None,
    app_dir: Optional[Path] = None,
    persist: bool = True,
) -> Query:
    """Patch a saved query's display name and/or remarks.

    ``remarks`` replaces the full list when provided. ``annotations=""``
    clears freeform remarks (keeps cross-section cites); ``None`` leaves
    unchanged. Prefer ``remarks`` for new callers.
    """
    from .model import QueryRemark, _remarks_from_legacy

    query = inv.get_query(query_id)
    if name is not None:
        stripped = name.strip()
        query.name = stripped or None
    if remarks is not None:
        query.remarks = [
            r if isinstance(r, QueryRemark) else QueryRemark.from_dict(r, label="remark")
            for r in remarks
        ]
        _sync_edited_remarks(query)
    elif annotations is not None:
        stripped = annotations.strip()
        cited = [
            r for r in query.remarks if r.series or r.from_ or r.to
        ]
        free = (
            _remarks_from_legacy(annotations=stripped, notes_on=[])
            if stripped
            else []
        )
        query.remarks = free + cited
        _sync_edited_remarks(query)
    if persist:
        persist_investigation(inv, app_dir=app_dir)
    return query


def get_active(*, app_dir: Optional[Path] = None) -> ActiveContext:
    return load_active(app_dir=app_dir)


def set_active(
    investigation: str,
    *,
    workspace: int = DEFAULT_WORKSPACE_ID,
    action: int = ROOT_ACTION_ID,
    app_dir: Optional[Path] = None,
    project: Optional[str] = None,
    session: Optional[str] = None,
) -> ActiveContext:
    if session is None:
        if session_exists(investigation, app_dir=app_dir):
            session = investigation
        else:
            session = find_session_for_investigation(
                investigation, app_dir=app_dir
            )
    if project is None:
        try:
            project = _resolve_project_for_investigation(
                investigation, app_dir=app_dir
            )
        except InvestigationError:
            project = session
    ctx = ActiveContext(
        investigation=investigation,
        workspace=workspace,
        action=action,
        project=project,
        session=session,
    )
    save_active(ctx, app_dir=app_dir)
    return ctx


def add_action(
    inv: Investigation,
    action_type: str,
    *,
    parent_id: Optional[int] = None,
    args: Optional[dict[str, Any]] = None,
    description: Optional[str] = None,
    context: Optional[ResearchContext] = None,
    activate: bool = False,
    app_dir: Optional[Path] = None,
    persist: bool = True,
    validate_type: bool = True,
) -> Action:
    """Add a child action/view. Default parent is the current active action."""
    if validate_type:
        validate_action_type(action_type)
    if parent_id is None:
        ctx = try_load_active(app_dir=app_dir)
        if ctx is None or ctx.investigation != inv.id:
            parent_id = ROOT_ACTION_ID
        else:
            parent_id = ctx.action if ctx.action in inv.actions else ROOT_ACTION_ID
    action = inv.add_action(
        action_type,
        parent_id=parent_id,
        args=args,
        description=description,
        context=context,
    )
    if persist:
        persist_investigation(inv, app_dir=app_dir)
    if activate:
        ctx = try_load_active(app_dir=app_dir)
        project = ctx.project if ctx and ctx.investigation == inv.id else None
        set_active(
            inv.id,
            project=project,
            workspace=DEFAULT_WORKSPACE_ID,
            action=action.id,
            app_dir=app_dir,
        )
    return action


def remove_action(
    inv: Investigation,
    action_id: int,
    *,
    force: bool = False,
    app_dir: Optional[Path] = None,
    persist: bool = True,
) -> list[int]:
    """Cascade-delete an action and its descendants.

    ``force`` is required when the action has children, or when it is the
    active action of the active investigation.
    """
    if action_id == ROOT_ACTION_ID:
        raise InvestigationError("Cannot remove the root action.")
    if action_id not in inv.actions:
        raise InvestigationError(
            f"Unknown action {action_id} in investigation {inv.id!r}."
        )

    subtree = inv.subtree_ids(action_id)
    has_children = len(subtree) > 1
    ctx = try_load_active(app_dir=app_dir)
    is_active = bool(
        ctx and ctx.investigation == inv.id and ctx.action == action_id
    )
    if (has_children or is_active) and not force:
        reasons: list[str] = []
        if has_children:
            reasons.append(
                f"action {action_id} has {len(subtree) - 1} descendant(s)"
            )
        if is_active:
            reasons.append("action is the active action")
        raise InvestigationError(
            "Refusing to remove: "
            + "; ".join(reasons)
            + ". Pass --force to confirm."
        )

    removed = inv.remove_action_cascade(action_id)
    if persist:
        persist_investigation(inv, app_dir=app_dir)
    ctx = try_load_active(app_dir=app_dir)
    if ctx and ctx.investigation == inv.id and ctx.action in removed:
        set_active(
            inv.id,
            workspace=DEFAULT_WORKSPACE_ID,
            action=ROOT_ACTION_ID,
            app_dir=app_dir,
        )
    return removed


def add_query(
    inv: Investigation,
    *,
    name: Optional[str] = None,
    annotations: Optional[str] = None,
    notes: Optional[str] = None,
    metric: Optional[list[str]] = None,
    entity: Optional[list[str]] = None,
    series: Optional[list[str]] = None,
    frequency: Optional[str] = None,
    units: Optional[str] = None,
    source: Optional[str] = None,
    seasonal_adjustment: Optional[str] = None,
    taxonomy: Optional[str] = None,
    head: Optional[int] = None,
    tail: Optional[int] = None,
    as_of: Optional[str] = None,
    sort_by: Optional[str] = None,
    order_by: Optional[str] = None,
    from_workspace: bool = False,
    app_dir: Optional[Path] = None,
    persist: bool = True,
) -> Query:
    """Add a saved query to the investigation (cartesian metric × entity).

    ``notes`` is accepted as a legacy alias for ``annotations``.
    """
    if annotations is None and notes is not None:
        annotations = notes
    query = inv.add_query(
        name=name,
        annotations=annotations,
        metric=metric,
        entity=entity,
        series=series,
        frequency=frequency,
        units=units,
        source=source,
        seasonal_adjustment=seasonal_adjustment,
        taxonomy=taxonomy,
        head=head,
        tail=tail,
        as_of=as_of,
        sort_by=sort_by,
        order_by=order_by,
        from_workspace=from_workspace,
    )
    if persist:
        persist_investigation(inv, app_dir=app_dir)
    return query


def remove_query(
    inv: Investigation,
    query_id: int,
    *,
    app_dir: Optional[Path] = None,
    persist: bool = True,
) -> Query:
    """Delete a saved query. Also drops query views that point at it."""
    query = inv.remove_query(query_id)
    stale = [
        action.id
        for action in list(inv.actions.values())
        if action.type == "query"
        and action.args.get("query_id") == query_id
        and action.id != ROOT_ACTION_ID
    ]
    for action_id in stale:
        try:
            inv.remove_action_cascade(action_id)
        except InvestigationError:
            continue
    if persist:
        persist_investigation(inv, app_dir=app_dir)
    ctx = try_load_active(app_dir=app_dir)
    if ctx and ctx.investigation == inv.id and ctx.action not in inv.actions:
        set_active(
            inv.id,
            workspace=DEFAULT_WORKSPACE_ID,
            action=ROOT_ACTION_ID,
            app_dir=app_dir,
        )
    return query


def inspect_query(
    inv: Investigation,
    query_id: int,
    *,
    client: JSTDataClient,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Coverage for a saved query's cartesian product (no observations)."""
    return inv.get_query(query_id).inspect(client, limit=limit, offset=offset)


def run_query(
    inv: Investigation,
    query_id: int,
    *,
    client: JSTDataClient,
    **overrides: Any,
) -> list:
    """Execute a saved query against ``GET /query``."""
    return inv.get_query(query_id).execute(client, **overrides)


def resume_or_create_investigation(
    *, app_dir: Optional[Path] = None
) -> Investigation:
    """Resume ``.active.yaml``, or create an Untitled Session if none."""
    ensure_bootstrap(app_dir=app_dir)
    ctx = try_load_active(app_dir=app_dir)
    if ctx is not None:
        try:
            return open_investigation(
                ctx.session or ctx.investigation,
                app_dir=app_dir,
                project_id=ctx.project,
                session_id=ctx.session,
            )
        except InvestigationError:
            pass
    return create_investigation(app_dir=app_dir)


def require_active_investigation(
    *, app_dir: Optional[Path] = None
) -> tuple[Investigation, ActiveContext]:
    """Load the Session/investigation named by ``.active.yaml``."""
    ensure_bootstrap(app_dir=app_dir)
    ctx = get_active(app_dir=app_dir)
    inv = get_investigation(
        ctx.investigation,
        app_dir=app_dir,
        project_id=ctx.project,
        session_id=ctx.session,
    )
    dirty = False
    if ctx.session is None:
        sid = find_session_for_investigation(
            ctx.investigation, app_dir=app_dir
        )
        if sid:
            ctx.session = sid
            dirty = True
    if ctx.project is None:
        try:
            ctx.project = _resolve_project_for_investigation(
                ctx.investigation, app_dir=app_dir
            )
            dirty = True
        except InvestigationError:
            if ctx.session:
                ctx.project = ctx.session
                dirty = True
    if dirty:
        save_active(ctx, app_dir=app_dir)
    return inv, ctx


def parse_action_args_json(raw: Optional[str]) -> dict[str, Any]:
    """Parse the ``--args`` JSON object (default empty)."""
    if raw is None or raw.strip() == "":
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InvestigationError(f"Invalid --args JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise InvestigationError("--args must be a JSON object.")
    return data


def validate_action_type(action_type: str) -> str:
    """Ensure ``action_type`` is a registered action id."""
    import jstdata.actions  # noqa: F401
    import jstdata.investigation.home  # noqa: F401

    from ..actions.base import get_action

    try:
        get_action(action_type)
    except KeyError as exc:
        raise InvestigationError(str(exc)) from exc
    return action_type


__all__ = [
    "Action",
    "ActiveContext",
    "Investigation",
    "InvestigationError",
    "Project",
    "Query",
    "Workspace",
    "add_action",
    "add_investigation_to_project",
    "add_query",
    "create_investigation",
    "create_project_with_investigation",
    "ensure_bootstrap",
    "get_active",
    "get_investigation",
    "inspect_query",
    "list_all_investigations",
    "list_investigations",
    "list_projects",
    "load_project",
    "open_investigation",
    "parse_action_args_json",
    "persist_investigation",
    "remove_action",
    "remove_query",
    "require_active_investigation",
    "resume_or_create_investigation",
    "run_query",
    "set_active",
    "update_investigation",
    "update_query",
    "validate_action_type",
]
