## Decision: Thin Milestone 4 — table-first Research + remark-like Notes

Milestone: 4 (thin cut)
Status: approved defaults (founder: proceed; remaining uncertainties deferred)
Date: 2026-04-09

### Defaults

1. **First analytical surface** = existing `table` action (latest-value matrix over Input Context / workspace). No new analytical-config schema in this cut.
2. **Notes** = remark-like Session objects (`title`, `text`, optional `query_id` / series / date). They do **not** own analytical configurations yet.
3. **Chart workbench** remains available as Research minor tabs (query views).
4. Research **N / +** offers Table · Query · Note.

### Deferred to later M4 / M5

- Configs A/B/C as first-class declarative objects
- Frequency/unit compatibility gates
- Notes owning table/chart specs
- Full Remark → Note UI migration (data already syncs remarks → notes on Session save)
