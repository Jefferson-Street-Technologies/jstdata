"""Configuration and headless evaluation of query-bound Research tables."""

from __future__ import annotations

from concurrent.futures import CancelledError
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from math import isfinite
from typing import Any, Callable, Literal, Mapping, Optional, Sequence

from ..client import MAX_QUERY_OBSERVATION_DEPTH, MAX_QUERY_SERIES_LIMIT
from .model import (
    InvestigationError,
    Query,
    ResearchContext,
    Workspace,
    _normalize_text,
)

AnalyticalKind = Literal["time_series", "cross_section", "multi_metric"]
ObservationPolicy = Literal["latest", "latest_common"]

_VALID_KINDS: frozenset[str] = frozenset(
    {"time_series", "cross_section", "multi_metric"}
)
_VALID_POLICIES: frozenset[str] = frozenset({"latest", "latest_common"})

DEFAULT_HISTORY_TAIL = 24
MAX_TABLE_SERIES = 200
_HISTORY_PAGE = 100
_MAX_DATED_OBSERVATIONS = 1000


@dataclass
class CompatibilityIssue:
    """One hard-block reason for an analytical configuration."""

    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


@dataclass
class CompatibilityReport:
    ok: bool
    issues: list[CompatibilityIssue] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return not self.ok

    def summary(self) -> str:
        if self.ok:
            return "compatible"
        return " · ".join(i.message for i in self.issues)


@dataclass
class ObservationCite:
    """Reference to observations (filters), not a copied value snapshot."""

    series: list[str] = field(default_factory=list)
    metric: Optional[str] = None
    entity: Optional[str] = None
    from_: Optional[str] = None
    to: Optional[str] = None

    def is_empty(self) -> bool:
        return not (self.series or self.metric or self.entity or self.from_ or self.to)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.series:
            data["series"] = list(self.series)
        if self.metric:
            data["metric"] = self.metric
        if self.entity:
            data["entity"] = self.entity
        if self.from_ is not None:
            data["from"] = self.from_
        if self.to is not None:
            data["to"] = self.to
        return data

    @classmethod
    def from_dict(cls, data: Any, *, label: str) -> ObservationCite:
        if not isinstance(data, Mapping):
            raise InvestigationError(f"{label} must be a mapping.")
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
        metric = data.get("metric")
        entity = data.get("entity")
        for name, value in (("metric", metric), ("entity", entity)):
            if value is not None and not isinstance(value, str):
                raise InvestigationError(f"{label} {name} must be a string.")
        start = data.get("from")
        end = data.get("to")
        for name, value in (("from", start), ("to", end)):
            if value is not None and not isinstance(value, str):
                raise InvestigationError(f"{label} {name} must be a string.")
        cite = cls(
            series=series,
            metric=_normalize_text(metric),
            entity=_normalize_text(entity),
            from_=start,
            to=end,
        )
        if cite.is_empty():
            raise InvestigationError(
                f"{label} needs series, metric, entity, and/or from/to."
            )
        return cite


@dataclass
class Population:
    """Resolved metric/entity/series for an analytical table."""

    metric: list[str] = field(default_factory=list)
    entity: list[str] = field(default_factory=list)
    series: list[str] = field(default_factory=list)
    taxonomy: Optional[str] = None
    frequency: Optional[str] = None

    def is_empty(self) -> bool:
        return not (self.metric or self.entity or self.series)

    def to_research_context(self) -> ResearchContext:
        # ResearchContext has no frequency field — that stays on Query /
        # AnalyticalConfig / Population for /query and compatibility checks.
        return ResearchContext(
            metric=list(self.metric),
            entity=list(self.entity),
            series=list(self.series),
            taxonomy=self.taxonomy,
        )


