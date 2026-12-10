"""Analytical configurations and compatibility checks for Research tables."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping, Optional, Sequence

from .model import InvestigationError, ResearchContext, Workspace, _normalize_text

AnalyticalKind = Literal["time_series", "cross_section", "multi_metric"]
ObservationPolicy = Literal["latest", "latest_common"]

_VALID_KINDS: frozenset[str] = frozenset(
    {"time_series", "cross_section", "multi_metric"}
)
_VALID_POLICIES: frozenset[str] = frozenset({"latest", "latest_common"})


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
class AnalyticalConfig:
    """How query evidence becomes a coherent analytical table."""

    id: str
    kind: AnalyticalKind
    name: Optional[str] = None
    query_id: Optional[int] = None
    metric: list[str] = field(default_factory=list)
    entity: list[str] = field(default_factory=list)
    series: list[str] = field(default_factory=list)
    # cross_section observation selection
    observation: ObservationPolicy = "latest"
    # optional explicit period window (time_series / multi_metric)
    from_: Optional[str] = None
    to: Optional[str] = None
    frequency: Optional[str] = None  # required frequency when set
    sort_by: Optional[str] = None

    def validate(self) -> None:
        if not self.id or not isinstance(self.id, str):
            raise InvestigationError("AnalyticalConfig requires a string id.")
        if self.kind not in _VALID_KINDS:
            raise InvestigationError(
                f"AnalyticalConfig {self.id!r} kind must be one of "
                f"{sorted(_VALID_KINDS)}."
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

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "observation": self.observation,
        }
        if self.name:
            data["name"] = self.name
        if self.query_id is not None:
            data["query_id"] = self.query_id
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
        if query_id is not None:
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

        cfg = cls(
            id=cid,
            kind=kind,  # type: ignore[arg-type]
            name=_normalize_text(data.get("name"))
            if data.get("name") is not None
            else None,
            query_id=query_id,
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
        )
        if cfg.name is None and data.get("name") is not None:
            if not isinstance(data.get("name"), str):
                raise InvestigationError(
                    f"AnalyticalConfig {cid!r} name must be a string."
                )
        cfg.validate()
        return cfg

    @classmethod
    def from_workspace(
        cls,
        config_id: str,
        workspace: Workspace,
        *,
        kind: AnalyticalKind = "cross_section",
        name: Optional[str] = None,
        sort_by: Optional[str] = "value",
    ) -> AnalyticalConfig:
        return cls(
            id=config_id,
            kind=kind,
            name=name or "Table",
            metric=list(workspace.metric),
            entity=list(workspace.entity),
            series=list(workspace.series),
            observation="latest",
            frequency=workspace.frequency,
            sort_by=sort_by,
        )

    @classmethod
    def from_context(
        cls,
        config_id: str,
        ctx: ResearchContext,
        *,
        kind: AnalyticalKind = "cross_section",
        name: Optional[str] = None,
        sort_by: Optional[str] = "value",
    ) -> AnalyticalConfig:
        return cls(
            id=config_id,
            kind=kind,
            name=name or "Table",
            metric=list(ctx.metric),
            entity=list(ctx.entity),
            series=list(ctx.series),
            observation="latest",
            sort_by=sort_by,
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
