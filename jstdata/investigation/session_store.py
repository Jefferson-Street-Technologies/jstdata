"""Persist Sessions under ``~/.jstdata/sessions/<id>/session.yaml``."""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Optional

import yaml

from .. import client as _client
from .batch_writer import ProjectLockError, _atomic_yaml, _lock_is_stale
from .model import Investigation, InvestigationError
from .project_store import (
    list_projects,
    load_project,
    load_project_investigation,
    migrate_legacy_investigations,
)
from .session import Session, validate_session_id

SESSION_FILENAME = "session.yaml"
SESSION_BACKUP_FILENAME = "session.yaml.bak"
LOCK_FILENAME = ".lock"
_MIGRATED_MARKER = ".migrated-to-sessions"
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def sessions_dir(*, app_dir: Optional[Path] = None) -> Path:
    return (
        _client.APP_DIR / "sessions"
        if app_dir is None
        else app_dir / "sessions"
    )


def session_dir(session_id: str, *, app_dir: Optional[Path] = None) -> Path:
    validate_session_id(session_id)
    return sessions_dir(app_dir=app_dir) / session_id


def session_yaml_path(session_id: str, *, app_dir: Optional[Path] = None) -> Path:
    return session_dir(session_id, app_dir=app_dir) / SESSION_FILENAME


def session_backup_path(
    session_id: str, *, app_dir: Optional[Path] = None
) -> Path:
    return session_dir(session_id, app_dir=app_dir) / SESSION_BACKUP_FILENAME


def session_exists(session_id: str, *, app_dir: Optional[Path] = None) -> bool:
    return session_yaml_path(session_id, app_dir=app_dir).is_file()


def ensure_sessions_dir(*, app_dir: Optional[Path] = None) -> Path:
    base = sessions_dir(app_dir=app_dir)
    base.mkdir(parents=True, exist_ok=True)
    return base


def allocate_session_id(
    *,
    preferred: Optional[str] = None,
    app_dir: Optional[Path] = None,
) -> str:
    """Pick an unused Session id.

    Avoids colliding with existing sessions **and** legacy project /
    investigation ids so ``jst new`` does not reuse a project that lacks a
    matching investigation YAML (which leaves the host in an invalid state).
    """
    from .project_store import find_investigation_project, project_exists

    if preferred:
        base = validate_session_id(preferred)
    else:
        base = f"session-{int(time.time())}"
    candidate = base
    n = 2
    while (
        session_exists(candidate, app_dir=app_dir)
        or project_exists(candidate, app_dir=app_dir)
        or find_investigation_project(candidate, app_dir=app_dir) is not None
    ):
        candidate = f"{base}-{n}"
        n += 1
    return candidate


class SessionLock:
    """Exclusive lock for one session directory (same pattern as projects)."""

    def __init__(self, directory: Path, *, lock_timeout: float = 10.0):
        self.directory = Path(directory)
        self.lock_timeout = lock_timeout
        self._lock_fd: Optional[int] = None

    def __enter__(self) -> SessionLock:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

    def acquire(self) -> None:
        if self._lock_fd is not None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        lock_path = self.directory / LOCK_FILENAME
        deadline = time.monotonic() + self.lock_timeout
        while True:
            try:
                fd = os.open(
                    str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY
                )
                os.write(fd, f"{os.getpid()}\n{time.time()}\n".encode("utf-8"))
                self._lock_fd = fd
                return
            except FileExistsError:
                if _lock_is_stale(lock_path):
                    try:
                        lock_path.unlink()
                        continue
                    except OSError:
                        pass
                if time.monotonic() >= deadline:
                    raise ProjectLockError(
                        f"Timed out waiting for session lock at {lock_path}."
                    )
                time.sleep(0.05)

    def release(self) -> None:
        if self._lock_fd is None:
            return
        lock_path = self.directory / LOCK_FILENAME
        try:
            os.close(self._lock_fd)
        finally:
            self._lock_fd = None
            try:
                lock_path.unlink()
            except OSError:
                pass


def save_session(session: Session, *, app_dir: Optional[Path] = None) -> Path:
    """Atomically write session.yaml (keeps session.yaml.bak)."""
    session.validate()
    validate_session_id(session.id)
    session.touch()
    target_dir = session_dir(session.id, app_dir=app_dir)
    target = session_yaml_path(session.id, app_dir=app_dir)
    backup = session_backup_path(session.id, app_dir=app_dir)

    with SessionLock(target_dir):
        if target.is_file():
            # Preserve previous durable version for recovery.
            try:
                shutil.copy2(target, backup)
            except OSError:
                pass
        _atomic_yaml(target, session.to_dict())
    return target