@dataclass
class AnalyticalConfig:
    """How a named query becomes a coherent analytical table.

    ``query_id`` is required: interactable metrics/entities live on the query.
    Optional metric/entity/series lists on the config are subsets of the query
    (ignored if empty — full query population is used).
    """

    id: str
    kind: AnalyticalKind
    query_id: int
    name: Optional[str] = None
    metric: list[str] = field(default_factory=list)
    entity: list[str] = field(default_factory=list)
    series: list[str] = field(default_factory=list)
    observation: ObservationPolicy = "latest"
    from_: Optional[str] = None
    to: Optional[str] = None
    frequency: Optional[str] = None
    sort_by: Optional[str] = None
    history_tail: int = DEFAULT_HISTORY_TAIL
    sort_direction: Literal["asc", "desc"] = "desc"
    value_column: Optional[str] = None
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    transpose: bool = False
    chart: bool = False

    def validate(self) -> None:
        if not self.id or not isinstance(self.id, str):
            raise InvestigationError("AnalyticalConfig requires a string id.")
        if self.kind not in _VALID_KINDS:
            raise InvestigationError(
                f"AnalyticalConfig {self.id!r} kind must be one of "
                f"{sorted(_VALID_KINDS)}."
            )
        if not isinstance(self.query_id, int):
            raise InvestigationError(
                f"AnalyticalConfig {self.id!r} requires integer query_id."
            )
        if self.observation not in _VALID_POLICIES:
            raise InvestigationError(
                f"AnalyticalConfig {self.id!r} observation must be "
                f"latest or latest_common."
            )
        if self.kind == "time_series":
            if len(self.metric) > 1:
                raise InvestigationError(
                    f"AnalyticalConfig {self.id!r} time_series allows at most "
                    "one metric."
                )
        if self.kind == "multi_metric":
            if len(self.entity) > 1:
                raise InvestigationError(
                    f"AnalyticalConfig {self.id!r} multi_metric allows at most "
                    "one entity."
                )
        if self.sort_by not in (None, "id", "value"):
            raise InvestigationError("Analytical sort must be id or value.")
        if self.sort_direction not in ("asc", "desc"):
            raise InvestigationError("Sort direction must be asc or desc.")
        for key in ("min_value", "max_value"):
            value = getattr(self, key)
            if value is not None and _finite_value(value) is None:
                raise InvestigationError(f"{key} must be a finite number.")
        if (
            self.min_value is not None
            and self.max_value is not None
            and self.min_value > self.max_value
        ):
            raise InvestigationError("Minimum cannot be greater than maximum.")
        if not (1 <= self.history_tail <= MAX_QUERY_OBSERVATION_DEPTH):
            raise InvestigationError(
                f"History length must be between 1 and {MAX_QUERY_OBSERVATION_DEPTH}."
            )

    def display_label(self, query: Optional[Query] = None) -> str:
        kind_short = {
            "cross_section": "CS",
            "time_series": "TS",
            "multi_metric": "MM",
        }.get(self.kind, self.kind)
        qname = None
        if query is not None:
            qname = query.name or f"Q{query.id}"
        elif self.name:
            qname = self.name
        else:
            qname = f"Q{self.query_id}"
        return f"{kind_short} · {qname}"[:28]

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "query_id": self.query_id,
            "observation": self.observation,
        }
        if self.name:
            data["name"] = self.name
        if self.metric:
            data["metric"] = list(self.metric)
        if self.entity:
            data["entity"] = list(self.entity)
        if self.series:
            data["series"] = list(self.series)
        if self.from_ is not None:
            data["from"] = self.from_
        if self.to is not None:
            data["to"] = self.to
        if self.frequency is not None:
            data["frequency"] = self.frequency
        if self.sort_by is not None:
            data["sort_by"] = self.sort_by
        if self.history_tail != DEFAULT_HISTORY_TAIL:
            data["history_tail"] = self.history_tail
        if self.sort_direction != "desc":
            data["sort_direction"] = self.sort_direction
        for key in ("value_column", "min_value", "max_value"):
            if (value := getattr(self, key)) is not None:
                data[key] = value
        if self.transpose:
            data["transpose"] = True
        if self.chart:
            data["chart"] = True
        return data

    @classmethod
    def from_dict(cls, data: Any) -> AnalyticalConfig:
        if not isinstance(data, Mapping):
            raise InvestigationError("AnalyticalConfig must be a mapping.")
        cid = data.get("id")
        if not cid or not isinstance(cid, str):
            raise InvestigationError("AnalyticalConfig requires a string 'id'.")
        kind = data.get("kind", "cross_section")
        if not isinstance(kind, str) or kind not in _VALID_KINDS:
            raise InvestigationError(
                f"AnalyticalConfig {cid!r} has invalid kind {kind!r}."
            )
        observation = data.get("observation", "latest")
        if not isinstance(observation, str) or observation not in _VALID_POLICIES:
            raise InvestigationError(
                f"AnalyticalConfig {cid!r} has invalid observation " f"{observation!r}."
            )
        query_id = data.get("query_id")
        if query_id is None:
            raise InvestigationError(
                f"AnalyticalConfig {cid!r} requires query_id "
                "(named query is the population source)."
            )
        try:
            query_id = int(query_id)
        except (TypeError, ValueError) as exc:
            raise InvestigationError(
                f"AnalyticalConfig {cid!r} query_id must be an integer."
            ) from exc

        def _str_list(key: str) -> list[str]:
            raw = data.get(key) or []
            if isinstance(raw, str):
                one = _normalize_text(raw)
                return [one] if one else []
            if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
                raise InvestigationError(
                    f"AnalyticalConfig {cid!r} {key} must be a string list."
                )
            return [s for s in (_normalize_text(x) for x in raw) if s]

        history_tail = data.get("history_tail", DEFAULT_HISTORY_TAIL)
        try:
            history_tail = int(history_tail)
        except (TypeError, ValueError) as exc:
            raise InvestigationError(
                f"AnalyticalConfig {cid!r} history_tail must be an integer."
            ) from exc
        if history_tail < 1:
            history_tail = DEFAULT_HISTORY_TAIL

        cfg = cls(
            id=cid,
            kind=kind,  # type: ignore[arg-type]
            query_id=query_id,
            name=(
                _normalize_text(data.get("name"))
                if data.get("name") is not None
                else None
            ),
            metric=_str_list("metric"),
            entity=_str_list("entity"),
            series=_str_list("series"),
            observation=observation,  # type: ignore[arg-type]
            from_=data.get("from") if isinstance(data.get("from"), str) else None,
            to=data.get("to") if isinstance(data.get("to"), str) else None,
            frequency=(
                _normalize_text(data.get("frequency"))
                if data.get("frequency") is not None
                else None
            ),
            sort_by=(
                data.get("sort_by")
                if data.get("sort_by") in (None, "id", "value")
                else None
            ),
            history_tail=history_tail,
            sort_direction=data.get("sort_direction", "desc"),
            value_column=_normalize_text(data.get("value_column")),
            min_value=data.get("min_value"),
            max_value=data.get("max_value"),
            transpose=data.get("transpose") is True,
            chart=data.get("chart") is True,
        )
        if cfg.name is None and data.get("name") is not None:
            if not isinstance(data.get("name"), str):
                raise InvestigationError(
                    f"AnalyticalConfig {cid!r} name must be a string."
                )
        cfg.validate()
        return cfg

    @classmethod
    def from_query(
        cls,
        config_id: str,
        query: Query,
        *,
        kind: AnalyticalKind = "cross_section",
        name: Optional[str] = None,
        sort_by: Optional[str] = "value",
        history_tail: int = DEFAULT_HISTORY_TAIL,
    ) -> AnalyticalConfig:
        metric = list(query.metric)
        entity = list(query.entity)
        if kind == "time_series" and len(metric) > 1:
            metric = metric[:1]
        if kind == "multi_metric" and len(entity) > 1:
            entity = entity[:1]
        return cls(
            id=config_id,
            kind=kind,
            query_id=query.id,
            name=name or query.name or f"Query {query.id}",
            metric=metric,
            entity=entity,
            series=list(query.series),
            observation="latest",
            frequency=query.frequency if query.frequency != "?" else None,
            sort_by=sort_by,
            history_tail=history_tail,
        )

    @classmethod
    def from_workspace(
        cls,
        config_id: str,
        workspace: Workspace,
        *,
        kind: AnalyticalKind = "cross_section",
        name: Optional[str] = None,
        sort_by: Optional[str] = "value",
        query_id: int = 0,
    ) -> AnalyticalConfig:
        """Legacy helper — prefer :meth:`from_query`. Requires ``query_id``."""
        if not query_id:
            raise InvestigationError(
                "AnalyticalConfig.from_workspace requires query_id; "
                "use from_query instead."
            )
        return cls(
            id=config_id,
            kind=kind,
            query_id=query_id,
            name=name or "Table",
            metric=list(workspace.metric),
            entity=list(workspace.entity),
            series=list(workspace.series),
            observation="latest",
            frequency=workspace.frequency,
            sort_by=sort_by,
        )


