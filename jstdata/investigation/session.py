"""Session: primary unit of local research state (schema_version 2)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from .analytical import AnalyticalConfig, ObservationCite
from .model import (
    Action,
    Investigation,
    InvestigationError,
    Query,
    ROOT_ACTION_ID,
    Workspace,
    _load_queries,
    _load_workspace,
    _normalize_text,
)
from .project import utc_now_iso

SESSION_SCHEMA_VERSION = 2
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_NOTE_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def validate_session_id(session_id: str) -> str:
    if not isinstance(session_id, str) or not _SLUG_RE.fullmatch(session_id):
        raise InvestigationError(
            f"Invalid session id {session_id!r}. "
            "Use a slug like 'aerospace-research' "
            "(lowercase letters, digits, hyphens)."
        )
    return session_id


def validate_note_id(note_id: str) -> str:
    if not isinstance(note_id, str) or not _NOTE_ID_RE.fullmatch(note_id):
        raise InvestigationError(
            f"Invalid note id {note_id!r}. "
            "Use a slug like 'n-1' or 'q1-r1'."
        )
    return note_id


@dataclass
class InvestigationBlock:
    """One ordered block in the Session Investigation document."""

    type: str
    content: Optional[str] = None
    ref: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.type}
        if self.content is not None:
            data["content"] = self.content
        if self.ref is not None:
            data["ref"] = self.ref
        return data

    @classmethod
    def from_dict(cls, data: Any, *, label: str) -> InvestigationBlock:
        if not isinstance(data, Mapping):
            raise InvestigationError(f"{label} must be a mapping.")
        block_type = data.get("type")
        if not block_type or not isinstance(block_type, str):
            raise InvestigationError(f"{label} requires a string 'type'.")
        content = data.get("content")
        if content is not None and not isinstance(content, str):
            raise InvestigationError(f"{label} content must be a string.")
        ref = data.get("ref")
        if ref is not None and not isinstance(ref, (str, int)):
            raise InvestigationError(f"{label} ref must be a string or int.")
        if isinstance(ref, int):
            ref = str(ref)
        return cls(type=block_type, content=content, ref=ref)


@dataclass
class InvestigationDocument:
    """Communicative Investigation document inside a Session (may be empty)."""

    title: str = ""
    blocks: list[InvestigationBlock] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "blocks": [b.to_dict() for b in self.blocks],
        }

    @classmethod
    def from_dict(cls, data: Any) -> InvestigationDocument:
        if data is None:
            return cls()
        if not isinstance(data, Mapping):
            raise InvestigationError("Session investigation must be a mapping.")
        title = data.get("title", "")
        if title is None:
            title = ""
        if not isinstance(title, str):
            raise InvestigationError(
                "Session investigation 'title' must be a string."
            )
        raw_blocks = data.get("blocks", [])
        if raw_blocks is None:
            raw_blocks = []
        if not isinstance(raw_blocks, list):
            raise InvestigationError(
                "Session investigation 'blocks' must be a list."
            )
        blocks = [
            InvestigationBlock.from_dict(item, label=f"investigation block {n}")
            for n, item in enumerate(raw_blocks, start=1)
        ]
        return cls(title=title, blocks=blocks)


@dataclass
class Note:
    """Independently addressable unit of understanding within a Session.

    Observation cites reference series/time filters (and optional metric/
    entity). They are not frozen value snapshots.
    """

    id: str
    text: str = ""
    title: Optional[str] = None
    query_id: Optional[int] = None
    analytical_config_id: Optional[str] = None
    series: list[str] = field(default_factory=list)
    from_: Optional[str] = None
    to: Optional[str] = None
    citations: list[ObservationCite] = field(default_factory=list)
    source: Optional[str] = None  # e.g. "remark" when migrated

    def observation_cites(self) -> list[ObservationCite]:
        """Legacy single cite fields plus explicit ``citations``."""
        out = list(self.citations)
        if self.series or self.from_ or self.to:
            out.insert(
                0,
                ObservationCite(
                    series=list(self.series),
                    from_=self.from_,
                    to=self.to,
                ),
            )
        return out

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id}
        if self.title:
            data["title"] = self.title
        data["text"] = self.text
        if self.query_id is not None:
            data["query_id"] = self.query_id
        if self.analytical_config_id:
            data["analytical_config_id"] = self.analytical_config_id
        if self.series:
            data["series"] = list(self.series)
        if self.from_ is not None:
            data["from"] = self.from_
        if self.to is not None:
            data["to"] = self.to
        if self.citations:
            data["citations"] = [c.to_dict() for c in self.citations]
        if self.source is not None:
            data["source"] = self.source
        return data

    @classmethod
    def from_dict(cls, data: Any, *, label: str = "note") -> Note:
        if not isinstance(data, Mapping):
            raise InvestigationError(f"{label} must be a mapping.")
        note_id = data.get("id")
        if not note_id or not isinstance(note_id, str):
            raise InvestigationError(f"{label} requires a string 'id'.")
        validate_note_id(note_id)
        text = data.get("text", "")
        if text is None:
            text = ""
        if not isinstance(text, str):
            raise InvestigationError(f"{label} text must be a string.")
        title = data.get("title")
        if title is not None and not isinstance(title, str):
            raise InvestigationError(f"{label} title must be a string.")
        title = _normalize_text(title)
        query_id = data.get("query_id")
        if query_id is not None:
            try:
                query_id = int(query_id)
            except (TypeError, ValueError) as exc:
                raise InvestigationError(
                    f"{label} query_id must be an integer."
                ) from exc
        raw_series = data.get("series")
        series: list[str] = []
        if raw_series is None:
            pass
        elif isinstance(raw_series, str):
            one = _normalize_text(raw_series)
            if one:
                series = [one]
        elif isinstance(raw_series, list) and all(
            isinstance(x, str) for x in raw_series
        ):
            series = [s for s in (_normalize_text(x) for x in raw_series) if s]
        else:
            raise InvestigationError(
                f"{label} series must be a string or list of strings."
            )
        start = data.get("from")
        end = data.get("to")
        for field_name, value in (("from", start), ("to", end)):
            if value is not None and not isinstance(value, str):
                raise InvestigationError(
                    f"{label} '{field_name}' must be a string."
                )
        raw_cites = data.get("citations") or []
        if not isinstance(raw_cites, list):
            raise InvestigationError(f"{label} citations must be a list.")
        citations = [
            ObservationCite.from_dict(item, label=f"{label} citation {n}")
            for n, item in enumerate(raw_cites, start=1)
        ]
        source = data.get("source")
        if source is not None and not isinstance(source, str):
            raise InvestigationError(f"{label} source must be a string.")
        ac_id = data.get("analytical_config_id")
        if ac_id is not None and not isinstance(ac_id, str):
            raise InvestigationError(
                f"{label} analytical_config_id must be a string."
            )
        ac_id = _normalize_text(ac_id) if isinstance(ac_id, str) else None
        return cls(
            id=note_id,
            text=text,
            title=title,
            query_id=query_id,
            analytical_config_id=ac_id,
            series=series,
            from_=start,
            to=end,
            citations=citations,
            source=source,
        )


@dataclass
class Session:
    """One local research environment (one YAML file)."""

    id: str
    title: str
    schema_version: int = SESSION_SCHEMA_VERSION
    description: Optional[str] = None
    annotations: Optional[str] = None
    workspace: Workspace = field(default_factory=Workspace)
    queries: dict[int, Query] = field(default_factory=dict)
    notes: dict[str, Note] = field(default_factory=dict)
    analytical_configs: dict[str, AnalyticalConfig] = field(
        default_factory=dict
    )
    investigation: InvestigationDocument = field(
        default_factory=InvestigationDocument
    )
    actions: dict[int, Action] = field(default_factory=dict)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    migrated_from: Optional[dict[str, str]] = None

    def touch(self, *, created: bool = False) -> None:
        now = utc_now_iso()
        if created or not self.created_at:
            self.created_at = now
        self.updated_at = now

    def validate(self) -> None:
        validate_session_id(self.id)
        if not self.title or not str(self.title).strip():
            raise InvestigationError("Session title cannot be empty.")
        if self.schema_version != SESSION_SCHEMA_VERSION:
            raise InvestigationError(
                f"Unsupported session schema_version "
                f"{self.schema_version}; expected {SESSION_SCHEMA_VERSION}."
            )
        if ROOT_ACTION_ID not in self.actions:
            raise InvestigationError(
                f"Session {self.id!r} must include root action {ROOT_ACTION_ID}."
            )
        # Reuse Investigation tree rules via adapter.
        self.to_investigation().validate()
        for nid, note in self.notes.items():
            if note.id != nid:
                raise InvestigationError(
                    f"Note id mismatch: keyed as {nid}, object id {note.id}."
                )
            validate_note_id(nid)
        for cid, cfg in self.analytical_configs.items():
            if cfg.id != cid:
                raise InvestigationError(
                    f"AnalyticalConfig id mismatch: keyed as {cid}, "
                    f"object id {cfg.id}."
                )
            cfg.validate()

    def next_note_id(self) -> str:
        n = 1
        while f"n-{n}" in self.notes:
            n += 1
        return f"n-{n}"

    def next_analytical_config_id(self) -> str:
        n = 1
        while f"ac-{n}" in self.analytical_configs:
            n += 1
        return f"ac-{n}"

    def ensure_analytical_config(
        self,
        *,
        kind: str = "cross_section",
        query_id: int,
        config_id: Optional[str] = None,
        sort_by: Optional[str] = "value",
    ) -> AnalyticalConfig:
        """Create or return an AnalyticalConfig bound to a named query."""
        if query_id not in self.queries:
            raise InvestigationError(
                f"Query {query_id} not found; add metrics/entities to a "
                "named query before opening an analytical table."
            )
        query = self.queries[query_id]
        if config_id is None:
            # Reuse an existing config for this query × kind (one tab per query).
            for cfg in self.analytical_configs.values():
                if cfg.query_id == query_id and cfg.kind == kind:
                    return cfg
            config_id = self.next_analytical_config_id()
        existing = self.analytical_configs.get(config_id)
        if existing is not None:
            if existing.query_id != query_id or existing.kind != kind:
                existing.query_id = query_id
                existing.kind = kind  # type: ignore[assignment]
                existing.validate()
            return existing
        cfg = AnalyticalConfig.from_query(
            config_id,
            query,
            kind=kind,  # type: ignore[arg-type]
            sort_by=sort_by,
        )
        self.analytical_configs[config_id] = cfg
        return cfg

    def ensure_cross_section_table(
        self,
        *,
        config_id: str = "research-table",
        sort_by: Optional[str] = "value",
        query_id: Optional[int] = None,
    ) -> AnalyticalConfig:
        """Back-compat: cross_section config for ``query_id`` (required)."""
        if query_id is None:
            if self.queries:
                query_id = min(self.queries)
            else:
                raise InvestigationError(
                    "No named query available for analytical table."
                )
        return self.ensure_analytical_config(
            kind="cross_section",
            query_id=query_id,
            config_id=config_id,
            sort_by=sort_by,
        )

    def to_investigation(self) -> Investigation:
        """Adapter for host / ops that still consume Investigation."""
        return Investigation(
            id=self.id,
            title=self.title,
            notes=self.description,
            annotations=self.annotations,
            workspace=self.workspace,
            queries=dict(self.queries),
            actions=dict(self.actions),
        )

    @classmethod
    def from_investigation(
        cls,
        inv: Investigation,
        *,
        session_id: Optional[str] = None,
        migrated_from: Optional[dict[str, str]] = None,
        copy_remarks_to_notes: bool = True,
    ) -> Session:
        """Build a Session from a legacy Investigation (migration / create)."""
        sid = validate_session_id(session_id or inv.id)
        notes: dict[str, Note] = {}
        if copy_remarks_to_notes:
            for qid, query in sorted(inv.queries.items()):
                for idx, remark in enumerate(query.remarks, start=1):
                    note_id = f"q{qid}-r{idx}"
                    # Collision-safe if somehow duplicated.
                    base = note_id
                    n = 2
                    while note_id in notes:
                        note_id = f"{base}-{n}"
                        n += 1
                    notes[note_id] = Note(
                        id=note_id,
                        title=remark.name,
                        text=remark.text,
                        query_id=qid,
                        series=list(remark.series),
                        from_=remark.from_,
                        to=remark.to,
                        source="remark",
                    )
        session = cls(
            id=sid,
            title=inv.title or sid,
            description=inv.notes,
            annotations=inv.annotations,
            workspace=inv.workspace,
            queries=dict(inv.queries),
            notes=notes,
            investigation=InvestigationDocument(title=inv.title or ""),
            actions=dict(inv.actions),
            migrated_from=dict(migrated_from) if migrated_from else None,
        )
        session.touch(created=True)
        return session

    def apply_investigation(self, inv: Investigation) -> None:
        """Pull mutable research fields from an Investigation adapter edit."""
        if inv.id != self.id:
            raise InvestigationError(
                f"Cannot apply investigation {inv.id!r} onto session {self.id!r}."
            )
        self.title = inv.title
        self.description = inv.notes
        self.annotations = inv.annotations
        self.workspace = inv.workspace
        self.queries = dict(inv.queries)
        self.actions = dict(inv.actions)
        self.sync_notes_from_remarks()
        self.touch()

    def sync_notes_from_remarks(self) -> None:
        """Ensure each query remark has a corresponding Note (idempotent)."""
        for qid, query in sorted(self.queries.items()):
            for idx, remark in enumerate(query.remarks, start=1):
                note_id = f"q{qid}-r{idx}"
                if note_id in self.notes:
                    # Refresh text/title from remark when already migrated.
                    existing = self.notes[note_id]
                    if existing.source == "remark":
                        existing.title = remark.name
                        existing.text = remark.text
                        existing.series = list(remark.series)
                        existing.from_ = remark.from_
                        existing.to = remark.to
                        existing.query_id = qid
                    continue
                base = note_id
                n = 2
                while note_id in self.notes:
                    note_id = f"{base}-{n}"
                    n += 1
                self.notes[note_id] = Note(
                    id=note_id,
                    title=remark.name,
                    text=remark.text,
                    query_id=qid,
                    series=list(remark.series),
                    from_=remark.from_,
                    to=remark.to,
                    source="remark",
                )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": self.schema_version,
            "session": {
                "id": self.id,
                "title": self.title,
            },
        }
        meta = data["session"]
        if self.description:
            meta["description"] = self.description
        if self.annotations:
            meta["annotations"] = self.annotations
        if self.created_at:
            meta["created_at"] = self.created_at
        if self.updated_at:
            meta["updated_at"] = self.updated_at
        if self.migrated_from:
            meta["migrated_from"] = dict(self.migrated_from)

        data["workspace"] = self.workspace.to_dict()
        data["queries"] = [
            self.queries[k].to_dict() for k in sorted(self.queries)
        ]
        data["notes"] = [
            self.notes[k].to_dict() for k in sorted(self.notes)
        ]
        data["analytical_configs"] = [
            self.analytical_configs[k].to_dict()
            for k in sorted(self.analytical_configs)
        ]
        data["investigation"] = self.investigation.to_dict()
        data["actions"] = [
            self.actions[k].to_dict() for k in sorted(self.actions)
        ]
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Session:
        if not isinstance(data, Mapping):
            raise InvestigationError("Session file must be a mapping.")
        version = data.get("schema_version", SESSION_SCHEMA_VERSION)
        try:
            version = int(version)
        except (TypeError, ValueError) as exc:
            raise InvestigationError(
                "Session schema_version must be an integer."
            ) from exc
        if version != SESSION_SCHEMA_VERSION:
            raise InvestigationError(
                f"Unsupported session schema_version {version}; "
                f"expected {SESSION_SCHEMA_VERSION}."
            )

        meta = data.get("session")
        if not isinstance(meta, Mapping):
            raise InvestigationError(
                "Session file requires a 'session' mapping."
            )
        session_id = meta.get("id")
        if not session_id or not isinstance(session_id, str):
            raise InvestigationError("Session requires a string session.id.")
        validate_session_id(session_id)
        title = meta.get("title")
        if title is None:
            title = session_id
        if not isinstance(title, str) or not title.strip():
            raise InvestigationError("Session title must be a non-empty string.")

        description = meta.get("description")
        if description is not None and not isinstance(description, str):
            raise InvestigationError("Session description must be a string.")
        annotations = meta.get("annotations")
        if annotations is not None and not isinstance(annotations, str):
            raise InvestigationError("Session annotations must be a string.")

        created_at = meta.get("created_at")
        updated_at = meta.get("updated_at")
        for label, value in (
            ("created_at", created_at),
            ("updated_at", updated_at),
        ):
            if value is not None and not isinstance(value, str):
                raise InvestigationError(f"Session {label} must be a string.")

        migrated_from = meta.get("migrated_from")
        if migrated_from is not None:
            if not isinstance(migrated_from, Mapping):
                raise InvestigationError(
                    "Session migrated_from must be a mapping."
                )
            migrated_from = {
                str(k): str(v) for k, v in migrated_from.items()
            }

        workspace = _load_workspace(data, session_id)
        queries = _load_queries(data, session_id)

        raw_notes = data.get("notes", [])
        if raw_notes is None:
            raw_notes = []
        if not isinstance(raw_notes, list):
            raise InvestigationError("Session notes must be a list.")
        notes: dict[str, Note] = {}
        for n, item in enumerate(raw_notes, start=1):
            note = Note.from_dict(item, label=f"Session note {n}")
            if note.id in notes:
                raise InvestigationError(f"Duplicate note id {note.id!r}.")
            notes[note.id] = note

        raw_configs = data.get("analytical_configs", [])
        if raw_configs is None:
            raw_configs = []
        if not isinstance(raw_configs, list):
            raise InvestigationError(
                "Session analytical_configs must be a list."
            )
        analytical_configs: dict[str, AnalyticalConfig] = {}
        for n, item in enumerate(raw_configs, start=1):
            cfg = AnalyticalConfig.from_dict(item)
            if cfg.id in analytical_configs:
                raise InvestigationError(
                    f"Duplicate analytical config id {cfg.id!r}."
                )
            analytical_configs[cfg.id] = cfg

        investigation = InvestigationDocument.from_dict(
            data.get("investigation")
        )

        raw_actions = data.get("actions")
        if not isinstance(raw_actions, list) or not raw_actions:
            raise InvestigationError(
                f"Session {session_id!r} must list at least one action."
            )
        actions: dict[int, Action] = {}
        for item in raw_actions:
            action = Action.from_dict(item)
            if action.id in actions:
                raise InvestigationError(f"Duplicate action id {action.id}.")
            actions[action.id] = action

        session = cls(
            id=session_id,
            title=title.strip(),
            schema_version=version,
            description=_normalize_text(description),
            annotations=_normalize_text(annotations),
            workspace=workspace,
            queries=queries,
            notes=notes,
            analytical_configs=analytical_configs,
            investigation=investigation,
            actions=actions,
            created_at=created_at,
            updated_at=updated_at,
            migrated_from=migrated_from,
        )
        session.validate()
        return session

    @classmethod
    def new(
        cls,
        session_id: str,
        *,
        title: Optional[str] = None,
        description: Optional[str] = None,
        annotations: Optional[str] = None,
    ) -> Session:
        inv = Investigation.new(
            session_id,
            title=title if title is not None else session_id,
            notes=description,
            annotations=annotations,
        )
        session = cls.from_investigation(
            inv, session_id=session_id, copy_remarks_to_notes=False
        )
        session.investigation = InvestigationDocument(title="")
        return session
