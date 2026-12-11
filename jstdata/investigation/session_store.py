"""Persist Sessions under ``~/.jstdata/sessions/<id>/session.yaml``."""

from __future__ import annotations

import errno
import hashlib
import os
import re
import tempfile
import time
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Callable, Literal, Optional, TypeVar, overload

if os.name == "nt":
    import msvcrt
else:
    import fcntl

import yaml

from .. import client as _client
from .batch_writer import ProjectLockError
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
LOCK_FILENAME = ".session.lock"
_MIGRATED_MARKER = ".migrated-to-sessions"
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
T = TypeVar("T")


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
    """Crash-released, exclusive lock on a stable inode per Session."""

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
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            while True:
                try:
                    if os.name == "nt":
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._lock_fd = fd
                    return
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    if time.monotonic() >= deadline:
                        raise ProjectLockError(
                            f"Timed out waiting for session lock at {lock_path}."
                        ) from exc
                    time.sleep(0.05)
        except BaseException:
            os.close(fd)
            raise

    def release(self) -> None:
        if self._lock_fd is None:
            return
        os.close(self._lock_fd)
        self._lock_fd = None


def _read_optional(path: Path) -> Optional[bytes]:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _atomic_bytes(target: Path, payload: bytes) -> None:
    fd, temp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        Path(temp).unlink(missing_ok=True)


