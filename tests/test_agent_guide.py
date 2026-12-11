"""Tests for ``jst agent guide``."""

from click.testing import CliRunner

from jstdata.agent_guide import (
    format_command_params,
    iter_leaf_commands,
    package_version,
    render_agent_guide,
)
from jstdata.cli import cli


def test_agent_guide_cli():
    runner = CliRunner()
    result = runner.invoke(cli, ["agent", "guide"])
    assert result.exit_code == 0
    out = result.output
    assert out.startswith("# jstdata agent guide (v")
    assert "## Hard rules" in out
    for heading in ("Data model", "Audited research workflow", "Common recipes", "Shared Session operations", "CLI commands"):
        assert f"## {heading}" in out
    for token in ("--actor agent", "--session SESSION_ID", "table.evaluate", "note.edit", "investigation.preview",
                  "history.inspect", "audit_warning", "Never invent", "Session YAML",
                  "jst open SESSION_ID", "--format json"):
        assert token in out
    assert "## Workspaces" not in out
    assert "jst actions workspace add" not in out.split("## CLI commands")[0]


def test_agent_guide_hyphenated_is_deprecated():
    runner = CliRunner()
    result = runner.invoke(cli, ["agent-guide"])
    assert result.exit_code == 0
    assert "Deprecated" in result.output
    assert "jst agent guide" in result.output
    # Guide body still printed (soft deprecation).
    assert "# jstdata agent guide (v" in result.output


def test_agent_guide_lists_all_leaf_commands():
    guide = render_agent_guide(cli)
    for invocation, _cmd in iter_leaf_commands(cli):
        assert f"`{invocation}`" in guide, invocation


def test_agent_guide_uses_shared_operation_catalog():
    from jstdata.ops.session_commands import COMMANDS

    guide = render_agent_guide(cli)
    for name in COMMANDS:
        assert f"| `{name}` |" in guide
    assert guide.index("## Hard rules") < guide.index("## Common recipes") < guide.index("## CLI commands")


def test_format_command_params_includes_options():
    cmd = None
    for invocation, leaf in iter_leaf_commands(cli):
        if invocation == "jst actions search metrics":
            cmd = leaf
            break
    assert cmd is not None
    params = format_command_params(cmd)
    assert "QUERY" in params or "[QUERY]" in params
    assert "--taxonomy" in params
    assert "--format" in params


def test_package_version_nonempty():
    assert package_version()
    assert package_version() != ""
