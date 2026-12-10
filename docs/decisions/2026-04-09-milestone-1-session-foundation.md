## Decision: Milestone 1 — Session foundation

Milestone: 1
Status: approved (smallest path; remaining details deferred until they block)
Date: 2026-04-09

### Question

Exact Session YAML schema, storage paths, migration from Project/Investigation,
stable ids, SQLite history association, atomic writes, and recovery.

### Existing implementation

- Projects: `~/.jstdata/projects/<id>/project.yaml` + `investigations/*.yaml`
- Legacy flat: `~/.jstdata/investigations/*.yaml` (already migrates into projects)
- Active: `~/.jstdata/.active.yaml` (`project`, `investigation`, `workspace`, `action`)
- Action log: `~/.jstdata/state.sqlite` events keyed by `project_id` + `investigation_id`
- Atomic project writes: lockfile + temp + `os.replace` (`ProjectBatchWriter`)

### Constraints

- One YAML file = one Session (no list of Sessions in a file).
- One Session open per TUI process (shell tabs decision already recorded).
- Preserve queries, remarks→Notes, view actions, workspace, publish lineage where practical.
- Keep `Investigation` class usable via adapter so host/ops keep working during M1.
- Do not break `jst api` / existing retrieval.

### Alternatives

1. Replace project dirs in place with Session YAML (destructive layout change).
2. **Chosen:** New `~/.jstdata/sessions/<id>/session.yaml` tree; migrate copy; leave projects readable; mark migration.
3. Merge multi-investigation projects into one Session (lossy for independent tabs).
4. **Chosen for multi-tab projects:** one Session **per** former investigation tab.

### Recommendation (approved defaults)

| Topic | Choice |
|-------|--------|
| Path | `~/.jstdata/sessions/<session-id>/session.yaml` |
| Schema | `schema_version: 2` |
| Ids | Slug session ids (same rules as project ids). Query ids remain int. Note ids are stable slugs (`n-<n>` or remark-derived). |
| Multi-tab project | One Session per investigation. Prefer investigation id; on collision use `<project>-<investigation>`. Record `migrated_from`. |
| 1:1 project | Session id = project/investigation id when identical. |
| Notes | Top-level `notes: []`. Remarks copied into Notes on migrate; query `remarks` retained for host compat until M4. |
| Investigation document | `investigation: { title, blocks }` — empty blocks on migrate; title may mirror session title. |
| Actions / workspace / queries | Persisted on the Session (adapter ↔ `Investigation`). |
| SQLite | No column rename in M1. New session-backed events set `project_id` and `investigation_id` to the **session id**. Old events remain findable via `migrated_from`. |
| Active pointer | Add `session`. Compat: also set `project`/`investigation` to session id when operating in session mode. |
| Atomic write | Per-session lockfile + temp + `os.replace`; keep `session.yaml.bak` previous version. |
| Recovery | Restore from `.bak` if primary missing/corrupt (helper + tests). |
| Bootstrap | After legacy→projects, run projects→sessions (idempotent). |

### Consequences

- Project multi-tab UX is obsolete for new work; Sessions are the SoT after migration.
- Host still consumes `Investigation` via `Session.to_investigation()` until M2 shell.
- Agent guide / `--project` / `--investigation` keep working by treating session id as both until CLI gains `--session` (optional alias in M1).

### Migration and compatibility

- Idempotent migrator; projects left on disk with marker `.migrated-to-sessions`.
- Unmigrated app dirs still load via project path until bootstrap runs.
- Bundled `tutorial` / `plain-bagel` install as Sessions (and still as projects if needed for older tests — prefer Session install in bootstrap).

### Acceptance criteria

Match Milestone 1 acceptance in the product spec (separate YAML files, notes + investigation document, reopen restores state, create doesn't discard, interrupted writes recoverable, retrieval still works).

### Approval

Founder: proceed with Milestone 1; remaining uncertainties deferred until they arise. Shell tab model already approved separately.