def _decode_session(raw: bytes, path: Path, session_id: str) -> Session:
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeError, yaml.YAMLError) as exc:
        raise InvestigationError(f"Could not parse {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise InvestigationError(f"Session file {path} is not a mapping.")
    session = Session.from_dict(data)
    if session.id != session_id:
        raise InvestigationError(
            f"Session id mismatch: directory {session_id!r} "
            f"declares id {session.id!r}."
        )
    return session


def _commit_locked(
    session: Session, target: Path, *, previous: Optional[bytes]
) -> str:
    """Commit valid YAML; swap old primary into the backup only if healthy."""
    session.validate()
    session.touch()
    payload = yaml.safe_dump(
        session.to_dict(), sort_keys=False, allow_unicode=True
    ).encode("utf-8")
    if previous is None:
        _atomic_bytes(target, payload)
    else:
        backup = target.with_name(SESSION_BACKUP_FILENAME)
        old_backup = _read_optional(backup)
        _atomic_bytes(backup, previous)
        try:
            _atomic_bytes(target, payload)
        except OSError:
            if old_backup is None:
                backup.unlink(missing_ok=True)
            else:
                _atomic_bytes(backup, old_backup)
            raise
    return _revision(payload)


def save_session(session: Session, *, app_dir: Optional[Path] = None) -> Path:
    """Atomically write session.yaml (keeps session.yaml.bak)."""
    target = session_yaml_path(session.id, app_dir=app_dir)
    with SessionLock(target.parent):
        previous = _read_optional(target)
        if previous is not None:
            # Do not destroy a working backup by copying corrupt YAML over it.
            _decode_session(previous, target, session.id)
        _commit_locked(session, target, previous=previous)
    return target


@overload
def edit_session(
    session_id: str,
    edit: Callable[[Session], T],
    *,
    app_dir: Optional[Path] = None,
    with_revision: Literal[False] = False,
) -> T: ...


@overload
def edit_session(
    session_id: str,
    edit: Callable[[Session], T],
    *,
    app_dir: Optional[Path] = None,
    with_revision: Literal[True],
) -> tuple[T, str]: ...


@overload
def edit_session(
    session_id: str,
    edit: Callable[[Session], T],
    *,
    app_dir: Optional[Path] = None,
    with_revision: bool,
) -> T | tuple[T, str]: ...


def edit_session(
    session_id: str,
    edit: Callable[[Session], T],
    *,
    app_dir: Optional[Path] = None,
    with_revision: bool = False,
) -> T | tuple[T, str]:
    """Lock, load, and apply an edit to the current Session; return its result.

    An exception or an unchanged durable payload leaves both files untouched.
    With ``with_revision``, also return the resulting YAML digest (captured
    under the lock). The callback must not write to the same Session.
    """
    target = session_yaml_path(session_id, app_dir=app_dir)
    with SessionLock(target.parent):
        previous = _read_required(target, session_id)
        session = _decode_session(previous, target, session_id)
        before = deepcopy(session.to_dict())
        result = edit(session)
        if session.id != session_id:
            raise InvestigationError("An edit cannot change the Session id.")
        revision = (
            _commit_locked(session, target, previous=previous)
            if session.to_dict() != before
            else _revision(previous)
        )
        return (result, revision) if with_revision else result


def _read_required(target: Path, session_id: str) -> bytes:
    raw = _read_optional(target)
    if raw is None:
        raise InvestigationError(f"Session {session_id!r} not found.")
    return raw


def _revision(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_session(session_id: str, *, app_dir: Optional[Path] = None) -> Session:
    target = session_yaml_path(session_id, app_dir=app_dir)
    return _decode_session(_read_required(target, session_id), target, session_id)


def load_session_snapshot(
    session_id: str, *, app_dir: Optional[Path] = None
) -> tuple[Session, str]:
    """Read the exact same YAML bytes for the decoded Session and its revision."""
    target = session_yaml_path(session_id, app_dir=app_dir)
    raw = _read_required(target, session_id)
    return _decode_session(raw, target, session_id), _revision(raw)


def session_revision(session_id: str, *, app_dir: Optional[Path] = None) -> str:
    """Digest of the exact primary YAML, suitable for guarding restoration."""
    target = session_yaml_path(session_id, app_dir=app_dir)
    return _revision(_read_required(target, session_id))


def try_load_session(
    session_id: str, *, app_dir: Optional[Path] = None
) -> Optional[Session]:
    try:
        return load_session(session_id, app_dir=app_dir)
    except (InvestigationError, OSError):
        return None


def restore_session_from_backup(
    session_id: str,
    *,
    app_dir: Optional[Path] = None,
    expected_current: Optional[str] = None,
    recovery_only: bool = False,
) -> Session:
    """Undo one edit, or recover corrupt/missing YAML without replacing the backup.

    Use ``expected_current`` to reject a restore after another writer's edit.
    ``recovery_only`` refuses to clobber an otherwise healthy primary.
    """
    target = session_yaml_path(session_id, app_dir=app_dir)
    backup = session_backup_path(session_id, app_dir=app_dir)
    with SessionLock(target.parent):
        current = _read_optional(target)
        if expected_current is not None and (
            current is None or _revision(current) != expected_current
        ):
            raise InvestigationError(
                f"Session {session_id!r} changed since the requested revision."
            )
        healthy = None
        current_session = None
        if current is not None:
            try:
                current_session = _decode_session(current, target, session_id)
            except InvestigationError:
                pass
            else:
                healthy = current
        if healthy is not None and recovery_only:
            raise InvestigationError(f"Session {session_id!r} is not damaged.")
        previous = _read_optional(backup)
        if previous is None:
            raise InvestigationError(f"No backup available for session {session_id!r}.")
        session = _decode_session(previous, backup, session_id)
        if current_session is not None:
            session.query_sequence = max(
                session.query_sequence, current_session.query_sequence
            )
            session.note_sequence = max(
                session.note_sequence, current_session.note_sequence
            )
        _commit_locked(session, target, previous=healthy)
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
        if _SLUG_RE.fullmatch(sid):
            ranked.append((_session_mtime(sid, app_dir=app_dir), sid))
    ranked.sort(reverse=True)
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
    _create_session_only(session, app_dir=app_dir)
    return session


def _create_session_only(session: Session, *, app_dir: Optional[Path]) -> None:
    target = session_yaml_path(session.id, app_dir=app_dir)
    with SessionLock(target.parent):
        if target.exists():
            raise InvestigationError(f"Session {session.id!r} already exists.")
        _commit_locked(session, target, previous=None)


def clone_session(
    source_id: str, *, session_id: Optional[str] = None, title: Optional[str] = None,
    app_dir: Optional[Path] = None,
) -> Session:
    """Branch a local snapshot without inheriting its history or publication target."""
    from .project_store import slugify_title

    snapshot = load_session(source_id, app_dir=app_dir)
    snapshot.title = (title or "").strip() or f"{snapshot.title} (branched)"
    snapshot.id = (validate_session_id(session_id) if session_id is not None
                   else allocate_session_id(preferred=slugify_title(snapshot.title), app_dir=app_dir))
    snapshot.migrated_from = None
    snapshot.touch(created=True)
    _create_session_only(snapshot, app_dir=app_dir)
    return snapshot


def persist_investigation_as_session(
    inv: Investigation,
    *,
    app_dir: Optional[Path] = None,
    session_id: Optional[str] = None,
) -> Path:
    """Write an Investigation into its Session file (create or update)."""
    sid = session_id or inv.id
    target = session_yaml_path(sid, app_dir=app_dir)
    with SessionLock(target.parent):
        current = _read_optional(target)
        if current is None:
            session = Session.from_investigation(inv, session_id=sid)
        else:
            session = _decode_session(current, target, sid)
            before = deepcopy(session.to_dict())
            session.apply_investigation(inv if inv.id == sid else replace(inv, id=sid))
            if session.to_dict() == before:
                return target
        _commit_locked(session, target, previous=current)
    return target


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
            _create_session_only(session, app_dir=app_dir)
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


def find_session_for_investigation(
    investigation_id: str, *, project_id: Optional[str] = None, app_dir: Optional[Path] = None
) -> Optional[str]:
    """Resolve a legacy investigation id to a Session id when possible."""
    if project_id is None and session_exists(investigation_id, app_dir=app_dir):
        return investigation_id
    lineage, known = _build_session_lineage_index(app_dir=app_dir)
    if project_id is not None:
        return lineage.get((project_id, investigation_id)) or (
            investigation_id if project_id == investigation_id and investigation_id in known else None
        )
    for (_project, investigation), sid in lineage.items():
        if investigation == investigation_id:
            return sid
    return None