def load_session(session_id: str, *, app_dir: Optional[Path] = None) -> Session:
    validate_session_id(session_id)
    target = session_yaml_path(session_id, app_dir=app_dir)
    if not target.is_file():
        raise InvestigationError(f"Session {session_id!r} not found.")
    try:
        with open(target, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise InvestigationError(f"Could not parse {target}: {exc}") from exc
    if not isinstance(data, dict):
        raise InvestigationError(f"Session file {target} is not a mapping.")
    session = Session.from_dict(data)
    if session.id != session_id:
        raise InvestigationError(
            f"Session id mismatch: directory {session_id!r} "
            f"declares id {session.id!r}."
        )
    return session


def try_load_session(
    session_id: str, *, app_dir: Optional[Path] = None
) -> Optional[Session]:
    try:
        return load_session(session_id, app_dir=app_dir)
    except (InvestigationError, OSError):
        return None


def restore_session_from_backup(
    session_id: str, *, app_dir: Optional[Path] = None
) -> Session:
    """Replace corrupt/missing primary YAML from ``session.yaml.bak``."""
    validate_session_id(session_id)
    backup = session_backup_path(session_id, app_dir=app_dir)
    if not backup.is_file():
        raise InvestigationError(
            f"No backup available for session {session_id!r}."
        )
    try:
        with open(backup, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise InvestigationError(
            f"Could not parse backup for session {session_id!r}: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise InvestigationError(
            f"Backup for session {session_id!r} is not a mapping."
        )
    session = Session.from_dict(data)
    if session.id != session_id:
        session.id = session_id
    save_session(session, app_dir=app_dir)
    return session


def _session_mtime(session_id: str, *, app_dir: Optional[Path] = None) -> float:
    path = session_yaml_path(session_id, app_dir=app_dir)
    try:
        return path.stat().st_mtime if path.is_file() else 0.0
    except OSError:
        return 0.0


def list_sessions(*, app_dir: Optional[Path] = None) -> list[str]:
    """Return session ids, most recently updated first."""
    base = sessions_dir(app_dir=app_dir)
    if not base.exists():
        return []
    ranked: list[tuple[float, str]] = []
    for path in base.iterdir():
        if not path.is_dir():
            continue
        yaml_path = path / SESSION_FILENAME
        if not yaml_path.is_file():
            continue
        sid = path.name
        try:
            session = load_session(sid, app_dir=app_dir)
            stamp = session.updated_at or session.created_at
            if stamp:
                # ISO sorts lexicographically for UTC-Z / offset forms we write.
                key = stamp
            else:
                key = str(_session_mtime(sid, app_dir=app_dir))
            ranked.append((key, sid))
        except InvestigationError:
            ranked.append((str(_session_mtime(sid, app_dir=app_dir)), sid))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [sid for _, sid in ranked]


def create_session(
    session_id: Optional[str] = None,
    *,
    title: Optional[str] = None,
    description: Optional[str] = None,
    annotations: Optional[str] = None,
    app_dir: Optional[Path] = None,
) -> Session:
    """Create and persist a new empty Session."""
    ensure_sessions_dir(app_dir=app_dir)
    if session_id is None:
        from .project_store import slugify_title

        preferred = slugify_title(title) if title else None
        session_id = allocate_session_id(preferred=preferred, app_dir=app_dir)
    else:
        validate_session_id(session_id)
        if session_exists(session_id, app_dir=app_dir):
            raise InvestigationError(f"Session {session_id!r} already exists.")
    session = Session.new(
        session_id,
        title=title if title is not None else session_id,
        description=description,
        annotations=annotations,
    )
    save_session(session, app_dir=app_dir)
    return session


def persist_investigation_as_session(
    inv: Investigation,
    *,
    app_dir: Optional[Path] = None,
    session_id: Optional[str] = None,
) -> Path:
    """Write an Investigation into its Session file (create or update)."""
    sid = session_id or inv.id
    existing = try_load_session(sid, app_dir=app_dir)
    if existing is None:
        session = Session.from_investigation(
            inv, session_id=sid, copy_remarks_to_notes=True
        )
    else:
        existing.apply_investigation(inv)
        session = existing
    return save_session(session, app_dir=app_dir)


def _allocate_migrated_session_id(
    project_id: str,
    investigation_id: str,
    *,
    app_dir: Optional[Path],
) -> str:
    if project_id == investigation_id and not session_exists(
        investigation_id, app_dir=app_dir
    ):
        return investigation_id
    if not session_exists(investigation_id, app_dir=app_dir):
        return investigation_id
    combined = f"{project_id}-{investigation_id}"
    if _SLUG_RE.fullmatch(combined) and not session_exists(
        combined, app_dir=app_dir
    ):
        return combined
    return allocate_session_id(preferred=combined, app_dir=app_dir)


def _projects_marker_path(*, app_dir: Optional[Path] = None) -> Path:
    base = (
        _client.APP_DIR / "projects"
        if app_dir is None
        else Path(app_dir) / "projects"
    )
    return base / _MIGRATED_MARKER


def _build_session_lineage_index(
    *, app_dir: Optional[Path]
) -> tuple[dict[tuple[str, str], str], set[str]]:
    """Load each Session once.

    Returns ``(lineage_to_session_id, session_ids)`` where lineage keys are
    ``(project_id, investigation_id)``.
    """
    lineage: dict[tuple[str, str], str] = {}
    ids: set[str] = set()
    base = sessions_dir(app_dir=app_dir)
    if not base.exists():
        return lineage, ids
    for path in base.iterdir():
        if not (path.is_dir() and (path / SESSION_FILENAME).is_file()):
            continue
        try:
            session = load_session(path.name, app_dir=app_dir)
        except InvestigationError:
            continue
        ids.add(session.id)
        origin = session.migrated_from or {}
        project = origin.get("project")
        investigation = origin.get("investigation")
        if project and investigation:
            lineage[(project, investigation)] = session.id
        # One-investigation projects often use id == investigation id.
        lineage.setdefault((session.id, session.id), session.id)
    return lineage, ids


def migrate_projects_to_sessions(
    *, app_dir: Optional[Path] = None, force: bool = False
) -> list[str]:
    """Copy each project investigation into a Session. Idempotent.

    Leaves project trees intact. Writes ``projects/.migrated-to-sessions``.
    Returns session ids created by this pass.

    After the first successful migration, subsequent calls are a cheap marker
    check plus an O(sessions) index (not O(projects × sessions) YAML loads).
    """
    migrate_legacy_investigations(app_dir=app_dir)
    ensure_sessions_dir(app_dir=app_dir)
    marker = _projects_marker_path(app_dir=app_dir)
    # Marker means the bulk copy already ran. New Sessions are created by
    # create_session / persist_investigation_as_session — not by re-scanning.
    if marker.is_file() and not force:
        return []

    lineage, known_ids = _build_session_lineage_index(app_dir=app_dir)

    created: list[str] = []
    for project_id in list_projects(app_dir=app_dir):
        try:
            project = load_project(project_id, app_dir=app_dir)
        except InvestigationError:
            continue
        for inv_id in project.investigations:
            already = lineage.get((project_id, inv_id))
            if already is not None:
                continue
            if inv_id in known_ids and project_id == inv_id:
                continue
            if session_exists(inv_id, app_dir=app_dir) and project_id == inv_id:
                continue
            try:
                inv = load_project_investigation(
                    project_id, inv_id, app_dir=app_dir
                )
            except InvestigationError:
                continue
            sid = _allocate_migrated_session_id(
                project_id, inv_id, app_dir=app_dir
            )
            if sid in known_ids or session_exists(sid, app_dir=app_dir):
                lineage[(project_id, inv_id)] = sid
                known_ids.add(sid)
                continue
            session = Session.from_investigation(
                inv,
                session_id=sid,
                migrated_from={
                    "project": project_id,
                    "investigation": inv_id,
                },
                copy_remarks_to_notes=True,
            )
            save_session(session, app_dir=app_dir)
            created.append(sid)
            lineage[(project_id, inv_id)] = sid
            known_ids.add(sid)

    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            f"migrated_at: {time.time()}\ncreated_sessions: {created}\n",
            encoding="utf-8",
        )
    except OSError:
        pass
    return created


def _find_session_for_lineage(
    project_id: str,
    investigation_id: str,
    *,
    app_dir: Optional[Path],
) -> Optional[str]:
    lineage, known_ids = _build_session_lineage_index(app_dir=app_dir)
    found = lineage.get((project_id, investigation_id))
    if found is not None:
        return found
    if project_id == investigation_id and investigation_id in known_ids:
        return investigation_id
    return None


def find_session_for_investigation(
    investigation_id: str, *, app_dir: Optional[Path] = None
) -> Optional[str]:
    """Resolve a legacy investigation id to a Session id when possible."""
    if session_exists(investigation_id, app_dir=app_dir):
        return investigation_id
    lineage, _known = _build_session_lineage_index(app_dir=app_dir)
    for (_project, investigation), sid in lineage.items():
        if investigation == investigation_id:
            return sid
    return None
