"""Structured prompt→response telemetry for the Research assistant.

Writes to ``~/.jstdata/logs/assistant.log`` (separate from the general
debug.log). Each utterance gets a ``run_id``; stages carry ``dt_ms`` from
start so you can ``tail -f`` the path and see timing + picks.

``format_assistant_log`` turns those machine lines into a readable
prompt→response narrative for ``jst assistant log``.
"""

from __future__ import annotations

import ast
import itertools
import re
import time
from pathlib import Path
from typing import Any, Optional

from ..debug_log import debug_log, log_path

_COUNTER = itertools.count(1)
_LOG_NAME = "assistant.log"

_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(?P<ms>\d{3})\s+"
    r"pid=(?P<pid>\d+)\s+tid=(?P<tid>\S+)\s+"
    r"(?P<event>\S+)(?P<rest>.*)$"
)
_KEY_RE = re.compile(r"(?:^|\s)([A-Za-z_][\w]*)=")

# Human labels for stage / event names (after stripping "assistant.").
_STAGE_LABELS: dict[str, str] = {
    "start": "start",
    "progress": "status",
    "reject": "retry — avoid prior pick",
    "retry_reject": "retry — remembered rejection",
    "plan_begin": "planning",
    "plan_model_raw": "planner model result",
    "plan_fallback": "planner fell back to heuristics",
    "plan": "plan settled",
    "release_search": "search releases",
    "release_via_entity": "releases via entity",
    "entity_search_begin": "entity search",
    "entity_search": "entity hits",
    "entity_pick": "picked entity",
    "metric_queries": "metric search phrases",
    "ticker_link": "linked security ticker",
    "metric_miss": "metric miss",
    "metric_no_coverage": "metric lacks coverage",
    "metric_pick": "picked metric",
    "done": "result",
    "accept_begin": "accept",
    "accept_ok": "accept ok",
    "accept_fail": "accept failed",
    "llm.begin": "local model — start",
    "llm.done": "local model — done",
    "llm.skip": "local model — skipped",
    "llm.fail": "local model — failed",
    "llm.popen_fail": "local model — could not launch",
}

# Prefer these field labels in the readable view.
_FIELD_LABELS: dict[str, str] = {
    "utterance": "you asked",
    "source": "trigger",
    "text": "note",
    "hints": "avoid labels",
    "entity_ids": "avoid entities",
    "release_ids": "avoid releases",
    "metric_ids": "avoid metrics",
    "planner": "planner",
    "plan_text": "planner input",
    "plan": "plan",
    "planned": "model JSON",
    "ok": "parsed JSON",
    "reason": "reason",
    "query": "query",
    "phrase": "phrase",
    "phrases": "phrases",
    "hits": "hits",
    "entity_id": "entity id",
    "entity_label": "entity",
    "rank_q": "ranked against",
    "candidates": "candidates considered",
    "metric_queries": "metric phrases",
    "metric_id": "metric id",
    "label": "label",
    "scoped": "entity-scoped search",
    "first": "top hit id",
    "ticker_id": "ticker",
    "op": "op",
    "title": "title",
    "entity": "entities",
    "metric": "metrics",
    "release_id": "release id",
    "payload": "payload",
    "error": "error",
    "user_chars": "prompt chars",
    "max_tokens": "max tokens",
    "cli": "llama-cli",
    "exit": "process exit",
    "raw_chars": "raw output chars",
    "cleaned_chars": "cleaned chars",
    "parsed_ok": "JSON parsed",
    "cleaned_preview": "model output",
}


def assistant_log_path(*, app_dir: Optional[Path] = None) -> Path:
    return log_path(app_dir=app_dir, name=_LOG_NAME)


