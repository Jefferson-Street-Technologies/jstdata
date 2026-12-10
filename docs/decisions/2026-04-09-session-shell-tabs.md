## Decision: Session shell — one Session, major/minor tabs

Milestone: 1–2 (Session foundation + Application shell)
Status: approved
Date: 2026-04-09

### Question

How should Sessions relate to today’s multi-tab Projects/Investigations, and how should Data / Research / History be organized in the TUI?

### Existing implementation

- Research lives in **Projects** under `~/.jstdata/projects/<id>/` with ordered **investigation tabs**.
- `InvestigationHost` presents a chart-first shell with `{`/`}` investigation switching, sidebar queries/workspace, and an activity drawer (Shift+L).
- Spec (`Local Chat and Redo of the UI`) introduces Session as the primary local unit and three primary tabs: Data, Research, History.

### Constraints

- Evolutionary release: extend existing persistence/ops; do not require a rewrite.
- One Session open in a given TUI process (no concurrent multi-investigation tabs in that process).
- Multiple Sessions may still exist as separate files; switching Sessions replaces the open environment (other processes may open other Sessions).
- Defer remaining Milestone 1 schema/migration details until they arise.

### Alternatives considered

1. Keep Project + multi-investigation tabs, map each investigation tab to a “Session view”.
2. One Session open; major tabs only (no in-tab minor tabs) — force single search/query surface.
3. **Chosen:** One Session open; major tabs Data / Research / History; minor tabs inside Data and Research only.

### Recommendation (approved)

1. **No multi-tab investigations.** A TUI process has **one Session open at a time**.
2. That Session’s shell has three **major tabs**: **Data**, **Research**, **History**.
3. **Data** has **minor tabs** for concurrent surfaces such as multiple searches or multiple entity/metric inspections.
4. **Research** has **minor tabs** for open Notes or queries (working analytical surfaces).
5. **History** has **no minor tabs** — a single activity/recovery surface.
6. Remaining Session schema, storage-path, migration, and analytical-config uncertainties are resolved at later decision gates as they arise — they do not block recording this shell model.

### Consequences

- Project investigation-tab UX (`{`/`}`, multi-tab publish as “tabs = investigations”) is superseded in the new shell; migration must flatten or map those tabs into Session objects (exact mapping deferred).
- Action trees / deep links become minor-tab content under Data (and possibly Research), not peer investigation tabs.
- Session navigation is process-level (open/switch Session), not in-shell investigation tabs.
- Local browser / multi-process concurrency (spec §6.3 / Milestone 7) remains: one Session per process, many Sessions on disk.

### Migration and compatibility

- Existing multi-investigation projects need a migration story (deferred to Milestone 1 schema gate).
- Until migration lands, current Project/Investigation code remains the live SoT.

### Acceptance criteria

- Documented shell model matches: 1 Session open · 3 major tabs · Data/Research minor tabs · History singular.
- Founder approval recorded (this decision).

### Approval

Founder (conversation 2026-04-09): approved; remaining uncertainties deferred until they arise.
