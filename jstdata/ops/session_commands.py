"""Canonical Session operations and their shared command vocabulary."""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from typing import Any

from ..investigation.active import try_load_active
from ..investigation.analytical import AnalyticalConfig
from ..investigation.model import Query
from ..investigation.session import InvestigationBlock, Note
from ..investigation import session_store as sessions
from .result import OperationError
from .runner import get_store, run_operation
from .serialize import serialize_timeseries
from .targeting import ResearchTarget


@dataclass(frozen=True)
class Command:
    help: str
    fields: str = ""
    writes: bool = False

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(self.fields.split())


# Field order is also the positional order in the palette. Put rarely used
# arguments behind named options; an object input is available on every surface.
COMMANDS = {
    "search.entities": Command("Find entities", "query limit offset taxonomy metric mode relation relation_direction relation_taxonomy"),
    "search.metrics": Command("Find metrics", "query limit offset taxonomy entity mode"),
    "coverage.preview": Command("Preview series coverage", "metric entity limit offset"),
    "taxonomy.list": Command("List catalog populations", "limit offset"),
    "taxonomy.entities": Command("List population members", "taxonomy_id limit offset"),
    "entity.relationships": Command("Explore entity relationships", "entity_id direction relationship relation_taxonomy taxonomy limit offset"),
    "metadata.entity": Command("Inspect an entity", "entity_id"),
    "metadata.metric": Command("Inspect a metric", "metric_id"),
    "metadata.series": Command("Inspect a series", "series_id"),
    "metadata.release": Command("Inspect a release", "release_id"),
    "session.list": Command("List Sessions"),
    "session.show": Command("Inspect the Session and its revision"),
    "session.create": Command("Create a Session", "title id description", True),
    "session.clone": Command("Clone the Session into a new local Session", "id title", True),
    "session.rename": Command("Edit the Session title or description", "title description", True),
    "session.undo": Command("Undo the last Session change", "revision", True),
    "query.list": Command("List queries"),
    "query.show": Command("Inspect a query", "query_id"),
    "query.add": Command("Create a private query", "name metric entity series frequency taxonomy head tail as_of sort_by order_by units source seasonal_adjustment", True),
    "query.patch": Command("Edit a query", "query_id name add_metric add_entity add_series remove_metric remove_entity remove_series frequency clear_frequency head tail clear_window taxonomy as_of sort_by order_by units source seasonal_adjustment", True),
    "query.remove": Command("Delete a query", "query_id", True),
    "query.inspect": Command("Inspect a query’s coverage", "query_id limit offset"),
    "query.run": Command("Run a query for raw evidence", "query_id spec"),
    "table.evaluate": Command("Evaluate an analytical table", "query_id kind view note_id"),
    "note.list": Command("List Notes and saved views"),
    "note.show": Command("Open a Note", "note_id"),
    "note.add": Command("Save a Note or view", "text title query_id view citations series from to source", True),
    "note.edit": Command("Edit a Note", "note_id text title query_id view citations series from to source", True),
    "note.remove": Command("Delete a Note", "note_id", True),
    "investigation.show": Command("Inspect the Investigation"),
    "investigation.preview": Command("Preview the content selected for publication"),
    "investigation.rename": Command("Set the Investigation title", "title", True),
    "investigation.add": Command("Add an Investigation block", "type ref content", True),
    "investigation.remove": Command("Remove an Investigation block", "position", True),
    "investigation.move": Command("Move an Investigation block", "position destination", True),
    "history.list": Command("List History", "actor object_id object_kind limit offset"),
    "history.inspect": Command("Inspect a History event", "event_id"),
    "history.rerun": Command("Rerun a History data request", "event_id"),
}

_INTS = {"query_id", "head", "tail", "position", "destination", "limit", "offset"}
_LISTS = {"metric", "entity", "series", "citations", "add_metric", "add_entity",
          "add_series", "remove_metric", "remove_entity", "remove_series", "relation"}
_FLAGS = {"clear_frequency", "clear_window"}
_ALIASES = {
    "undo": "session.undo",
    "list queries": "query.list",
    "list notes": "note.list",
    "list sessions": "session.list",
    "show history": "history.list",
}


