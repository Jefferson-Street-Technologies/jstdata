"""AnalyticalConfig schema, hard-block compatibility, Note observation cites."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from jstdata.investigation import (
    AnalyticalConfig,
    ObservationCite,
    check_series_compatibility,
    create_investigation,
    explain_block,
    load_session,
    save_session,
)
from jstdata.investigation.model import InvestigationError, Workspace
from jstdata.investigation.session import Note


@dataclass
class _SeriesMeta:
    id: str
    frequency: str | None = None
    units: str | None = None
    metric_id: str | None = None


def _ts(
    *,
    series_id: str,
    frequency: str | None,
    units: str | None,
    metric_id: str | None,
):
    return SimpleNamespace(
        series=_SeriesMeta(
            id=series_id,
            frequency=frequency,
            units=units,
            metric_id=metric_id,
        )
    )


def test_analytical_config_round_trip(tmp_path: Path):
    create_investigation(
        "ac-demo",
        title="AC demo",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    session = load_session("ac-demo", app_dir=tmp_path)
    session.workspace = Workspace(
        metric=["gdp"],
        entity=["united-states", "china"],
        frequency="quarterly",
    )
    cfg = session.ensure_cross_section_table(config_id="research-table")
    assert cfg.kind == "cross_section"
    assert cfg.metric == ["gdp"]
    save_session(session, app_dir=tmp_path)

    again = load_session("ac-demo", app_dir=tmp_path)
    assert "research-table" in again.analytical_configs
    loaded = again.analytical_configs["research-table"]
    assert loaded.kind == "cross_section"
    assert loaded.entity == ["united-states", "china"]
    assert loaded.frequency == "quarterly"


def test_analytical_config_kind_constraints():
    with pytest.raises(InvestigationError, match="time_series"):
        AnalyticalConfig(
            id="bad-ts",
            kind="time_series",
            metric=["a", "b"],
        ).validate()
    with pytest.raises(InvestigationError, match="multi_metric"):
        AnalyticalConfig(
            id="bad-mm",
            kind="multi_metric",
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


def test_config_required_frequency():
    cfg = AnalyticalConfig(
        id="cs",
        kind="cross_section",
        frequency="quarterly",
    )
    rows = [
        _ts(
            series_id="s1",
            frequency="monthly",
            units="USD",
            metric_id="gdp",
        ),
    ]
    report = check_series_compatibility(rows, config=cfg)
    assert report.blocked
    assert any(i.code == "frequency_mismatch" for i in report.issues)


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
