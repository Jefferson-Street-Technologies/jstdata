"""Tests for the packaged jst skill and ``jst agent install``."""

import json
import subprocess
from pathlib import Path

from click.testing import CliRunner

from jstdata.agent.install import (
    ALL_TARGETS,
    McpResult,
    bundled_skill_text,
    install_mcp,
    install_mcp_claude,
    install_mcp_cursor,
    install_skill,
    skill_dir,
)
from jstdata.cli import cli


def test_bundled_skill_is_a_pointer():
    text = bundled_skill_text()
    assert text.startswith("---\n")
    assert "name: jst" in text
    assert "jst agent guide" in text
    # Pure pointer: no duplicated operating policy or retired commands.
    assert "jst actions" not in text
    assert "jst query add" not in text
    assert "jst action add" not in text
    assert "Do not edit" not in text
    assert "Hard rules" not in text


def test_install_skill_cursor_only(tmp_path: Path):
    written = install_skill("cursor", home=tmp_path)
    dest = tmp_path / ".cursor" / "skills" / "jst" / "SKILL.md"
    assert written == [dest]
    assert dest.read_text(encoding="utf-8") == bundled_skill_text()
    assert not (tmp_path / ".claude" / "skills" / "jst" / "SKILL.md").exists()
    assert not (tmp_path / ".agents" / "skills" / "jst" / "SKILL.md").exists()


def test_install_skill_all_overwrites(tmp_path: Path):
    first = install_skill("all", home=tmp_path)
    assert {p.parent.name for p in first} == {"jst"}
    assert len(first) == len(ALL_TARGETS)
    for name in ALL_TARGETS:
        dest = skill_dir(name, home=tmp_path) / "SKILL.md"
        dest.write_text("stale\n", encoding="utf-8")
    second = install_skill("all", home=tmp_path)
    expected = bundled_skill_text()
    for path in second:
        assert path.read_text(encoding="utf-8") == expected


def _patch_install_home(monkeypatch, tmp_path: Path, *, run=None, which=None):
    """Point the CLI's installers at ``tmp_path``; never touch a real ``claude``."""
    import jstdata.agent.install as mod

    real_install_skill = mod.install_skill
    real_install_mcp = mod.install_mcp

    def fake_install(target: str, *, home=None):
        return real_install_skill(target, home=tmp_path)

    def fake_mcp(target: str, site_url: str, **_):
        return real_install_mcp(
            target,
            site_url,
            home=tmp_path,
            run=run or _no_run,
            which=which or (lambda name: None),
        )

    monkeypatch.setattr("jstdata.agent.install.install_skill", fake_install)
    monkeypatch.setattr("jstdata.agent.install.install_mcp", fake_mcp)
    monkeypatch.delenv("JSTDATA_SITE_URL", raising=False)


def _no_run(*args, **kwargs):
    raise AssertionError("unexpected subprocess call")


def test_agent_install_cli(tmp_path: Path, monkeypatch):
    _patch_install_home(monkeypatch, tmp_path)
    runner = CliRunner()
    result = runner.invoke(cli, ["agent", "install", "claude"])
    assert result.exit_code == 0, result.output
    dest = tmp_path / ".claude" / "skills" / "jst" / "SKILL.md"
    assert dest.exists()
    assert str(dest) in result.output
    assert "Use the jst skill" in result.output
    assert "jst agent guide" in result.output


def test_agent_install_cli_defaults_to_all(tmp_path: Path, monkeypatch):
    _patch_install_home(monkeypatch, tmp_path)
    result = CliRunner().invoke(cli, ["agent", "install"])
    assert result.exit_code == 0, result.output
    for rel in (
        Path(".cursor") / "skills" / "jst" / "SKILL.md",
        Path(".claude") / "skills" / "jst" / "SKILL.md",
        Path(".agents") / "skills" / "jst" / "SKILL.md",
    ):
        assert (tmp_path / rel).exists(), rel