def parse_command(text: str) -> tuple[str, dict[str, Any]] | None:
    """Parse ``query add NAME`` or ``query.add { ... }``; leave UI routes alone."""
    raw = text.strip().removeprefix(":").lstrip()
    # Keep argument spelling (including JSON and whitespace) intact.
    for label, name in sorted(
        {**{k: k for k in COMMANDS}, **{k.replace(".", " "): k for k in COMMANDS},
         **_ALIASES}.items(), key=lambda pair: -len(pair[0])
    ):
        if not re.match(re.escape(label) + r"(?:\s|$)", raw, re.IGNORECASE):
            continue
        rest = raw[len(label):].strip()
        if rest.startswith("{"):
            payload = json.loads(rest)
            if not isinstance(payload, dict):
                raise OperationError("Command input must be an object.")
            return name, payload
        args: dict[str, Any] = {}
        positional = iter(COMMANDS[name].keys)
        for token in shlex.split(rest):
            key, eq, value = token.partition("=")
            if eq:
                key = key.removeprefix("--").replace("-", "_")
            elif token.startswith("--") and token[2:].replace("-", "_") in _FLAGS:
                key, value = token[2:].replace("-", "_"), True
            else:
                key = next((k for k in positional if k not in args), "")
                value = token
                if not key:
                    raise OperationError("Too many arguments; use name=value or JSON.")
            if key in _INTS:
                value = int(value)
            elif key in _LISTS:
                value = json.loads(value) if value.startswith("[") else value.split(",")
            elif key in {"view", "spec"}:
                value = json.loads(value)
            elif key in _FLAGS and isinstance(value, str):
                if value not in ("true", "false"):
                    raise OperationError(f"{key} must be true or false.")
                value = value == "true"
            if key in args:
                raise OperationError(f"Specify {key!r} once.")
            args[key] = value
        return name, args
    return None


def session_id_for(session_id=None, *, app_dir=None):
    if session_id is None:
        from .targeting import active_session_override

        session_id = active_session_override.get()
    if session_id is None:
        active = try_load_active(app_dir=app_dir)
        if active:
            session_id = active.session or (active.investigation if sessions.session_exists(
                active.investigation, app_dir=app_dir
            ) else sessions.find_session_for_investigation(
                active.investigation, app_dir=app_dir
            ))
    if not session_id:
        raise OperationError("Choose a Session first or pass --session.")
    sessions.validate_session_id(session_id)
    return session_id


def _query(session, qid) -> Query:
    if type(qid) is not int or qid not in session.queries:
        raise OperationError(f"Unknown query {qid!r}.")
    return session.queries[qid]


def _note(session, nid) -> Note:
    if not isinstance(nid, str) or nid not in session.notes:
        raise OperationError(f"Unknown Note {nid!r}.")
    return session.notes[nid]


def _query_value(qid, data) -> Query:
    values = {"in_report": False, **data, "id": qid}
    for key in ("metric", "entity", "series"):
        values[key] = list(dict.fromkeys(x.strip() for x in values.get(key) or [] if x.strip()))
    return Query.from_dict(values)


def default_table_kind(query: Query) -> str:
    if (len(query.metric) == 1 and query.entity) or (query.series and not query.metric):
        return "time_series"
    if len(query.metric) > 1 and len(query.entity) == 1:
        return "multi_metric"
    return "cross_section"


def table_config(query, data=None, kind=None):
    if kind is None:
        kind = default_table_kind(query)
    if data is None:
        # A requested layout alone is not consent to choose one of several
        # entities or metrics. Resolve ambiguity in the evaluator.
        return AnalyticalConfig("view", kind, query.id)
    if not isinstance(data, dict):
        raise OperationError("view must be an object.")
    cfg = AnalyticalConfig.from_dict(
        {"id": "view", "query_id": query.id, "kind": kind, **data}
    )
    if cfg.query_id != query.id:
        raise OperationError("The view must refer to the selected query.")
    return cfg


def _references(session, kind, value):
    return any(b.type == kind and b.ref == str(value) for b in session.investigation.blocks)


