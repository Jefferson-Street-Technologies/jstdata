## Decision: Analytical configs + Note observation cites

Milestone: 4 (continued)
Status: approved defaults
Date: 2026-04-09
Updated: 2026-04-09 (query-bound population; vestigial workspace)

### Analytical configuration

Persist `analytical_configs` on the Session. Initial kinds:

| Kind | Shape |
|------|--------|
| `time_series` | one metric · many entities · many periods |
| `cross_section` | many entities · one+ metrics · one observation policy (default: latest) |
| `multi_metric` | one entity · many metrics · many periods |

**`query_id` is required.** Interactable metrics/entities must be added to a
named query; the config resolves population from that query (optional subset
lists on the config). The workspace remains in the app but is vestigial —
Research tables do not read or write it.

Existing `table` action renders all three kinds (args: `config_id`, `kind`).

### Compatibility (hard block)

Before rendering an analytical table:

1. **Frequency** — all series in the configuration must share one frequency (empty/unknown ignored only if every series lacks frequency; otherwise mixed → block).
2. **Units** — within each metric, all series must share one units string; different metrics may differ.

Blocked configs show an explanation and do not paint values.

### Notes and observations

A Note **cites** evidence via observation references (series ids + optional from/to dates, optional metric/entity), not a frozen value snapshot. Multiple cites per Note are allowed. Legacy `series` / `from` / `to` on Note remain as a single-cite convenience.