def _subset(wanted: Sequence[str], available: Sequence[str]) -> list[str]:
    """Keep ``wanted`` order when intersecting ``available``; else all available."""
    if not wanted:
        return list(available)
    avail = set(available)
    filtered = [x for x in wanted if x in avail]
    return filtered if filtered else list(available)


def resolve_population(config: AnalyticalConfig, query: Query) -> Population:
    """Population comes from the named query; config lists are optional subsets."""
    if config.query_id != query.id:
        raise InvestigationError(
            f"AnalyticalConfig {config.id!r} query_id {config.query_id} "
            f"does not match Query {query.id}."
        )
    metric = _subset(config.metric, query.metric)
    entity = _subset(config.entity, query.entity)
    series = _subset(config.series, query.series)

    if config.kind == "time_series":
        if len(metric) > 1:
            metric = metric[:1]
        if not metric and query.metric:
            metric = query.metric[:1]
    elif config.kind == "multi_metric":
        if len(entity) > 1:
            entity = entity[:1]
        if not entity and query.entity:
            entity = query.entity[:1]

    freq = config.frequency
    if not freq and query.frequency and query.frequency != "?":
        freq = query.frequency

    return Population(
        metric=metric,
        entity=entity,
        series=series,
        taxonomy=query.taxonomy,
        frequency=freq,
    )