def _mutate(session, name, args):
    if name == "session.rename":
        if "title" in args:
            title = (args.get("title") or "").strip()
            if not title:
                raise OperationError("Enter a Session title.")
            session.title = title
        if "description" in args:
            session.description = (args.get("description") or "").strip() or None
        return {"session_id": session.id, "title": session.title, "description": session.description}
    if name == "query.add":
        # Never reuse an ID visible in durable History or publication references.
        qid = max(getattr(session, "query_sequence", 0), max(session.queries, default=0)) + 1
        session.query_sequence = qid
        query = _query_value(qid, args)
        session.queries[qid] = query
        return {"query_id": qid, "query": query.to_dict()}
    if name in {"query.patch", "query.remove"}:
        q = _query(session, args.get("query_id"))
        if name == "query.remove":
            if (_references(session, "query", q.id) or any(
                note.query_id == q.id or (note.view and note.view.query_id == q.id)
                for note in session.notes.values()
            )):
                raise OperationError("Query is referenced by a Note or the Investigation.")
            session.query_sequence = max(getattr(session, "query_sequence", 0), q.id)
            del session.queries[q.id]
            return {"removed_query_id": q.id}
        before = q.to_dict()
        update = dict(before)
        for key, value in args.items():
            if key.startswith(("add_", "remove_")):
                action, field = key.split("_", 1)
                old = update.get(field, [])
                if action == "add":
                    update[field] = list(dict.fromkeys([*old, *value]))
                else:
                    update[field] = [item for item in old if item not in value]
            elif key not in {"query_id", "clear_frequency", "clear_window"}:
                update[key] = value
        if args.get("clear_frequency"):
            update.pop("frequency", None)
        if args.get("clear_window"):
            update.pop("head", None)
            update.pop("tail", None)
        elif args.get("head") is not None and "tail" not in args:
            update.pop("tail", None)
        elif args.get("tail") is not None and "head" not in args:
            update.pop("head", None)
        query = _query_value(q.id, update)
        session.queries[q.id] = query
        return {"query_id": q.id, "query": query.to_dict(), "before": before}
    if name.startswith("note."):
        old = None if name == "note.add" else _note(session, args.get("note_id"))
        if name == "note.remove":
            if _references(session, "note", old.id):
                raise OperationError("Remove this Note from the Investigation first.")
            session.note_sequence = max(
                getattr(session, "note_sequence", 0),
                int(old.id[2:]) if re.fullmatch(r"n-\d+", old.id) else 0,
            )
            del session.notes[old.id]
            return {"removed_note_id": old.id}
        if old is None:
            used = [int(n[2:]) for n in session.notes if re.fullmatch(r"n-\d+", n)]
            session.note_sequence = max(getattr(session, "note_sequence", 0), max(used, default=0)) + 1
        nid = old.id if old else f"n-{session.note_sequence}"
        payload = {**(old.to_dict() if old else {}), **args, "id": nid}
        view = payload.get("view")
        if view is not None:
            if not isinstance(view, dict):
                raise OperationError("view must be an object.")
            qid = view.get("query_id", payload.get("query_id"))
            cfg = table_config(_query(session, qid), view)
            payload.update(query_id=qid, view=cfg.to_dict())
            payload.pop("analytical_config_id", None)
        if payload.get("query_id") is not None:
            _query(session, payload["query_id"])
        note = Note.from_dict(payload)
        if not (note.text.strip() or session.note_view(note) or note.observation_cites()):
            raise OperationError("A Note needs some text, evidence, or a view.")
        session.notes[nid] = note
        return {"note_id": nid, "note": note.to_dict()}
    doc = session.investigation
    if name == "investigation.rename":
        doc.title = args.get("title") or ""
    elif name == "investigation.add":
        block = InvestigationBlock.from_dict(args, label="Investigation block")
        if block.type == "note":
            _note(session, block.ref)
        elif block.type == "query":
            if not (block.ref or "").isdigit():
                raise OperationError("A query block needs a query ID.")
            _query(session, int(block.ref))
        elif block.type != "markdown" or not (block.content or "").strip():
            raise OperationError("Choose a Note, query, or non-empty markdown block.")
        doc.blocks.append(block)
    elif name in {"investigation.remove", "investigation.move"}:
        position = args.get("position", 0)
        if not 1 <= position <= len(doc.blocks):
            raise OperationError("Position is outside the Investigation.")
        if name == "investigation.move":
            destination = args.get("destination", 0)
            if not 1 <= destination <= len(doc.blocks):
                raise OperationError("Destination is outside the Investigation.")
            doc.blocks.insert(destination - 1, doc.blocks.pop(position - 1))
        else:
            doc.blocks.pop(position - 1)
    return doc.to_dict()


def validate_request(name: str, inputs: dict[str, Any]) -> dict[str, Any]:
    if name not in COMMANDS:
        raise OperationError(f"Unknown operation {name!r}.")
    if not isinstance(inputs, dict):
        raise OperationError("Operation input must be an object.")
    extra = inputs.keys() - set(COMMANDS[name].keys)
    if extra:
        raise OperationError(f"Unexpected {name} field(s): {', '.join(sorted(extra))}.")
    for key, value in inputs.items():
        if value is None:
            if key in {"query_id", "note_id", "event_id", "limit", "position", "destination"} and not (
                key == "query_id" and name.startswith("note.")
            ):
                raise OperationError(f"{key} cannot be null.")
            continue
        if key in _INTS:
            valid = type(value) is int and value >= (0 if key == "offset" else 1)
        elif key == "object_kind":
            valid = value in ("query", "note")
        elif key in _FLAGS:
            valid = type(value) is bool
        elif key in _LISTS:
            valid = isinstance(value, list) and all(
                isinstance(item, dict if key == "citations" else str) for item in value
            )
        elif key in {"view", "spec"}:
            valid = isinstance(value, dict)
        else:
            valid = isinstance(value, str) or key == "ref" and type(value) is int
        if not valid:
            raise OperationError(f"Invalid value for {key!r}. See the {name} arguments.")
    return inputs


