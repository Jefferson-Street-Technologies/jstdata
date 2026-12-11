"""Analytical configurations and compatibility checks for Research tables."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Optional, Sequence

from .model import InvestigationError, Query, ResearchContext, Workspace, _normalize_text

AnalyticalKind = Literal["time_series", "cross_section", "multi_metric"]
ObservationPolicy = Literal["latest", "latest_common"]

_VALID_KINDS: frozenset[str] = frozenset(
    {"time_series", "cross_section", "multi_metric"}
)
_VALID_POLICIES: frozenset[str] = frozenset({"latest", "latest_common"})

DEFAULT_HISTORY_TAIL = 24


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
        return not (
            self.series or self.metric or self.entity or self.from_ or self.to
        )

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
                f"AnalyticalConfig {cid!r} has invalid observation "
                f"{observation!r}."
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
            name=_normalize_text(data.get("name"))
            if data.get("name") is not None
            else None,
            metric=_str_list("metric"),
            entity=_str_list("entity"),
            series=_str_list("series"),
            observation=observation,  # type: ignore[arg-type]
            from_=data.get("from") if isinstance(data.get("from"), str) else None,
            to=data.get("to") if isinstance(data.get("to"), str) else None,
            frequency=_normalize_text(data.get("frequency"))
            if data.get("frequency") is not None
            else None,
            sort_by=data.get("sort_by")
            if data.get("sort_by") in (None, "id", "value")
            else None,
            history_tail=history_tail,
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
    units_by_metric: dict[str, set[str]] = {}
    for row in series_rows:
        series = getattr(row, "series", row)
        freq = _norm_token(getattr(series, "frequency", None))
        units = _norm_token(getattr(series, "units", None))
        metric_id = _norm_token(getattr(series, "metric_id", None)) or "_unknown"
        if freq:
            freqs.add(freq)
        if units:
            units_by_metric.setdefault(metric_id, set()).add(units)

    if config and config.frequency:
        required = _norm_token(config.frequency)
        if required and freqs and (freqs - {required}):
            issues.append(
                CompatibilityIssue(
                    code="frequency_mismatch",
                    message=(
                        f"Configuration requires frequency {required!r}; "
                        f"found {sorted(freqs)}"
                    ),
                )
            )
    elif len(freqs) > 1:
        issues.append(
            CompatibilityIssue(
                code="mixed_frequency",
                message=(
                    "Mixed frequencies are not comparable in one analytical "
                    f"table: {sorted(freqs)}. Resolve frequency first."
                ),
            )
        )

    for metric_id, units in sorted(units_by_metric.items()):
        if len(units) > 1:
            label = metric_id if metric_id != "_unknown" else "series"
            issues.append(
                CompatibilityIssue(
                    code="mixed_units",
                    message=(
                        f"Mixed units for {label}: {sorted(units)}. "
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
            all_periods.add(period)
            bucket = values.setdefault(period, {})
            for col in cols:
                # Prefer later release when duplicate periods collide.
                bucket[col] = getattr(obs, "value", None)

    ordered = sorted(all_periods, reverse=True)[: max(1, max_periods)]
    # Present chronological top-to-bottom (oldest of window first) for reading.
    ordered = list(reversed(ordered))
    return ordered, values
