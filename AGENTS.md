# AGENTS.md — extending jstdata

Run `jst agent guide` for operator instructions or `jst agent install` to
install a pointer in an agent host. This file is for code contributors.

## Session and operations

- **Session** is the durable local research model. It contains independent
  **Queries**, **Notes**, and an ordered **Investigation** document. Queries
  retrieve evidence; saving a query does not include it in the document.
  A reusable view is a Note with an inline analytical spec and no prose.
  Adding prose later edits that same Note.
- **`jstdata/ops/session_commands.py`** defines the shared operation catalog,
  validates input, and dispatches operations for Click, the command palette,
  the assistant, and direct TUI controls. Add or change behavior here before
  wiring any one caller. Machine-readable help: `jst actions execute`.
- **`jstdata/investigation/session_store.py`** owns durable Session YAML.
  Mutate via operations and `edit_session` (lock, read, validate, commit).
  Keep tab selections, navigation, and unsaved controls in memory. An open
  TUI stays pinned to its Session if another process chooses a new default.
  History/artifacts in SQLite are separate from the Session commit.
- **`jstdata/investigation/analytical.py`** is the shared table evaluator.
  Report unresolved choices instead of picking an arbitrary metric or entity.
  Preserve cell provenance. Deep series history uses the observations endpoint,
  not fictitious date bounds on `/query`.
- **Investigation composition is explicit.** Only ordered, selected document
  blocks and their dependencies are eligible for publication. Session preview
  can show private Notes and queries; the publish preview shows only what
  will be sent. Keep the existing hosted publication and clone contracts at
  the boundary. Do not write a project mirror as part of normal Session edits.

## TUI

The host (`jstdata/investigation/host.py`) composes Data, Research, and History
with the shared shell in `jstdata/investigation/shell/`. Data is read-only
until an explicit Add to query/New query action. Research tables use the
same evaluator as the CLI; saving a view creates a Note. Opening a Note
reopens that view on the Research tab. The Research left panel lists
Queries and Notes. History supports inspection,
supported reruns, and guarded undo. Use theme tokens, `:` for the palette,
`?` for contextual keys, and Esc for one navigation level back.

Existing `ActionSpec` screen factories under `jstdata/actions/` supply
reusable inspectors and renderers. Workspace, Remarks, and action trees
survive only for legacy import and older tutorial scenes, not as models
for new Session features. Keep old data importable; avoid adding new paths
that persist the old representation.

## Catalog and search

- Use `client.search_entities` / `search_metrics` with optional text,
  taxonomy, and repeatable anchors. Support union/intersect where offered.
- Relationship filters are `<relationship_type>:<to_entity_id>`; split on the
  first colon to preserve IDs like `sic:3674`. Use taxonomy for membership.

## Legacy onboarding (coached tutorials)

`jstdata/onboarding/` holds the tutorial catalog, coach, and chrome. Each
tutorial is one YAML in `onboarding/tutorials/` with `id`, `title`,
`level: guided|assisted|open`, `summary`, `start_action`, an embedded
`investigation` (workspace + action tree), and `phases` (`text`, `do`,
`until`). `InvestigationHost.start_tutorial` installs the investigation fresh
as `tutorial-<id>`, remembers the active one, and switches; `leave_tutorial`
switches back. Opening any other investigation ends the tutorial. When the
coach reaches the `done` phase it records completion, drops the coach bar, and
shows `TutorialComplete` (next tutorial / all tutorials / back to my
investigation / keep exploring); the `done` phase's `text` is its message.

The coach is **poll-based**: every 0.25s the host builds a `CoachSnapshot`
(workspace ids, query count, active action, focused widget ids, screen class,
Home destination, `coach_flags()`) and advances past satisfied phases. `until`
keys are ANDed: `workspace_metric_count`, `workspace_entity_count`,
`workspace_has_metric`, `workspace_has_entity`, `query_count`, `active_action`,
`focus` (widget id), `screen` (class name), `home_dest`, `screen_flag`, plus
`done`. Actions need no tutorial hooks; to expose extra state, add a
`coach_flags() -> set[str]` method to the screen (see `QueryScreen`). Every
guided/assisted phase must have a `do:` line (enforced by tests). Avoid `[...]`
in coach text; Textual parses it as markup.

**Tips** (`onboarding/tips.py`): outside tutorials, a `TipBox` docked at the
top shows a tip for the current screen / Home destination (`tip_for(CoachSnapshot)`, keyed
by screen class name). When you add an action, add a line to `_SCREENS` so it
gets a tip instead of the generic fallback. Write tips as instructions that
name the key in quotes: `Press "r" to load …`. On Home, the drawers, and the console,
`next_step_nudge` replaces the tip with the next thing to collect (2+ entities
→ add a metric; a metric → add entities; both → press `c` for a query).
