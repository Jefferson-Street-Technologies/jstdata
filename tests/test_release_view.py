"""Release view: /query release_id rows."""

from __future__ import annotations

from datetime import date, datetime

from jstdata.actions.release_view import release_heading, rows_from_timeseries
from jstdata.models import Entity, Observation, Release, Series, TimeSeries


def _ts(
    *,
    metric_id: str,
    label: str,
    value: float,
    units: str = "USD",
) -> TimeSeries:
    return TimeSeries(
        series=Series(
            id=f"series-{metric_id}",
            label=label,
            frequency="Quarterly",
            source="sec",
            units=units,
            seasonal_adjustment="",
            last_updated=datetime(2024, 1, 1),
            metric_id=metric_id,
            entities=[Entity(id="cik:1", label="Acme")],
        ),
        observations=[
            Observation(
                series_id=f"series-{metric_id}",
                observation_timestamp=datetime(2024, 1, 1),
                release_timestamp=datetime(2024, 2, 1),
                value=value,
                release_id="accn-1",
            )
        ],
    )


def test_rows_from_timeseries_sorted_by_metric_label():
    rows = rows_from_timeseries(
        [
            _ts(metric_id="cash", label="Cash", value=10.0),
            _ts(metric_id="long-term-debt", label="Long-term debt", value=99.5),
        ]
    )
    assert [r.metric_id for r in rows] == ["cash", "long-term-debt"]
    assert rows[0].value == 10.0
    assert rows[0].units == "USD"
    assert rows[1].metric_label == "Long-term debt"


def test_rows_prefer_series_label_over_metric_cache():
    """Shared metric ids must not reuse another entity's cached label."""
    rows = rows_from_timeseries(
        [
            _ts(
                metric_id="accounts-payable-current",
                label="Accounts Payable, Current of Tronox Holdings plc",
                value=437_000_000.0,
            )
        ],
        labels={
            "accounts-payable-current": (
                "Accounts Payable, Current of 10x Genomics, Inc."
            )
        },
    )
    assert rows[0].metric_label == (
        "Accounts Payable, Current of Tronox Holdings plc"
    )


def test_release_heading_uses_label_date_and_source_not_the_id():
    title, meta = release_heading(
        Release(
            id="sec:0000320193:0000320193-26-000012",
            label="Apple Inc. 10-Q (ingested 2026-02-01)",
            release_date=date(2026, 1, 30),
            source="SEC",
        )
    )
    assert title == "Apple Inc. 10-Q"
    assert "sec:0000320193" not in title
    assert "sec:0000320193" not in meta
    assert meta == "2026-01-30 · SEC"


def test_release_heading_is_blank_when_the_payload_is_only_an_id():
    title, meta = release_heading(
        Release(id="yf:2026-12-08", label="yf:2026-12-08", release_date=date(2026, 12, 8), source="")
    )
    assert title == ""
    assert meta == "2026-12-08"


def test_rows_from_timeseries_empty_observations():
    ts = _ts(metric_id="cash", label="Cash", value=1.0)
    empty = TimeSeries(series=ts.series, observations=[])
    rows = rows_from_timeseries([empty])
    assert len(rows) == 1
    assert rows[0].value is None
