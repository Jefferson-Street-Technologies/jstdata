## Decision: Thin M5–M7 defaults (batch)

Milestones: 5 / 6 / 7
Status: approved defaults for first cut
Date: 2026-04-09

### M5 — History and reversibility

- **Undo scope (v1):** one-level Session YAML restore via `session.yaml.bak` for
  durable Session mutations (notes, analytical configs, workspace syncs that
  call `save_session`). Not a full op-graph replay.
- **Actor:** keep existing `events.actor` (`tui` / `cli` / `agent` / ambient);
  note mutations log as `note.add` / `note.edit`; undo logs as `session.undo`.
- **History UI:** `u` restores the previous Session YAML when a backup exists;
  conflicts = "only one undo level — redo by undoing again."
- Deferred: grouped transactions, irreversible external-effect policy, retention.

### M6 — Universal native assistant

- **v1:** entry-point stub only (no local model). `:assistant` / `Shift+A`
  opens a panel that accepts text and returns "assistant not connected —
  local inference deferred."
- Core package remains usable without a model.
- Deferred: model selection, structured op catalog execution, evaluation suite.

### M7 — Local browser server

- **v1:** `jst browse [session]` serves the existing preview HTML on localhost
  with mtime polling of `session.yaml` (and investigation YAML) and auto
  re-render. Read-only. One Session at a time (active or explicit id).
- Deferred: multi-session picker UI, SSE push, write-back from browser.