def _norm_token(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _frequency_token(value: Optional[str]) -> Optional[str]:
    token = _norm_token(value)
    if token and token.lower() not in {"?", "unknown"}:
        return token
    return None


def check_series_compatibility(
    series_rows: Sequence[Any],
    *,
    config: Optional[AnalyticalConfig] = None,
) -> CompatibilityReport:
    """Hard-block mixed frequencies; mixed units within the same metric.

    ``series_rows`` are API ``TimeSeries`` (or duck-typed) with ``.series``
    exposing ``frequency``, ``units``, ``metric_id``.
    """
    issues: list[CompatibilityIssue] = []
    if not series_rows:
        return CompatibilityReport(ok=True, issues=[])

    freqs: set[str] = set()
    unknown_frequency = False
    units_by_metric: dict[str, set[str]] = {}
    unknown_units: set[str] = set()
    for row in series_rows:
        series = getattr(row, "series", row)
        freq = _frequency_token(getattr(series, "frequency", None))
        units = _norm_token(getattr(series, "units", None))
        metric_id = _norm_token(getattr(series, "metric_id", None)) or "_unknown"
        if freq:
            freqs.add(freq.lower())
        else:
            unknown_frequency = True
        if units:
            units_by_metric.setdefault(metric_id, set()).add(units)
        else:
            unknown_units.add(metric_id)

    required = _frequency_token(config.frequency) if config else None
    if required:
        if unknown_frequency or freqs - {required.lower()}:
            found = sorted(freqs | ({"unknown"} if unknown_frequency else set()))
            issues.append(
                CompatibilityIssue(
                    code="frequency_mismatch",
                    message=(
                        f"Configuration requires frequency {required!r}; "
                        f"found {found}."
                    ),
                )
            )
    elif len(freqs) > 1 or (freqs and unknown_frequency):
        found = sorted(freqs | ({"unknown"} if unknown_frequency else set()))
        issues.append(
            CompatibilityIssue(
                code="mixed_frequency",
                message=(
                    "Mixed frequencies are not comparable in one analytical "
                    f"table: {found}. Resolve frequency first."
                ),
            )
        )

    for metric_id, units in sorted(units_by_metric.items()):
        if len(units) > 1 or metric_id in unknown_units:
            label = metric_id if metric_id != "_unknown" else "series"
            found = sorted(
                units | ({"unknown"} if metric_id in unknown_units else set())
            )
            issues.append(
                CompatibilityIssue(
                    code="mixed_units",
                    message=(
                        f"Mixed units for {label}: {found}. "
                        "Resolve units before comparing."
                    ),
                )
            )

    return CompatibilityReport(ok=not issues, issues=issues)


def explain_block(report: CompatibilityReport) -> str:
    if report.ok:
        return ""
    lines = ["Analytical table blocked:"]
    for issue in report.issues:
        lines.append(f"• {issue.message}")
    return "\n".join(lines)


def build_period_matrix(
    series_list: Sequence[Any],
    *,
    column_ids: Sequence[str],
    column_mode: Literal["entity", "metric"],
    max_periods: int = DEFAULT_HISTORY_TAIL,
) -> tuple[list[str], dict[str, dict[str, Optional[float]]]]:
    """Build period → column → value from TimeSeries observations.

    Returns ``(period_labels oldest→newest within window, values[period][col])``.
    """
    values: dict[str, dict[str, Optional[float]]] = {}
    all_periods: set[str] = set()

    for ts in series_list:
        series = getattr(ts, "series", ts)
        mid = _norm_token(getattr(series, "metric_id", None)) or ""
        entities = getattr(series, "entities", None) or []
        entity_ids = []
        for ent in entities:
            eid = getattr(ent, "id", None) or (ent if isinstance(ent, str) else None)
            if eid:
                entity_ids.append(str(eid))

        if column_mode == "metric":
            cols = [mid] if mid in column_ids else []
        else:
            cols = [e for e in entity_ids if e in column_ids]
            if not cols and len(column_ids) == 1 and not entity_ids:
                cols = list(column_ids)

        obs_list = list(getattr(ts, "observations", None) or [])
        for obs in obs_list:
            ts_val = getattr(obs, "observation_timestamp", None)
            if ts_val is None:
                continue
            if hasattr(ts_val, "date"):
                period = ts_val.date().isoformat()
            else:
                period = str(ts_val)[:10]
            if not cols:
                continue
            all_periods.add(period)
            bucket = values.setdefault(period, {})
            for col in cols:
                # Prefer later release when duplicate periods collide.
                bucket[col] = getattr(obs, "value", None)

    ordered = sorted(all_periods, reverse=True)[: max(1, max_periods)]
    # Present chronological top-to-bottom (oldest of window first) for reading.
    ordered = list(reversed(ordered))
    return ordered, values


def _finite_value(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if isfinite(value) else None


def _observation_time(value: Any) -> Optional[datetime]:
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, datetime.min.time())
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def evaluate_table(
    client: Any,
    query: Query,
    config: AnalyticalConfig,
    *,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Evaluate the same finite, query-bound matrix for the TUI and read ops.

    The display uses the latest observation per series, latest common date
    within the configured lookback, or a chronological history of up to
    ``history_tail`` periods. The analytical window replaces ``Query.head`` /
    ``Query.tail``; ``Query.as_of`` still applies to release vintages.
    """
    result: dict[str, Any] = {
        "kind": config.kind,
        "row_axis": "entity" if config.kind == "cross_section" else "period",
        "column_axis": "entity" if config.kind == "time_series" else "metric",
        "columns": [],
        "rows": [],
        "issues": [],
        "blocked": False,
        "provenance": {
            "query_id": query.id,
            "observation": config.observation,
            "cells": {},
            "series_ids": [],
        },
    }
    provenance = result["provenance"]

    def check_cancelled() -> None:
        if should_cancel is not None and should_cancel():
            raise CancelledError()

    def issue(code: str, message: str, *, blocked: bool = True) -> None:
        result["issues"].append(
            {
                "code": code,
                "message": message,
                "severity": "error" if blocked else "warning",
            }
        )
        result["blocked"] |= blocked

    try:
        config.validate()
        if query.id != config.query_id:
            raise InvestigationError("The view belongs to a different named query.")
        start = date.fromisoformat(config.from_) if config.from_ else None
        end = date.fromisoformat(config.to) if config.to else None
        if start and end and start > end:
            raise InvestigationError("Start date must not follow end date.")
    except (InvestigationError, TypeError, ValueError) as exc:
        issue("invalid_config", str(exc))
        return result

    # Do not silently widen an outdated view to every member of its query.
    selectors: dict[str, list[str]] = {}
    for key in ("metric", "entity", "series"):
        wanted = getattr(config, key)
        available = list(dict.fromkeys(getattr(query, key)))
        resolved = list(
            dict.fromkeys(member for member in wanted if member in available)
        )
        if key in ("metric", "entity") and not available and query.series:
            # A series-only query can expose metrics/entities discovered from
            # the selected series; enforcing the series IDs bounds this selector.
            resolved = list(dict.fromkeys(wanted))
        missing = [member for member in wanted if member not in resolved]
        if missing:
            issue(
                "unavailable_members",
                f"Query no longer contains {key}: {', '.join(dict.fromkeys(missing))}.",
                blocked=not resolved,
            )
        selectors[key] = resolved if wanted else available
    if result["blocked"]:
        return result
    if not (any(selectors.values()) or query.taxonomy):
        issue(
            "empty_query",
            "Add metrics, entities, or series to the named query.",
            blocked=False,
        )
        return result
    focal = {"time_series": "metric", "multi_metric": "entity"}.get(config.kind)
    if focal and len(selectors[focal]) > 1:
        issue("ambiguous_population", f"Choose one {focal} for this layout.")
        return result
    if focal and not selectors[focal] and not selectors["series"]:
        issue("missing_population", f"Choose one {focal} for this layout.")
        return result

    numeric_view = config.min_value is not None or config.max_value is not None
    if numeric_view and (config.kind != "cross_section" or config.transpose):
        issue(
            "unsupported_filter", "Min and max require an untransposed cross-section."
        )
        return result
    as_of = _observation_time(query.as_of)
    if query.as_of and as_of is None:
        issue("invalid_as_of", "The named query must use an ISO date/time for as_of.")
        return result
    frequency = _frequency_token(config.frequency) or _frequency_token(query.frequency)
    dated = bool(start or end)
    tail = (
        1
        if dated or (config.kind == "cross_section" and config.observation == "latest")
        else config.history_tail
    )
    kwargs: dict[str, Any] = {key: items for key, items in selectors.items() if items}
    for key, value in (
        ("frequency", frequency),
        ("taxonomy", query.taxonomy),
        ("as_of", query.as_of),
    ):
        if value:
            kwargs[key] = value
    provenance["population"] = kwargs.copy()
    provenance["window"] = {
        "from": config.from_,
        "to": config.to,
        "query_tail": tail,
        "period_limit": config.history_tail,
    }

    # Page by stable series id, then rank/display after the whole bounded
    # population is available. A partial page must never look like a full rank.
    matches: list[Any] = []
    while True:
        check_cancelled()
        limit = min(MAX_QUERY_SERIES_LIMIT, MAX_TABLE_SERIES + 1 - len(matches))
        batch = client.query(
            **kwargs, tail=tail, sort_by="id", limit=limit, offset=len(matches)
        )
        matches.extend(batch)
        if len(matches) > MAX_TABLE_SERIES:
            issue(
                "series_limit",
                f"More than {MAX_TABLE_SERIES} series match; narrow the query.",
            )
            return result
        if len(batch) < limit:
            break

    entity_labels: dict[str, str] = {}
    pair_series: dict[tuple[str, str], str] = {}
    matched_series: dict[str, Any] = {}
    raw_observations: dict[str, list[Any]] = {}
    pair_by_series: dict[str, tuple[str, str]] = {}
    for ts in matches:
        series = ts.series
        sid = series.id
        mid = series.metric_id
        if selectors["series"] and sid not in selectors["series"]:
            continue
        if selectors["metric"] and mid not in selectors["metric"]:
            continue
        entities = {
            eid: getattr(entity, "label", None) or eid
            for entity in getattr(series, "entities", []) or []
            if (
                eid := (
                    entity if isinstance(entity, str) else getattr(entity, "id", None)
                )
            )
        }
        selected = [
            eid
            for eid in entities
            if not selectors["entity"] or eid in selectors["entity"]
        ]
        if not sid or not mid or not entities:
            issue(
                "unmapped_series",
                f"Skipped series {sid or '(missing id)'}: missing metric or entity metadata.",
                blocked=False,
            )
            continue
        if not selected:
            continue
        if len(selected) != 1:
            issue(
                "ambiguous_entity",
                f"Series {sid} matches multiple entities ({', '.join(sorted(selected))}); narrow the selection.",
            )
            continue
        eid = selected[0]
        pair = eid, mid
        if sid in pair_by_series and pair_by_series[sid] != pair:
            issue(
                "conflicting_series",
                f"Series {sid} was returned with conflicting entity or metric metadata.",
            )
            continue
        if pair in pair_series and pair_series[pair] != sid:
            previous = pair_series[pair]
            issue(
                "duplicate_series",
                f"{eid} / {mid} has multiple series ({', '.join(sorted((previous, sid)))}); select one series for this pair.",
            )
            continue
        pair_series[pair] = sid
        pair_by_series[sid] = pair
        matched_series[sid] = series
        entity_labels[eid] = entities[eid]
        if not dated:
            raw_observations.setdefault(sid, []).extend(ts.observations)

    if result["blocked"]:
        return result
    report = check_series_compatibility(
        list(matched_series.values()),
        config=AnalyticalConfig(config.id, config.kind, query.id, frequency=frequency),
    )
    for problem in report.issues:
        issue(problem.code, problem.message)
    if result["blocked"]:
        return result

    entity_ids = selectors["entity"] or sorted({eid for eid, _ in pair_series})
    metric_ids = selectors["metric"] or sorted({mid for _, mid in pair_series})
    if focal and len(metric_ids if focal == "metric" else entity_ids) > 1:
        issue("ambiguous_population", f"Choose one {focal} for this layout.")
        return result
    # Resolve each vintage by release timestamp, not API order. Exact repeats
    # are harmless. Conflicting values at the same newest release are not.
    observations: dict[str, dict[str, dict[str, Any]]] = {}
    units_by_metric: dict[str, str] = {}
    for sid, series in matched_series.items():
        check_cancelled()
        eid, mid = pair_by_series[sid]
        units = _norm_token(getattr(series, "units", None))
        if units:
            units_by_metric[mid] = units
        if dated:
            history: list[Any] = []
            while True:
                check_cancelled()
                limit = min(_HISTORY_PAGE, _MAX_DATED_OBSERVATIONS + 1 - len(history))
                page = client.get_series_observations(
                    sid,
                    start_date=config.from_,
                    end_date=config.to,
                    limit=limit,
                    offset=len(history),
                )
                history.extend(page)
                if len(history) > _MAX_DATED_OBSERVATIONS:
                    issue(
                        "history_limit",
                        f"Series {sid} has more than {_MAX_DATED_OBSERVATIONS} observations in the date range; narrow the dates.",
                    )
                    return result
                if len(page) < limit:
                    break
        else:
            history = raw_observations[sid]
        candidates: dict[str, list[tuple[Optional[datetime], dict[str, Any]]]] = {}
        for obs in history:
            when = _observation_time(obs.observation_timestamp)
            released = _observation_time(getattr(obs, "release_timestamp", None))
            if when is None or (as_of and (released is None or released > as_of)):
                continue
            period = when.date()
            if (start and period < start) or (end and period > end):
                continue
            raw = _finite_value(obs.value)
            candidates.setdefault(period.isoformat(), []).append(
                (
                    released,
                    {
                        "series_id": sid,
                        "entity_id": eid,
                        "metric_id": mid,
                        "observation_timestamp": when.isoformat(),
                        "release_timestamp": released.isoformat() if released else None,
                        "release_id": getattr(obs, "release_id", None) or None,
                        "source": _norm_token(getattr(series, "source", None)),
                        "frequency": _frequency_token(
                            getattr(series, "frequency", None)
                        ),
                        "units": units,
                        "value": raw,
                    },
                )
            )
        current: dict[str, dict[str, Any]] = {}
        for period, options in candidates.items():
            vintage = max(
                (release for release, _ in options if release is not None), default=None
            )
            latest = [cell for release, cell in options if release == vintage]
            if len({cell["value"] for cell in latest}) > 1:
                issue(
                    "conflicting_observations",
                    f"Series {sid} has conflicting values for {period} at the newest release.",
                )
                continue
            current[period] = min(
                latest,
                key=lambda cell: (
                    cell["release_id"] or "",
                    cell["observation_timestamp"],
                ),
            )
        observations[sid] = current
    if result["blocked"]:
        return result

    if config.kind == "cross_section":
        rows, columns = entity_ids, metric_ids
        common_period = None
        if config.observation == "latest_common" and observations:
            shared = set.intersection(
                *(
                    {
                        period
                        for period, cell in periods.items()
                        if cell["value"] is not None
                    }
                    for periods in observations.values()
                )
            )
            if not shared:
                issue(
                    "no_common_period",
                    "No date is shared by all matched series within this window.",
                    blocked=False,
                )
            common_period = max(shared, default=None)
        provenance["common_period"] = common_period
        cells: dict[str, dict[str, dict[str, Any]]] = {}
        for (eid, mid), sid in pair_series.items():
            periods = observations[sid]
            period = (
                common_period
                if config.observation == "latest_common"
                else max(periods, default=None)
            )
            if (
                period is not None
                and period in periods
                and periods[period]["value"] is not None
            ):
                cells.setdefault(eid, {})[mid] = periods[period]
        selected_column = config.value_column or (columns[0] if columns else None)
        provenance["value_column"] = selected_column
        if config.value_column is not None and config.value_column not in columns:
            issue(
                "unavailable_column",
                f"Column {config.value_column} is not in this view.",
            )
            return result
        if numeric_view:
            rows = [
                row
                for row in rows
                if (cell := cells.get(row, {}).get(selected_column)) is not None
                and (config.min_value is None or cell["value"] >= config.min_value)
                and (config.max_value is None or cell["value"] <= config.max_value)
            ]
        if config.sort_by == "value" and not config.transpose:
            measured = [row for row in rows if selected_column in cells.get(row, {})]
            measured.sort(
                key=lambda row: cells[row][selected_column]["value"],
                reverse=config.sort_direction == "desc",
            )
            rows = measured + [
                row for row in rows if selected_column not in cells.get(row, {})
            ]
        elif config.sort_by == "id":
            rows = sorted(rows)
    else:
        columns = entity_ids if config.kind == "time_series" else metric_ids
        periods = {period for current in observations.values() for period in current}
        rows = sorted(periods)[-config.history_tail :]
        cells = {}
        for (eid, mid), sid in pair_series.items():
            column = eid if config.kind == "time_series" else mid
            for period in rows:
                if (
                    period in observations[sid]
                    and observations[sid][period]["value"] is not None
                ):
                    cells.setdefault(period, {})[column] = observations[sid][period]

    if config.transpose:
        rows, columns = columns, rows
        cells = {
            column: {
                row: cell
                for row, bucket in cells.items()
                if (cell := bucket.get(column))
            }
            for column in rows
        }
        result["row_axis"], result["column_axis"] = (
            result["column_axis"],
            result["row_axis"],
        )
    result["columns"] = [
        {
            "id": column,
            "label": (
                entity_labels.get(column, column)
                if result["column_axis"] == "entity"
                else column
            ),
            "units": (
                units_by_metric.get(column)
                if result["column_axis"] == "metric"
                else None
            ),
        }
        for column in columns
    ]
    result["rows"] = [
        {
            "id": row,
            "label": (
                entity_labels.get(row, row) if result["row_axis"] == "entity" else row
            ),
            "values": {
                column: (
                    cells[row][column]["value"]
                    if column in cells.get(row, {})
                    else None
                )
                for column in columns
            },
        }
        for row in rows
    ]
    visible = {
        row: {column: cell for column, cell in cells[row].items() if column in columns}
        for row in rows
        if cells.get(row)
    }
    provenance["cells"] = visible
    provenance["series_ids"] = sorted(
        {cell["series_id"] for row in visible.values() for cell in row.values()}
    )
    if not visible and not result["issues"]:
        issue("no_observations", "No observations match this view.", blocked=False)
    return result