def test_agent_guide_deprecated_alias_still_prints_guide():
    runner = CliRunner()
    nested = runner.invoke(cli, ["agent", "guide"])
    top = runner.invoke(cli, ["agent-guide"])
    assert nested.exit_code == 0, nested.output
    assert top.exit_code == 0, top.output
    assert nested.output.startswith("# jstdata agent guide (v")
    # Soft deprecation: stderr warning, stdout still the guide.
    assert "Deprecated" in top.output
    assert (
        top.output.rstrip().endswith(nested.output.rstrip())
        or nested.output in top.output
    )


# --- MCP connector (JEF-208) -------------------------------------------------

SITE = "https://site.test"
MCP = f"{SITE}/mcp"


class FakeRun:
    """Records ``claude`` invocations; returns scripted exit codes."""

    def __init__(self, *, get_rc=1, add_rc=0, add_stderr="", raise_on=None):
        self.calls = []
        self.get_rc = get_rc
        self.add_rc = add_rc
        self.add_stderr = add_stderr
        self.raise_on = raise_on

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        assert kwargs.get("timeout"), "claude must run with a timeout"
        sub = args[2]
        if self.raise_on == sub:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        rc = self.get_rc if sub == "get" else self.add_rc
        stderr = self.add_stderr if sub == "add" else ""
        return subprocess.CompletedProcess(args, rc, stdout="", stderr=stderr)


def _which(name):
    return "/usr/local/bin/claude" if name == "claude" else None


def test_mcp_claude_adds_when_missing():
    run = FakeRun(get_rc=1)
    result = install_mcp_claude(MCP, run=run, which=_which)
    assert result == McpResult("Claude Code", "added", MCP)
    assert run.calls == [
        ["/usr/local/bin/claude", "mcp", "get", "jstdata"],
        [
            "/usr/local/bin/claude",
            "mcp",
            "add",
            "--transport",
            "http",
            "--scope",
            "user",
            "jstdata",
            MCP,
        ],
    ]


def test_mcp_claude_skips_when_present():
    run = FakeRun(get_rc=0)
    result = install_mcp_claude(MCP, run=run, which=_which)
    assert result.status == "exists"
    assert len(run.calls) == 1


def test_mcp_claude_not_on_path():
    result = install_mcp_claude(MCP, run=_no_run, which=lambda name: None)
    assert result.status == "skipped"
    assert "claude mcp add --transport http --scope user jstdata" in result.detail


def test_mcp_claude_add_failure_is_a_warning():
    run = FakeRun(get_rc=1, add_rc=1, add_stderr="boom\nconfig locked\n")
    result = install_mcp_claude(MCP, run=run, which=_which)
    assert result.status == "failed"
    assert "config locked" in result.detail


def test_mcp_claude_timeout_is_a_warning():
    run = FakeRun(raise_on="get")
    result = install_mcp_claude(MCP, run=run, which=_which)
    assert result.status == "failed"
    assert "didn't answer" in result.detail


def test_mcp_cursor_skips_without_cursor_dir(tmp_path: Path):
    result = install_mcp_cursor(MCP, home=tmp_path)
    assert result.status == "skipped"
    assert not (tmp_path / ".cursor").exists()


def test_mcp_cursor_creates_file(tmp_path: Path):
    (tmp_path / ".cursor").mkdir()
    result = install_mcp_cursor(MCP, home=tmp_path)
    assert result.status == "added"
    data = json.loads((tmp_path / ".cursor" / "mcp.json").read_text())
    assert data == {"mcpServers": {"jstdata": {"url": MCP}}}


def test_mcp_cursor_preserves_existing_content(tmp_path: Path):
    (tmp_path / ".cursor").mkdir()
    path = tmp_path / ".cursor" / "mcp.json"
    existing = {
        "mcpServers": {"github": {"command": "gh-mcp", "args": ["--x"]}},
        "other": [1, 2, {"keep": True}],
    }
    path.write_text(json.dumps(existing, indent=4) + "\n")
    result = install_mcp_cursor(MCP, home=tmp_path)
    assert result.status == "added"
    text = path.read_text()
    data = json.loads(text)
    assert data["other"] == existing["other"]
    assert data["mcpServers"]["github"] == existing["mcpServers"]["github"]
    assert data["mcpServers"]["jstdata"] == {"url": MCP}
    assert list(data["mcpServers"]) == ["github", "jstdata"]
    assert '\n    "mcpServers"' in text  # indentation kept


