"""The CLI, palette, TUI and assistant meet at the Session operation boundary."""

import asyncio
import json
import sqlite3
from types import SimpleNamespace

from click.testing import CliRunner
from textual.widgets import DataTable

from jstdata.cli import cli
from jstdata.investigation.active import ActiveContext, load_active, save_active
from jstdata.investigation.artifact_modal import ArtifactModal
from jstdata.investigation.host import InvestigationHost
from jstdata.investigation.research_overview import ResearchOverview
from jstdata.investigation.session_store import (
    create_session,
    edit_session,
    load_session,
    session_backup_path,
    session_yaml_path,
)
from jstdata.onboarding import mark_prompted
from jstdata.ops.runner import get_store
from jstdata.ops.session_commands import execute


class Client:
    def query(self, **kwargs):
        if kwargs.get("offset"):
            return []
        return [
            SimpleNamespace(
                series=SimpleNamespace(
                    id="annual-gdp", metric_id="gdp", frequency="annual", units="USD",
                    entities=[SimpleNamespace(id="us", label="US")],
                ),
                observations=[
                    SimpleNamespace(observation_timestamp="2024-01-01",
                                    release_timestamp="2025-01-01", value=12, release_id="filing")
                ],
            )
        ]

    def get_metric(self, metric_id):
        return SimpleNamespace(id=metric_id, label="GDP")

    def get_entity(self, entity_id):
        return SimpleNamespace(id=entity_id, label="US")


def test_headless_handoff_palette_and_view_note(tmp_path, monkeypatch):
    monkeypatch.setattr("jstdata.client.APP_DIR", tmp_path)
    monkeypatch.setattr("jstdata.investigation.active.APP_DIR", tmp_path)
    monkeypatch.setattr("jstdata.cli.client", Client())
    create_session("demo", app_dir=tmp_path)
    create_session("other", app_dir=tmp_path)
    save_active(ActiveContext(investigation="demo", session="demo"), app_dir=tmp_path)
    mark_prompted(tmp_path)
    cli_args = ["actions", "--actor", "agent:handoff", "--session", "demo"]
    runner = CliRunner()
    result = runner.invoke(cli, [
        *cli_args, "query", "add", "--name", "GDP", "--metric", "gdp", "--entity", "us",
    ])
    assert result.exit_code == 0, (result.output, result.exception)
    query = json.loads(result.output)["data"]["query"]
    assert query["in_report"] is False
    result = runner.invoke(cli, [*cli_args, "table", "evaluate", "--input", '{"query_id":1}'])
    assert result.exit_code == 0, (result.output, result.exception)
    evaluation = json.loads(result.output)["data"]
    assert evaluation["rows"][0]["values"] == {"us": 12}

    yaml = session_yaml_path("demo", app_dir=tmp_path)
    backup = session_backup_path("demo", app_dir=tmp_path)
    snapshot = yaml.read_bytes(), backup.read_bytes()

    async def run():
        app = InvestigationHost(Client(), app_dir=tmp_path)
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            from jstdata.investigation.data_hub import DataHubScreen

            assert isinstance(app.screen, DataHubScreen)
            await pilot.press("2")
            await pilot.pause()
            assert isinstance(app.screen, ResearchOverview)
            await pilot.press("colon")
            await pilot.pause()
            await pilot.press(*"open query 1", "enter")
            await pilot.pause()
            for _ in range(20):
                if list(app.screen.query(DataTable)) and app.screen.query_one(DataTable).row_count:
                    break
                await pilot.pause(0.03)
            assert app.screen.query_one(DataTable).row_count == 1
            assert app.shell_tabs.major == "research"
            app.switch_major_tab("data")
            await pilot.pause()
            app.switch_major_tab("research")
            await pilot.pause()
            assert snapshot == (yaml.read_bytes(), backup.read_bytes())

            # An unrelated process retargeting its default must not retarget this TUI.
            save_active(ActiveContext(investigation="other", session="other"), app_dir=tmp_path)
            app._poll_files()
            await pilot.press("colon")
            await pilot.pause()
            await pilot.press(*"save view", "enter")
            await pilot.pause()
            note = load_session("demo", app_dir=tmp_path).notes["n-1"]
            assert note.text == "" and note.title is None and note.view.query_id == 1
            assert "text" not in note.to_dict()
            assert not load_session("other", app_dir=tmp_path).notes
            assert "Note n-1" in app._dispatch_assistant_op(
                {"op": "note.edit", "note_id": "n-1", "text": "GDP evidence"}
            )
            edited = load_session("demo", app_dir=tmp_path).notes["n-1"]
            assert (edited.id, edited.text, edited.view) == ("n-1", "GDP evidence", note.view)
            await pilot.press("colon")
            await pilot.pause()
            await pilot.press(*"open note n-1", "enter")
            await pilot.pause()
            assert app.shell_tabs.major == "research"
            assert app.shell_tabs.active_id() == "note:n-1"
            event = next(row for row in get_store(app_dir=tmp_path).list_events(investigation_id="demo")
                         if row["operation"] == "note.edit")
            app.switch_major_tab("history")
            await pilot.pause()
            app.open_history_event(event["event_id"])
            for _ in range(20):
                if isinstance(app.screen, ArtifactModal):
                    break
                await pilot.pause(0.03)
            assert isinstance(app.screen, ArtifactModal)
            assert app.screen.event["event_id"] == event["event_id"]

    asyncio.run(run())
    rows = get_store(app_dir=tmp_path).list_events(investigation_id="demo")
    assert {(row["operation"], row["actor"]) for row in rows} >= {
        ("query.add", "agent:handoff"), ("table.evaluate", "tui"),
        ("note.add", "tui"), ("note.edit", "assistant"),
    }


