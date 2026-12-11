"""AnalyticalConfig schema, query-bound population, hard-block, matrix shapes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from jstdata.investigation import (
    AnalyticalConfig,
    ObservationCite,
    build_period_matrix,
    check_series_compatibility,
    create_investigation,
    explain_block,
    load_session,
    resolve_population,
    save_session,
)
from jstdata.investigation.model import InvestigationError, Query
from jstdata.investigation.session import Note


@dataclass
class _SeriesMeta:
    id: str
    frequency: str | None = None
    units: str | None = None
    metric_id: str | None = None
    entities: list | None = None


def _ts(
    *,
    series_id: str,
    frequency: str | None,
    units: str | None,
    metric_id: str | None,
    entity_ids: list[str] | None = None,
    observations: list | None = None,
):
    entities = [
        SimpleNamespace(id=eid, label=eid) for eid in (entity_ids or [])
    ]
    return SimpleNamespace(
        series=_SeriesMeta(
            id=series_id,
            frequency=frequency,
            units=units,
            metric_id=metric_id,
            entities=entities,
        ),
        observations=observations or [],
    )


def _obs(day: str, value: float):
    ts = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    return SimpleNamespace(
        observation_timestamp=ts,
        release_timestamp=ts,
        value=value,
    )


def test_analytical_config_requires_query_id(tmp_path: Path):
    create_investigation(
        "ac-demo",
        title="AC demo",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    session = load_session("ac-demo", app_dir=tmp_path)
    with pytest.raises(InvestigationError, match="named query"):
        session.ensure_cross_section_table(config_id="research-table")

    session.queries[1] = Query(
        id=1,
        name="GDP",
        metric=["gdp"],
        entity=["united-states", "china"],
        frequency="quarterly",
    )
    cfg = session.ensure_analytical_config(
        kind="cross_section", query_id=1, config_id="ac-1"
    )
    assert cfg.query_id == 1
    assert cfg.kind == "cross_section"
    assert cfg.metric == ["gdp"]
    save_session(session, app_dir=tmp_path)

    again = load_session("ac-demo", app_dir=tmp_path)
    loaded = again.analytical_configs["ac-1"]
    assert loaded.query_id == 1
    assert loaded.entity == ["united-states", "china"]
    assert loaded.frequency == "quarterly"


def test_from_dict_requires_query_id():
    with pytest.raises(InvestigationError, match="query_id"):
        AnalyticalConfig.from_dict(
            {"id": "x", "kind": "cross_section", "metric": ["gdp"]}
        )


def test_resolve_population_from_query():
    query = Query(
        id=3,
        name="Macro",
        metric=["gdp", "cpi"],
        entity=["united-states", "china", "japan"],
    )
    cfg = AnalyticalConfig.from_query(
        "ac-ts",
        query,
        kind="time_series",
    )
    pop = resolve_population(cfg, query)
    assert pop.metric == ["gdp"]  # time_series clamps to one
    assert pop.entity == ["united-states", "china", "japan"]

    cfg_mm = AnalyticalConfig.from_query("ac-mm", query, kind="multi_metric")
    pop_mm = resolve_population(cfg_mm, query)
    assert pop_mm.entity == ["united-states"]
    assert pop_mm.metric == ["gdp", "cpi"]

    # Subset on config keeps only members present on the query.
    cfg.metric = ["cpi"]
    cfg.entity = ["japan", "missing"]
    pop2 = resolve_population(cfg, query)
    assert pop2.metric == ["cpi"]
    assert pop2.entity == ["japan"]

    # frequency lives on Population, not ResearchContext — conversion must not
    # pass it through (regression: TableScreen mount TypeError on accept).
    pop_mm.frequency = "Quarterly"
    ctx = pop_mm.to_research_context()
    assert ctx.metric == ["gdp", "cpi"]
    assert ctx.entity == ["united-states"]
    assert not hasattr(ctx, "frequency") or "frequency" not in ctx.__dataclass_fields__


def test_analytical_config_kind_constraints():
    with pytest.raises(InvestigationError, match="time_series"):
        AnalyticalConfig(
            id="bad-ts",
            kind="time_series",
            query_id=1,
            metric=["a", "b"],
        ).validate()
    with pytest.raises(InvestigationError, match="multi_metric"):
        AnalyticalConfig(
            id="bad-mm",
            kind="multi_metric",
            query_id=1,
            entity=["us", "cn"],
        ).validate()


def test_hard_block_mixed_frequency():
    rows = [
        _ts(
            series_id="s1",
            frequency="quarterly",
            units="USD",
            metric_id="gdp",
        ),
        _ts(
            series_id="s2",
            frequency="monthly",
            units="USD",
            metric_id="gdp",
        ),
    ]
    report = check_series_compatibility(rows)
    assert report.blocked
    assert any(i.code == "mixed_frequency" for i in report.issues)
    assert "Mixed frequencies" in explain_block(report)


def test_hard_block_mixed_units_same_metric():
    rows = [
        _ts(
            series_id="s1",
            frequency="quarterly",
            units="USD",
            metric_id="revenue",
        ),
        _ts(
            series_id="s2",
            frequency="quarterly",
            units="EUR",
            metric_id="revenue",
        ),
    ]
    report = check_series_compatibility(rows)
    assert report.blocked
    assert any(i.code == "mixed_units" for i in report.issues)


def test_units_may_differ_across_metrics():
    rows = [
        _ts(
            series_id="s1",
            frequency="quarterly",
            units="USD",
            metric_id="revenue",
        ),
        _ts(
            series_id="s2",
            frequency="quarterly",
            units="percent",
            metric_id="margin",
        ),
    ]
    report = check_series_compatibility(rows)
    assert report.ok


def test_build_period_matrix_time_series_shape():
    rows = [
        _ts(
            series_id="s-us",
            frequency="quarterly",
            units="USD",
            metric_id="gdp",
            entity_ids=["united-states"],
            observations=[
                _obs("2024-01-01", 1.0),
                _obs("2024-04-01", 1.1),
                _obs("2024-07-01", 1.2),
            ],
        ),
        _ts(
            series_id="s-cn",
            frequency="quarterly",
            units="USD",
            metric_id="gdp",
            entity_ids=["china"],
            observations=[
                _obs("2024-01-01", 2.0),
                _obs("2024-04-01", 2.1),
            ],
        ),
    ]
    periods, values = build_period_matrix(
        rows,
        column_ids=["united-states", "china"],
        column_mode="entity",
        max_periods=24,
    )
    assert "2024-01-01" in periods
    assert "2024-07-01" in periods
    assert values["2024-01-01"]["united-states"] == 1.0
    assert values["2024-04-01"]["china"] == 2.1
    assert values["2024-07-01"].get("china") is None


def test_build_period_matrix_multi_metric_shape():
    rows = [
        _ts(
            series_id="s-gdp",
            frequency="quarterly",
            units="USD",
            metric_id="gdp",
            entity_ids=["united-states"],
            observations=[_obs("2024-01-01", 10.0)],
        ),
        _ts(
            series_id="s-cpi",
            frequency="quarterly",
            units="index",
            metric_id="cpi",
            entity_ids=["united-states"],
            observations=[_obs("2024-01-01", 100.0)],
        ),
    ]
    periods, values = build_period_matrix(
        rows,
        column_ids=["gdp", "cpi"],
        column_mode="metric",
        max_periods=8,
    )
    assert periods == ["2024-01-01"]
    assert values["2024-01-01"]["gdp"] == 10.0
    assert values["2024-01-01"]["cpi"] == 100.0


def test_note_observation_cites_round_trip(tmp_path: Path):
    create_investigation(
        "cite-demo",
        title="Cite demo",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    session = load_session("cite-demo", app_dir=tmp_path)
    nid = session.next_note_id()
    session.notes[nid] = Note(
        id=nid,
        title="FX window",
        text="Devaluation episode.",
        series=["fred:dexegus"],
        from_="2016-01-01",
        to="2017-01-01",
        citations=[
            ObservationCite(
                metric="gdp",
                entity="egypt",
                from_="2015-01-01",
            )
        ],
    )
    save_session(session, app_dir=tmp_path)
    again = load_session("cite-demo", app_dir=tmp_path)
    note = again.notes[nid]
    asserts = note.observation_cites()
    assert len(asserts) == 2
    assert asserts[0].series == ["fred:dexegus"]
    assert asserts[0].from_ == "2016-01-01"
    assert asserts[1].metric == "gdp"
    assert asserts[1].entity == "egypt"


def test_ensure_analytical_config_reuses_query_kind(tmp_path: Path):
    create_investigation(
        "ac-reuse",
        title="Reuse",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    session = load_session("ac-reuse", app_dir=tmp_path)
    session.queries[1] = Query(
        id=1,
        name="GDP",
        metric=["gdp"],
        entity=["united-states"],
    )
    first = session.ensure_analytical_config(
        kind="time_series", query_id=1
    )
    second = session.ensure_analytical_config(
        kind="time_series", query_id=1
    )
    assert first.id == second.id
    other = session.ensure_analytical_config(
        kind="cross_section", query_id=1
    )
    assert other.id != first.id
    assert other.kind == "cross_section"


def test_default_analytical_kind_for_query():
    from jstdata.investigation.host import InvestigationHost

    ts = Query(id=1, metric=["gdp"], entity=["usa"])
    assert InvestigationHost.default_analytical_kind_for_query(ts) == "time_series"
    mm = Query(id=2, metric=["gdp", "cpi"], entity=["usa"])
    assert InvestigationHost.default_analytical_kind_for_query(mm) == "multi_metric"
    cs = Query(id=3, metric=["gdp", "cpi"], entity=["usa", "china"])
    # Many metrics still prefer multi_metric over CS.
    assert InvestigationHost.default_analytical_kind_for_query(cs) == "multi_metric"
    empty = Query(id=4)
    assert InvestigationHost.default_analytical_kind_for_query(empty) == "cross_section"
