# Decision: Research dogfood path, local assistant, Session preview

**Date:** 2026-04-09  
**Status:** Accepted for the next push  
**Scope:** Data drill → named query → Research; Notes pin; llama.cpp assistant; live `jst preview`

## Context

Research tables are query-bound (`AnalyticalConfig.query_id` required). Workspace remains vestigial staging. We need a dogfood loop that creates named queries from Data drills, pins Notes to analytical configs, a tiny local assistant, and one Session preview surface (retire separate browse docs).

## Decisions

1. **Default draft query** — On Session load, `ensure_draft_query` keeps one `in_report=False` draft. Named Research work uses saved queries (`in_report=True`).

2. **Data drill → named query → `time_series`** — Enter on metric×entity (metric view entity / entity view metric) calls `open_research_from_pair`:
   - Add a named query (`{metric} · {entity}`, truncated ~28; empty/collision → `Query {n}`)
   - Ensure `AnalyticalConfig(kind=time_series, query_id=…)`
   - Open Research major + that config’s minor tab

3. **Notes pin** — `Note.analytical_config_id` optional. Edit UI lists Session configs; clear unpins. Notes list shows `pin: …`; Enter opens that Research table when pinned.

4. **Undo** — Still one-level via `session.yaml.bak` + `session.undo`. Research mutations that persist (query membership, configs, note+pin) are covered by saves.

5. **Assistant** — **llama.cpp** + **Qwen3.5-0.8B** entirely under `~/.jstdata` (`models/`, `vendor/llama.cpp/`, `bin/llama-cli`, `env.sh`). No Homebrew / global pip / shell-rc mutation. Core TUI works without a model. `jst assistant setup` (or first assistant open) installs once — no auto-download on boot. Validated JSON ops only: `query.add_resource` / open analytical table / `note.add`. Ambient actor `assistant` on `run_operation`. Never invent ids.

6. **Preview replaces browse** — `jst preview` starts the live localhost Session UI by default; `--static` keeps one-shot HTML. `jst browse` is a thin alias for one release, then docs drop it.

## Out of scope

- Transformations / chart-over-config  
- Full workspace deletion  
- Publish/clone Session redesign  
- Auto-download model during normal `jst` boot  

## Files of record

- `jstdata/investigation/host.py` — `ensure_draft_query` on reload; `open_research_from_pair`
- `jstdata/investigation/session.py` — `Note.analytical_config_id`
- `jstdata/investigation/local_llm.py` — llama.cpp / GGUF
- `jstdata/investigation/assistant_screen.py` — JSON op catalog
- `jstdata/cli.py` / browse→preview merge