class AssistantTrace:
    """One propose/accept pipeline run."""

    def __init__(
        self,
        *,
        app_dir: Optional[Path] = None,
        utterance: str = "",
        source: str = "propose",
    ) -> None:
        self.app_dir = app_dir
        self.run_id = f"a{int(time.time())}-{next(_COUNTER)}"
        self.t0 = time.monotonic()
        self.utterance = (utterance or "")[:240]
        self.source = source
        self.stage(
            "start",
            source=source,
            utterance=self.utterance,
            log=str(assistant_log_path(app_dir=app_dir)),
        )

    def _dt_ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000)

    def stage(self, name: str, **fields: Any) -> None:
        """Append one stage line (never raises)."""
        # Remap keys that collide with debug_log(message, *, app_dir, name, **fields).
        payload: dict[str, Any] = {}
        for key, value in fields.items():
            if key == "message":
                key = "text"
            elif key in {"app_dir", "name"}:
                key = f"field_{key}"
            payload[key] = _short(value)
        debug_log(
            f"assistant.{name}",
            app_dir=self.app_dir,
            name=_LOG_NAME,
            run_id=self.run_id,
            dt_ms=self._dt_ms(),
            **payload,
        )

    def finish(self, op: dict[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(op, dict):
            self.stage("done", op_type=type(op).__name__)
            return op
        kind = op.get("op")
        extra: dict[str, Any] = {"op": kind}
        if kind == "query.propose":
            extra["entity"] = op.get("entity")
            extra["metric"] = op.get("metric")
            extra["title"] = op.get("title")
        elif kind == "release.propose":
            extra["release_id"] = op.get("release_id")
            extra["label"] = op.get("label")
        elif kind in {"clarify", "unavailable"}:
            extra["message"] = op.get("message")
        self.stage("done", **extra)
        return op


def format_assistant_log(
    text: str,
    *,
    max_lines: int | None = 80,
) -> str:
    """Render raw assistant.log text as a readable prompt→response narrative."""
    raw_lines = text.splitlines()
    if max_lines is not None and max_lines > 0:
        raw_lines = raw_lines[-max_lines:]
    events = [e for e in (_parse_log_line(ln) for ln in raw_lines) if e]
    if not events:
        if raw_lines:
            return "\n".join(raw_lines)
        return "(empty)"

    # Group by run_id; orphan llm lines (no run_id) attach to the open run.
    runs: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    open_run: dict[str, Any] | None = None

    for ev in events:
        rid = ev["fields"].get("run_id")
        if isinstance(rid, str) and rid:
            run = by_id.get(rid)
            if run is None:
                run = {
                    "id": rid,
                    "ts": ev["ts"],
                    "events": [],
                }
                by_id[rid] = run
                runs.append(run)
            open_run = run
            run["events"].append(ev)
            continue
        if open_run is not None and str(ev["event"]).startswith("assistant.llm."):
            open_run["events"].append(ev)
            continue
        # Standalone (rare)
        orphan = {"id": None, "ts": ev["ts"], "events": [ev]}
        runs.append(orphan)
        open_run = orphan

    blocks: list[str] = []
    for run in runs:
        blocks.append(_format_run(run))
    return "\n\n".join(blocks)


def _parse_log_line(line: str) -> dict[str, Any] | None:
    m = _LINE_RE.match(line.rstrip("\n"))
    if not m:
        return None
    fields = _parse_fields(m.group("rest") or "")
    return {
        "ts": m.group("ts"),
        "ms": m.group("ms"),
        "pid": m.group("pid"),
        "tid": m.group("tid"),
        "event": m.group("event"),
        "fields": fields,
        "raw": line,
    }


def _parse_fields(rest: str) -> dict[str, Any]:
    """Parse `` key={python!r}`` tails from debug_log."""
    out: dict[str, Any] = {}
    matches = list(_KEY_RE.finditer(rest))
    for i, m in enumerate(matches):
        key = m.group(1)
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(rest)
        raw = rest[start:end].strip()
        try:
            out[key] = ast.literal_eval(raw)
        except (SyntaxError, ValueError):
            out[key] = raw
    return out


def _format_run(run: dict[str, Any]) -> str:
    rid = run.get("id") or "—"
    events: list[dict[str, Any]] = run["events"]
    clock = _clock(events[0]["ts"]) if events else ""
    ask = ""
    for ev in events:
        u = ev["fields"].get("utterance")
        if u:
            ask = str(u)
            break
    header = f"── {clock}  run {rid}"
    if ask:
        header += f'  ·  "{_ellipsize(ask, 72)}"'
    header += " ──"
    lines = [header]
    for ev in events:
        lines.extend(_format_event(ev))
    # Trailing elapsed if we have a done/accept
    last_dt = None
    for ev in reversed(events):
        dt = ev["fields"].get("dt_ms")
        if isinstance(dt, int):
            last_dt = dt
            break
    if last_dt is not None and last_dt > 0:
        lines.append(f"  ({_fmt_ms(last_dt)} from start)")
    return "\n".join(lines)


def _format_event(ev: dict[str, Any]) -> list[str]:
    event = str(ev["event"])
    stage = event[10:] if event.startswith("assistant.") else event
    fields = dict(ev["fields"])
    # Drop noise always shown in the header / grouping.
    for drop in ("run_id", "log", "pid"):
        fields.pop(drop, None)
    dt = fields.pop("dt_ms", None)
    dt_s = f"  +{_fmt_ms(dt)}" if isinstance(dt, int) and dt > 0 else ""

    label = _STAGE_LABELS.get(stage, stage.replace("_", " ").replace(".", " · "))

    if stage == "start":
        # Header already has the ask; only note non-default trigger.
        src = fields.get("source")
        if src and src != "propose":
            return [f"  ▶ start ({src}){dt_s}"]
        return []

    if stage == "progress":
        note = fields.get("text") or fields.get("note") or ""
        return [f"  · {note}{dt_s}"]

    if stage == "done":
        return _format_done(fields, dt_s)

    if stage.startswith("llm."):
        return _format_llm(stage, fields, dt_s, label)

    # Generic stage with labeled fields underneath.
    out = [f"  ▸ {label}{dt_s}"]
    out.extend(_format_fields(fields, indent="      "))
    return out


def _format_done(fields: dict[str, Any], dt_s: str) -> list[str]:
    op = fields.pop("op", None) or fields.pop("op_type", None)
    lines = [f"  ★ result{dt_s}"]
    if op == "query.propose":
        lines.append("      proposing a query")
        if fields.get("title"):
            lines.append(f"      title: {fields.pop('title')}")
        if "entity" in fields:
            lines.append(f"      entities: {_fmt_value(fields.pop('entity'))}")
        if "metric" in fields:
            lines.append(f"      metrics: {_fmt_value(fields.pop('metric'))}")
    elif op == "release.propose":
        lines.append("      proposing a release / filing")
        if fields.get("label"):
            lines.append(f"      {_fmt_value(fields.pop('label'))}")
        if "release_id" in fields:
            lines.append(f"      release id: {fields.pop('release_id')}")
        fields.pop("title", None)
    elif op == "clarify":
        lines.append("      asking you to clarify")
        msg = fields.pop("text", None) or fields.pop("message", None)
        if msg:
            lines.append(f"      {_fmt_value(msg)}")
    elif op == "unavailable":
        lines.append("      unavailable / cancelled")
        msg = fields.pop("text", None) or fields.pop("message", None)
        if msg:
            lines.append(f"      {_fmt_value(msg)}")
    elif op:
        lines.append(f"      op: {op}")
    lines.extend(_format_fields(fields, indent="      "))
    return lines


def _format_llm(
    stage: str, fields: dict[str, Any], dt_s: str, label: str
) -> list[str]:
    # Prefer wall time on llm.done (it's local to the call, not run start).
    own_dt = fields.pop("dt_ms", None)
    if isinstance(own_dt, int):
        dt_s = f"  {_fmt_ms(own_dt)}"
    lines = [f"  ▸ {label}{dt_s}"]
    if stage == "llm.done":
        ok = fields.pop("parsed_ok", None)
        exit_code = fields.pop("exit", None)
        bits = []
        if ok is True:
            bits.append("JSON ok")
        elif ok is False:
            bits.append("JSON failed")
        if exit_code is not None:
            bits.append(f"exit={exit_code}")
        if bits:
            lines[0] = f"  ▸ {label}{dt_s}  ({', '.join(bits)})"
        preview = fields.pop("cleaned_preview", None)
        # Drop char counters unless useful — keep one line of summary.
        raw_c = fields.pop("raw_chars", None)
        clean_c = fields.pop("cleaned_chars", None)
        if raw_c is not None or clean_c is not None:
            lines.append(
                f"      size: raw={raw_c} → cleaned={clean_c} chars"
            )
        if preview:
            # Strip llama-cli footer noise for readability.
            preview_s = str(preview)
            for marker in ("\n\n[ Prompt:", "\nExiting..."):
                if marker in preview_s:
                    preview_s = preview_s.split(marker, 1)[0].rstrip()
            lines.append(f"      output: {_ellipsize(preview_s, 120)}")
        fields.pop("cli", None)
    elif stage == "llm.begin":
        fields.pop("cli", None)  # path is noise once status shows it
    lines.extend(_format_fields(fields, indent="      "))
    return lines


def _format_fields(fields: dict[str, Any], *, indent: str) -> list[str]:
    lines: list[str] = []
    # Stable, meaningful order when known.
    preferred = [
        "planner",
        "plan_text",
        "plan",
        "planned",
        "ok",
        "reason",
        "query",
        "phrase",
        "phrases",
        "hits",
        "entity_label",
        "entity_id",
        "rank_q",
        "candidates",
        "metric_queries",
        "metric_id",
        "label",
        "scoped",
        "ticker_id",
        "hints",
        "entity_ids",
        "release_ids",
        "metric_ids",
        "text",
        "title",
        "entity",
        "metric",
        "release_id",
        "op",
        "error",
        "user_chars",
        "max_tokens",
        "source",
        "utterance",
        "payload",
        "first",
        "cleaned_preview",
    ]
    keys = [k for k in preferred if k in fields]
    keys.extend(sorted(k for k in fields if k not in preferred))
    for key in keys:
        value = fields[key]
        if value is None or value == "" or value == [] or value == {}:
            continue
        if key == "source" and value == "propose":
            continue
        label = _FIELD_LABELS.get(key, key.replace("_", " "))
        # Booleans as yes/no for scoped etc.
        if isinstance(value, bool):
            shown = "yes" if value else "no"
        else:
            shown = _fmt_value(value)
        lines.append(f"{indent}{label}: {shown}")
    return lines


def _fmt_value(value: Any) -> str:
    if isinstance(value, str):
        return _ellipsize(value, 140)
    if isinstance(value, (list, tuple)):
        if not value:
            return "(none)"
        # list of (id, label) pairs from entity hits
        if (
            value
            and isinstance(value[0], (list, tuple))
            and len(value[0]) == 2
        ):
            parts = [f"{lab} ({rid})" for rid, lab in value[:6]]
            extra = f" …+{len(value) - 6}" if len(value) > 6 else ""
            return ", ".join(parts) + extra
        if all(isinstance(x, str) for x in value):
            return ", ".join(_ellipsize(x, 40) for x in value[:8]) + (
                f" …+{len(value) - 8}" if len(value) > 8 else ""
            )
        return _ellipsize(repr(value), 140)
    if isinstance(value, dict):
        # Compact plan dicts
        parts = []
        for k, v in list(value.items())[:8]:
            parts.append(f"{k}={_ellipsize(str(v), 48)}")
        extra = f" …+{len(value) - 8}" if len(value) > 8 else ""
        return "{" + ", ".join(parts) + "}" + extra
    return _ellipsize(repr(value), 140)


def _fmt_ms(ms: Any) -> str:
    try:
        n = int(ms)
    except (TypeError, ValueError):
        return "?"
    if n < 1000:
        return f"{n}ms"
    return f"{n / 1000:.1f}s"


def _clock(ts: str) -> str:
    # 2026-12-10T21:22:18 → 21:22:18
    if "T" in ts:
        return ts.split("T", 1)[1]
    return ts


def _ellipsize(s: str, limit: int) -> str:
    s = s.replace("\n", " ").strip()
    if len(s) <= limit:
        return s
    return s[: limit - 1] + "…"


def _short(value: Any, *, limit: int = 160) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[: limit - 1] + "…"
    if isinstance(value, (list, tuple)) and len(value) > 12:
        head = list(value[:12])
        return head + [f"…(+{len(value) - 12})"]
    if isinstance(value, dict) and len(value) > 12:
        items = list(value.items())[:12]
        return dict(items)
    return value