def test_mcp_cursor_leaves_invalid_json_alone(tmp_path: Path):
    (tmp_path / ".cursor").mkdir()
    path = tmp_path / ".cursor" / "mcp.json"
    path.write_text('{"mcpServers": {,,}\n')
    result = install_mcp_cursor(MCP, home=tmp_path)
    assert result.status == "failed"
    assert "isn't valid JSON" in result.detail
    assert path.read_text() == '{"mcpServers": {,,}\n'


def test_mcp_cursor_skips_when_present(tmp_path: Path):
    (tmp_path / ".cursor").mkdir()
    path = tmp_path / ".cursor" / "mcp.json"
    original = '{"mcpServers": {"jstdata": {"url": "https://other.test/mcp"}}}'
    path.write_text(original)
    result = install_mcp_cursor(MCP, home=tmp_path)
    assert result.status == "exists"
    assert path.read_text() == original


def test_install_mcp_targets(tmp_path: Path):
    (tmp_path / ".cursor").mkdir()
    run = FakeRun(get_rc=1)
    results = install_mcp("all", SITE + "/", home=tmp_path, run=run, which=_which)
    by_app = {r.app: r.status for r in results}
    assert by_app == {"Codex": "skipped", "Claude Code": "added", "Cursor": "added"}
    assert run.calls[-1][-1] == MCP

    only_cursor = install_mcp("cursor", SITE, home=tmp_path, run=_no_run, which=_which)
    assert [r.app for r in only_cursor] == ["Cursor"]


def test_agent_install_cli_adds_mcp(tmp_path: Path, monkeypatch):
    (tmp_path / ".cursor").mkdir()
    run = FakeRun(get_rc=1)
    _patch_install_home(monkeypatch, tmp_path, run=run, which=_which)
    result = CliRunner().invoke(cli, ["agent", "install", "--site-url", SITE])
    assert result.exit_code == 0, result.output
    assert "Claude Code: added" in result.output
    assert "Cursor: added" in result.output
    assert "Codex: skipped" in result.output
    assert "ask you to sign in to Jefferson Street" in result.output
    data = json.loads((tmp_path / ".cursor" / "mcp.json").read_text())
    assert data["mcpServers"]["jstdata"] == {"url": MCP}


def test_agent_install_cli_cursor_needs_existing_cursor_dir(
    tmp_path: Path, monkeypatch
):
    # The skill install creates ~/.cursor; MCP must look before that happens.
    _patch_install_home(monkeypatch, tmp_path)
    result = CliRunner().invoke(cli, ["agent", "install", "cursor", "--site-url", SITE])
    assert result.exit_code == 0, result.output
    assert "Cursor: skipped" in result.output
    assert not (tmp_path / ".cursor" / "mcp.json").exists()
    assert (tmp_path / ".cursor" / "skills" / "jst" / "SKILL.md").exists()


def test_agent_install_cli_no_mcp(tmp_path: Path, monkeypatch):
    (tmp_path / ".cursor").mkdir()
    _patch_install_home(monkeypatch, tmp_path, run=_no_run, which=_which)
    result = CliRunner().invoke(cli, ["agent", "install", "--no-mcp"])
    assert result.exit_code == 0, result.output
    assert "MCP" not in result.output
    assert not (tmp_path / ".cursor" / "mcp.json").exists()


def test_agent_install_cli_claude_failure_does_not_fail_install(
    tmp_path: Path, monkeypatch
):
    run = FakeRun(get_rc=1, add_rc=2, add_stderr="nope")
    _patch_install_home(monkeypatch, tmp_path, run=run, which=_which)
    result = CliRunner().invoke(cli, ["agent", "install", "claude", "--site-url", SITE])
    assert result.exit_code == 0, result.output
    assert "Claude Code: not added - nope" in result.output
    assert (tmp_path / ".claude" / "skills" / "jst" / "SKILL.md").exists()
