"""The installed agent guide, generated from the Session operation catalog."""

from __future__ import annotations

import re
from importlib.metadata import PackageNotFoundError, version
from typing import Iterable

import click

_PACKAGE = "jstdata"

_GUIDE = """Run `jst agent guide` for this manual or `jst agent install` to configure your agent.

## Hard rules

- Never invent metric, entity, taxonomy, or series IDs. Resolve with `jst actions search metrics` or `jst actions search entities`; inspect with `jst actions metadata`.
- Tag your actor: place `--actor agent` and `--session SESSION_ID` before the operation. Explicit targeting keeps your edits separate from the human's active TUI.
- Use `jst actions` to edit. Do not edit Session YAML directly or launch an interactive TUI without a request. Default output is `--format json`.
- Search with bounded limits. Fetch deep history by series, not by guessing date-window parameters on raw queries.

## Data model

- **Session**: the local container for queries, Notes and one Investigation.
- **Query**: metric × entity and/or explicit series, plus population and observation scope. Private by default. There is no staging workspace.
- **Note**: prose, evidence references, a declarative analytical view, or a combination. A reusable view is a Note without prose; adding commentary edits that same Note.
- **Investigation**: an ordered selection of query, Note, and markdown blocks. Saving research does not add it here. Publication is explicit.
- **History**: operation inputs, actors and immutable evidence artifacts. A successful edit may carry an `audit_warning` if the History event could not be recorded; do not retry an already committed edit.

## Audited research workflow

1. Search for stable IDs. Use `jst actions execute` for the shared CLI, palette and assistant catalog.
2. Create and run a private query. Evaluate `table.evaluate` for normalized values and per-cell provenance. If the evaluator reports an unresolved selector, supply it explicitly.
3. Save a view or commentary with a Note. For a handoff, tell the user `jst open SESSION_ID` or `jst preview`. Do not drive their TUI.
4. Add selected content only when requested. Review `investigation.preview` before `jst publish`. Inspect evidence with `history.inspect`; use the revision from `session.show` to guard `session.undo`.

## Common recipes

After resolving IDs, substitute them below:

```sh
jst actions --actor agent session create --input '{"id":"demo","title":"Macro comparison"}'
jst actions --actor agent --session demo query add --name "GDP" --metric METRIC_ID --entity ENTITY_ID
jst actions --actor agent --session demo table evaluate --input '{"query_id":1,"kind":"time_series"}'
jst actions --actor agent --session demo note add --input '{"view":{"query_id":1,"kind":"time_series"}}'
jst actions --actor agent --session demo note edit --input '{"note_id":"n-1","text":"Commentary grounded in the results."}'
```

Use the IDs returned by the commands. Add a Note to the Investigation with
`investigation add --input '{"type":"note","ref":"n-1"}'` only when it belongs in the shared document.
"""


def package_version() -> str:
    try:
        return version(_PACKAGE)
    except PackageNotFoundError:
        return "unknown"


def _first_line(text: str | None) -> str:
    if not text:
        return ""
    line = text.strip().splitlines()[0].strip()
    # Click often embeds ``\\b`` blocks; collapse leftover whitespace.
    return re.sub(r"\s+", " ", line)


def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _param_token(param: click.Parameter) -> str | None:
    """Compact signature fragment for one Click parameter."""
    if getattr(param, "hidden", False):
        return None
    if isinstance(param, click.Argument):
        name = (param.metavar or param.name or "ARG").upper()
        if param.nargs == -1:
            name = f"{name}..."
        return name if param.required else f"[{name}]"
    if isinstance(param, click.Option):
        # Prefer the long form.
        opt = next((o for o in param.opts if o.startswith("--")), None)
        if opt is None:
            opt = param.opts[0] if param.opts else f"--{param.name}"
        if param.is_flag or param.count:
            return opt if param.required else f"[{opt}]"
        meta = (param.metavar or param.name or "VALUE").upper()
        token = f"{opt} {meta}"
        return token if param.required else f"[{token}]"
    return None


def format_command_params(cmd: click.Command) -> str:
    parts: list[str] = []
    for param in cmd.params:
        token = _param_token(param)
        if token:
            parts.append(token)
    return " ".join(parts)


def iter_leaf_commands(
    root: click.Group,
    *,
    prog: str = "jst",
) -> Iterable[tuple[str, click.Command]]:
    """Yield ``(invocation, command)`` for every leaf command under ``root``."""

    def walk(
        cmd: click.Command, parts: list[str], ctx: click.Context
    ) -> Iterable[tuple[str, click.Command]]:
        if isinstance(cmd, click.Group):
            seen: set[int] = set()
            for name in sorted(cmd.list_commands(ctx)):
                sub = cmd.get_command(ctx, name)
                if sub is None or getattr(sub, "hidden", False):
                    continue
                # Skip Click aliases that point at the same command object.
                sub_id = id(sub)
                if sub_id in seen:
                    continue
                seen.add(sub_id)
                sub_ctx = click.Context(sub, info_name=name, parent=ctx)
                yield from walk(sub, parts + [name], sub_ctx)
            return
        invocation = " ".join(parts)
        yield invocation, cmd

    root_ctx = click.Context(root, info_name=prog)
    yield from walk(root, [prog], root_ctx)


def render_commands_table(root: click.Group) -> str:
    lines = [
        "| Command | Description | Parameters |",
        "|---------|-------------|------------|",
    ]
    for invocation, cmd in iter_leaf_commands(root):
        desc = _first_line(cmd.help) or _first_line(cmd.short_help) or ""
        params = format_command_params(cmd)
        lines.append(
            f"| `{_md_cell(invocation)}` | {_md_cell(desc)} | {_md_cell(params)} |"
        )
    return "\n".join(lines)


def render_agent_guide(cli_group: click.Group) -> str:
    from .ops.session_commands import COMMANDS

    operations = ["| Operation | Input fields | Effect |", "|---|---|---|"]
    operations.extend(
        f"| `{name}` | {_md_cell(spec.fields)} | {'Edit' if spec.writes else 'Read'} |"
        for name, spec in COMMANDS.items()
    )
    return "\n".join([
        f"# jstdata agent guide (v{package_version()})", "", _GUIDE.rstrip(), "",
        "## Shared Session operations", "", *operations, "", "## CLI commands", "",
        render_commands_table(cli_group), "",
    ])