def execute(
    name: str, inputs: dict[str, Any], *, client=None, session_id=None,
    actor=None, app_dir=None, use_cache=True, should_cancel=None,
):
    """Validate and execute one operation for any interaction surface."""
    args = validate_request(name, inputs)
    if name == "session.undo" and not args.get("revision"):
        raise OperationError("Undo needs the revision from session.show or the last edit.")
    if name in {"session.list", "session.create"}:
        def lifecycle():
            if name == "session.create":
                session = sessions.create_session(args.get("id"), title=args.get("title"), description=args.get("description"), app_dir=app_dir)
                return {"session_id": session.id, "title": session.title}
            return [
                {"session_id": sid, "title": session.title if (session := sessions.try_load_session(sid, app_dir=app_dir)) else sid}
                for sid in sessions.list_sessions(app_dir=app_dir)
            ]
        return run_operation(name, lifecycle, inputs=args, actor=actor, app_dir=app_dir, use_cache=False)

    if name.startswith(("search.", "metadata.", "taxonomy.", "coverage.", "entity.")):
        from . import discovery
        from .runner import reset_default_actor, set_default_actor
        from .targeting import active_session_override

        calls = {
            "search.entities": discovery.search_entities, "search.metrics": discovery.search_metrics,
            "metadata.entity": discovery.get_entity_metadata, "metadata.metric": discovery.get_metric_metadata,
            "metadata.series": discovery.get_series_metadata, "metadata.release": discovery.get_release_metadata,
            "coverage.preview": discovery.coverage_preview, "taxonomy.list": discovery.list_taxonomies,
            "taxonomy.entities": discovery.taxonomy_entities, "entity.relationships": discovery.entity_relationships,
        }
        required = COMMANDS[name].keys[0]
        if name not in {"taxonomy.list", "coverage.preview", "search.entities", "search.metrics"} and not args.get(required):
            raise OperationError(f"{name} requires {required}.")
        token = set_default_actor(actor) if actor else None
        target_token = active_session_override.set(session_id) if session_id is not None else None
        try:
            return calls[name](client, **args, app_dir=app_dir, use_cache=use_cache)
        finally:
            if target_token is not None:
                active_session_override.reset(target_token)
            if token is not None:
                reset_default_actor(token)

    sid = session_id_for(session_id, app_dir=app_dir)
    if not sessions.session_exists(sid, app_dir=app_dir):
        raise OperationError(f"Unknown Session {sid!r}.")
    target = ResearchTarget(sid, sid, None, sid)

    if name == "session.clone":
        def clone():
            snapshot = sessions.clone_session(
                sid, session_id=args.get("id"), title=args.get("title"), app_dir=app_dir,
            )
            return {"session_id": snapshot.id, "title": snapshot.title}

        return run_operation(name, clone, inputs=args, target=target, app_dir=app_dir,
                             actor=actor, use_cache=False)

    def read():
        if name == "session.show":
            snapshot, revision = sessions.load_session_snapshot(sid, app_dir=app_dir)
            return {**snapshot.to_dict(), "revision": revision}
        session = sessions.load_session(sid, app_dir=app_dir)
        if name == "query.list":
            return [q.to_dict() for q in session.queries.values()]
        if name == "query.show":
            return _query(session, args.get("query_id")).to_dict()
        if name == "query.inspect":
            from ..investigation.api import inspect_query
            from .serialize import jsonable

            q = _query(session, args.get("query_id"))
            return jsonable(inspect_query(session.to_investigation(), q.id, client=client,
                                          limit=args.get("limit", 50), offset=args.get("offset", 0)))
        if name == "query.run":
            spec = args.get("spec")
            if spec is not None and args.get("query_id") is not None:
                raise OperationError("Choose a query ID or an inline query spec.")
            query = (_query_value(0, validate_request("query.add", spec)) if spec is not None
                     else _query(session, args.get("query_id")))
            if query.is_empty() and not query.taxonomy:
                raise OperationError("Add resources to the query before running it.")
            rows = query.execute(client)
            return {"query": query.to_dict(), "records": serialize_timeseries(rows), "record_count": len(rows),
                    "saved_query_id": query.id or None}
        if name == "note.list":
            return [note.to_dict() for note in session.notes.values()]
        if name == "note.show":
            return _note(session, args.get("note_id")).to_dict()
        if name == "table.evaluate":
            from ..investigation.analytical import evaluate_table

            nid = args.get("note_id")
            saved = session.note_view(_note(session, nid)) if nid else None
            if nid and saved is None:
                raise OperationError("This Note has no view.")
            q = _query(session, saved.query_id if saved else args.get("query_id"))
            return evaluate_table(client, q, saved or table_config(q, args.get("view"), args.get("kind")),
                                  should_cancel=should_cancel)
        if name == "investigation.show":
            return session.investigation.to_dict()
        if name == "investigation.preview":
            return session.to_publication_investigation().to_dict()
        log = get_store(app_dir=app_dir)
        lineage = session.migrated_from or {}
        targets = {(sid, sid)}
        if lineage.get("project") and lineage.get("investigation"):
            targets.add((lineage["project"], lineage["investigation"]))
        if name == "history.list":
            from heapq import merge
            from itertools import islice

            from .event_present import event_objects

            def events(pid, iid):
                offset = 0
                while page := log.list_events(project_id=pid, investigation_id=iid,
                                              actor=args.get("actor"), limit=100, offset=offset):
                    yield from page
                    offset += len(page)
                    if len(page) < 100:
                        break

            kind = args.get("object_kind")
            ident = args.get("object_id")
            fields = (f"{kind}_id",) if kind else ("query_id", "note_id")

            def matches(value):
                return value is not None and str(value) == ident

            def included(row):
                if kind and kind not in event_objects(row):
                    return False
                if not ident:
                    return True
                inputs = row.get("inputs") or {}
                if any(matches(inputs.get(field)) for field in fields):
                    return True
                view = inputs.get("view")
                if ("query_id" in fields and isinstance(view, dict)
                        and matches(view.get("query_id"))):
                    return True
                if (row["operation"] == "investigation.add"
                        and f"{inputs.get('type')}_id" in fields and matches(inputs.get("ref"))):
                    return True
                if not row.get("artifact_id") or not row["operation"].startswith(("note.", "query.")):
                    return False
                try:
                    data = log.load_artifact_data(row["artifact_id"])
                except (KeyError, OSError, ValueError):
                    return False
                return isinstance(data, dict) and any(
                    matches(data.get(field, data.get(f"removed_{field}"))) for field in fields
                )

            offset = args.get("offset") or 0
            merged = merge(*(events(*target) for target in sorted(targets)),
                           key=lambda event: event["completed_at"], reverse=True)
            return list(islice(filter(included, merged), offset, offset + (args.get("limit") or 60)))
        event_id = args.get("event_id") or ""
        if not event_id:
            raise OperationError("Choose a History event.")
        try:
            event = log.get_event(event_id)
        except KeyError as exc:
            raise OperationError(str(exc)) from exc
        if (event["project_id"], event["investigation_id"]) not in targets:
            raise OperationError("Event does not belong to this Session.")
        if name == "history.rerun":
            operation = event["operation"]
            previous = event["inputs"]
            if operation == "table.evaluate" or (
                operation in {"query.run", "query.inspect"} and set(previous) <= set(COMMANDS[operation].keys)
            ):
                return execute(operation, previous, client=client, session_id=sid,
                               actor=actor, app_dir=app_dir, use_cache=False)
            from .rerun import rerun_event
            from .runner import reset_default_actor, set_default_actor
            from .targeting import active_session_override

            token = active_session_override.set(None)
            actor_token = set_default_actor(actor) if actor else None
            try:
                return rerun_event(event_id, refresh=True, client=client, app_dir=app_dir)
            finally:
                active_session_override.reset(token)
                if actor_token is not None:
                    reset_default_actor(actor_token)
        artifact = event.get("artifact")
        return {"event": event, "artifact": artifact["data"] if artifact else None}

    if name == "history.rerun":
        return read()
    if name in {"history.list", "history.inspect"}:
        from .result import OperationResult

        return OperationResult(name, "success", "", data=read(),
                               project_id=sid, investigation_id=sid, actor=actor)
    if name == "session.undo":
        def operation():
            restored = sessions.restore_session_from_backup(
                sid, app_dir=app_dir, expected_current=args["revision"]
            )
            return {"session_id": restored.id}
    elif COMMANDS[name].writes:
        def operation():
            data, revision = sessions.edit_session(
                sid, lambda session: _mutate(session, name, args), app_dir=app_dir, with_revision=True,
            )
            return {**data, "revision": revision}
    else:
        operation = read
    return run_operation(name, operation, inputs=args, target=target, app_dir=app_dir,
                         actor=actor, use_cache=False)
