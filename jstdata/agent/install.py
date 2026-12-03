"""Copy the packaged jst agent skill into user-level skill directories, and
register the Jefferson Street MCP connector with Claude Code and Cursor."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, Callable, Optional

SKILL_NAME = "jst"
SKILL_FILENAME = "SKILL.md"

INSTALL_TARGETS: dict[str, tuple[str, ...]] = {
    "codex": (".agents", "skills", SKILL_NAME),
    "claude": (".claude", "skills", SKILL_NAME),
    "cursor": (".cursor", "skills", SKILL_NAME),
}

ALL_TARGETS = tuple(INSTALL_TARGETS)


def bundled_skill_text() -> str:
    return (
        files("jstdata.agent")
        .joinpath("skills", "jst", SKILL_FILENAME)
        .read_text(encoding="utf-8")
    )


def skill_dir(target: str, *, home: Path | None = None) -> Path:
    key = target.lower()
    if key not in INSTALL_TARGETS:
        raise ValueError(f"unknown agent install target: {target}")
    root = home or Path.home()
    return root.joinpath(*INSTALL_TARGETS[key])


def resolve_targets(target: str) -> tuple[str, ...]:
    key = target.lower()
    if key == "all":
        return ALL_TARGETS
    if key not in INSTALL_TARGETS:
        raise ValueError(f"unknown agent install target: {target}")
    return (key,)


def install_skill(target: str = "all", *, home: Path | None = None) -> list[Path]:
    """Write SKILL.md into the chosen user-level skill directories. Overwrites."""
    text = bundled_skill_text()
    written: list[Path] = []
    for name in resolve_targets(target):
        dest_dir = skill_dir(name, home=home)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / SKILL_FILENAME
        dest.write_text(text, encoding="utf-8")
        written.append(dest)
    return written


# --- MCP connector ----------------------------------------------------------

MCP_SERVER_NAME = "jstdata"
CLAUDE_TIMEOUT_S = 30


@dataclass(frozen=True)
class McpResult:
    """What ``install_mcp`` did for one agent app."""

    app: str  # "Claude Code" / "Cursor" / "Codex"
    status: str  # "added" | "exists" | "skipped" | "failed"
    detail: str = ""


def mcp_url(site_url: str) -> str:
    return f"{site_url.rstrip('/')}/mcp"


def claude_add_command(url: str) -> list[str]:
    return [
        "claude",
        "mcp",
        "add",
        "--transport",
        "http",
        "--scope",
        "user",
        MCP_SERVER_NAME,
        url,
    ]


def _tail(text: Optional[str]) -> str:
    lines = [line for line in (text or "").strip().splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


def install_mcp_claude(
    url: str,
    *,
    run: Callable[..., Any] = subprocess.run,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> McpResult:
    """Register the remote MCP server with Claude Code (user scope)."""
    app = "Claude Code"
    manual = " ".join(claude_add_command(url))
    exe = which("claude")
    if not exe:
        return McpResult(
            app, "skipped", f"`claude` isn't on PATH. To add it later: {manual}"
        )
    try:
        got = run(
            [exe, "mcp", "get", MCP_SERVER_NAME],
            capture_output=True,
            text=True,
            timeout=CLAUDE_TIMEOUT_S,
        )
        if got.returncode == 0:
            return McpResult(
                app, "exists", f"`{MCP_SERVER_NAME}` is already configured"
            )
        added = run(
            [exe, *claude_add_command(url)[1:]],
            capture_output=True,
            text=True,
            timeout=CLAUDE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return McpResult(app, "failed", f"`claude` didn't answer. Run: {manual}")
    except OSError as exc:
        return McpResult(app, "failed", f"couldn't run `claude` ({exc}). Run: {manual}")
    if added.returncode != 0:
        why = _tail(added.stderr) or _tail(added.stdout) or f"exit {added.returncode}"
        return McpResult(app, "failed", f"{why}. Run: {manual}")
    return McpResult(app, "added", url)


def cursor_mcp_path(*, home: Path | None = None) -> Path:
    return (home or Path.home()) / ".cursor" / "mcp.json"


def install_mcp_cursor(url: str, *, home: Path | None = None) -> McpResult:
    """Add ``mcpServers.jstdata`` to ``~/.cursor/mcp.json`` if it's missing."""
    app = "Cursor"
    root = home or Path.home()
    if not (root / ".cursor").is_dir():
        return McpResult(app, "skipped", "~/.cursor not found")
    path = cursor_mcp_path(home=root)
    data: dict[str, Any] = {}
    indent: int | str = 2
    if path.exists():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            return McpResult(app, "failed", f"couldn't read {path} ({exc})")
        if text.strip():
            try:
                loaded = json.loads(text)
            except ValueError:
                return McpResult(
                    app,
                    "failed",
                    f"{path} isn't valid JSON, so it was left alone. Add "
                    f'"{MCP_SERVER_NAME}": {{"url": "{url}"}} under "mcpServers" '
                    "yourself.",
                )
            if not isinstance(loaded, dict):
                return McpResult(
                    app, "failed", f"{path} isn't a JSON object; left alone"
                )
            data = loaded
            indent = _detect_indent(text)
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
        data["mcpServers"] = servers
    if not isinstance(servers, dict):
        return McpResult(
            app, "failed", f'"mcpServers" in {path} isn\'t an object; left alone'
        )
    if MCP_SERVER_NAME in servers:
        return McpResult(app, "exists", f"`{MCP_SERVER_NAME}` is already in {path}")
    servers[MCP_SERVER_NAME] = {"url": url}
    tmp = path.with_name(path.name + ".jst-tmp")
    try:
        tmp.write_text(
            json.dumps(data, indent=indent, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        return McpResult(app, "failed", f"couldn't write {path} ({exc})")
    return McpResult(app, "added", str(path))


def _detect_indent(text: str) -> int | str:
    """Keep the file's indentation (spaces or tabs) when rewriting it."""
    for line in text.splitlines()[1:]:
        stripped = line.lstrip(" \t")
        if stripped and len(stripped) != len(line):
            lead = line[: len(line) - len(stripped)]
            return "\t" if lead.startswith("\t") else len(lead)
    return 2


def install_mcp(
    target: str,
    site_url: str,
    *,
    home: Path | None = None,
    run: Callable[..., Any] = subprocess.run,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> list[McpResult]:
    """Register ``{site_url}/mcp`` with the chosen agent apps.

    Never raises for an app-level problem: each failure is a ``McpResult``.
    Run this before ``install_skill``, which creates ``~/.cursor`` itself.
    """
    url = mcp_url(site_url)
    results: list[McpResult] = []
    for name in resolve_targets(target):
        if name == "claude":
            results.append(install_mcp_claude(url, run=run, which=which))
        elif name == "cursor":
            results.append(install_mcp_cursor(url, home=home))
        elif name == "codex":
            results.append(
                McpResult(
                    "Codex", "skipped", "MCP isn't set up automatically for Codex"
                )
            )
    return results