def test_commit_survives_history_failure_and_undo_rejects_stale_revision(tmp_path, monkeypatch):
    create_session("demo", app_dir=tmp_path)

    def record(*args, **kwargs):
        raise sqlite3.OperationalError("history failed")

    monkeypatch.setattr("jstdata.ops.logstore.ActionLogStore.record_event", record)
    first = execute("query.add", {"metric": ["gdp"]}, session_id="demo", app_dir=tmp_path)
    assert first.status == "success" and first.audit_warning
    second = execute("query.add", {"metric": ["cpi"]}, session_id="demo", app_dir=tmp_path)
    assert first.data["revision"] != second.data["revision"]
    undo = execute("session.undo", {"revision": first.data["revision"]},
                   session_id="demo", app_dir=tmp_path)
    assert undo.status == "error"
    assert list(load_session("demo", app_dir=tmp_path).queries) == [1, 2]


def test_clone_uses_session_snapshot_and_preserves_remote_slug_resolution(tmp_path, monkeypatch):
    monkeypatch.setattr("jstdata.client.APP_DIR", tmp_path)
    monkeypatch.setattr("jstdata.investigation.active.APP_DIR", tmp_path)
    create_session("demo", app_dir=tmp_path)
    execute("note.add", {"text": "Private research"}, session_id="demo", app_dir=tmp_path)
    yaml = session_yaml_path("demo", app_dir=tmp_path)
    before = yaml.read_bytes()

    runner = CliRunner()
    result = runner.invoke(cli, ["clone", "demo", "--as", "branched"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert load_active(app_dir=tmp_path).session == "branched"
    assert load_session("branched", app_dir=tmp_path).notes["n-1"].text == "Private research"
    assert yaml.read_bytes() == before
    assert not (tmp_path / "projects" / "branched").exists()

    received = []

    def clone_publication(url, **kwargs):
        received.append(url)
        return SimpleNamespace(id="imported", title="Imported copy")

    monkeypatch.setattr("jstdata.cli._site_url", lambda: "https://example.test")
    monkeypatch.setattr("jstdata.publish.clone_publication", clone_publication)
    result = runner.invoke(cli, ["clone", "AbCdEf1234"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert received == ["AbCdEf1234"]


def test_legacy_flags_target_the_exact_session_lineage(tmp_path, monkeypatch):
    monkeypatch.setattr("jstdata.client.APP_DIR", tmp_path)
    monkeypatch.setattr("jstdata.investigation.active.APP_DIR", tmp_path)
    for project in ("us", "europe"):
        sid = f"{project}-gdp"
        create_session(sid, app_dir=tmp_path)
        edit_session(sid, lambda session: setattr(session, "migrated_from", {
            "project": project, "investigation": "gdp",
        }), app_dir=tmp_path)
        execute("query.add", {"metric": ["gdp"]}, session_id=sid, app_dir=tmp_path)

    cli_args = ["actions", "query", "patch", "1", "--add-metric", "cpi", "--investigation", "gdp"]
    runner = CliRunner()
    result = runner.invoke(cli, [*cli_args, "--project", "missing"])
    assert result.exit_code != 0
    result = runner.invoke(cli, [*cli_args, "--project", "europe"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert "revision" in json.loads(result.output)["data"]
    assert load_session("us-gdp", app_dir=tmp_path).queries[1].metric == ["gdp"]
    assert load_session("europe-gdp", app_dir=tmp_path).queries[1].metric == ["gdp", "cpi"]


def test_history_filters_include_legacy_remarks_and_saved_view_dependencies(tmp_path):
    create_session("demo", app_dir=tmp_path)
    edit_session("demo", lambda session: setattr(session, "migrated_from", {
        "project": "old-project", "investigation": "old-tab",
    }), app_dir=tmp_path)
    log = get_store(app_dir=tmp_path)
    ts = "2026-01-01T00:00:00Z"
    log.record_event(event_id="old-remark", operation="remark.add", status="success",
                     project_id="old-project", investigation_id="old-tab", duration_ms=0,
                     inputs={"query_id": 1}, started_at=ts, completed_at=ts)

    def run(name, **inputs):
        return execute(name, inputs, session_id="demo", app_dir=tmp_path)

    query = run("query.add", metric=["gdp"])
    view = run("note.add", view={"query_id": query.data["query_id"]})
    note_id = view.data["note_id"]
    selection = run("investigation.add", type="note", ref=note_id)

    def matching(**filters):
        return {event["event_id"] for event in run("history.list", **filters).data}

    assert matching(object_kind="query") == {"old-remark", query.event_id, view.event_id}
    assert matching(object_kind="note") == {"old-remark", view.event_id, selection.event_id}
    assert matching(object_kind="query", object_id="1") == {"old-remark", query.event_id, view.event_id}
    assert matching(object_kind="note", object_id=note_id) == {view.event_id, selection.event_id}
