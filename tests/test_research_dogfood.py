"""Research dogfood: drill naming, note pin, assistant catalog, preview sections."""

from __future__ import annotations

import os
from pathlib import Path

from jstdata.browse.server import session_sections_html
from jstdata.investigation import create_investigation, load_session, save_session
from jstdata.investigation.api import add_query, persist_investigation
from jstdata.investigation.local_llm import ASSISTANT_OPS, validate_assistant_op
from jstdata.investigation.naming import suggest_query_name, unique_query_name
from jstdata.investigation.session import Note
from jstdata.ops.session_ops import note_add


def test_suggest_query_name_truncates_and_falls_back():
    name = suggest_query_name(
        ["very-long-metric-identifier-xyz"],
        ["very-long-entity-name-abc"],
        labels={
            "very-long-metric-identifier-xyz": "Extremely Long Metric Label Here",
            "very-long-entity-name-abc": "Extremely Long Entity Label Here",
        },
        limit=28,
    )
    assert len(name) <= 28
    assert name.endswith("…") or "·" in name or name.startswith("Query ")

    collided = unique_query_name("GDP · USA", ["GDP · USA", "Query 1"])
    assert collided == "Query 2"

    short = suggest_query_name(
        ["gdp"], ["usa"], labels={"gdp": "GDP", "usa": "USA"}
    )
    assert short == "GDP · USA"


def test_drill_creates_named_query_and_time_series(tmp_path: Path):
    inv = create_investigation(
        "drill-demo",
        title="Drill demo",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    existing = [q.name or "" for q in inv.queries.values()]
    auto_name = suggest_query_name(
        ["gdp"],
        ["usa"],
        labels={"gdp": "GDP", "usa": "United States"},
        existing_names=existing,
    )
    query = add_query(
        inv,
        name=auto_name,
        metric=["gdp"],
        entity=["usa"],
        tail=24,
        app_dir=tmp_path,
        persist=True,
    )
    query.in_report = True
    persist_investigation(inv, app_dir=tmp_path)

    session = load_session("drill-demo", app_dir=tmp_path)
    session.apply_investigation(inv)
    cfg = session.ensure_analytical_config(
        kind="time_series",
        query_id=query.id,
        sort_by="value",
    )
    save_session(session, app_dir=tmp_path)

    session = load_session("drill-demo", app_dir=tmp_path)
    assert query.id in session.queries
    assert session.queries[query.id].in_report is True
    assert session.queries[query.id].metric == ["gdp"]
    assert session.queries[query.id].entity == ["usa"]
    assert cfg.id in session.analytical_configs
    assert session.analytical_configs[cfg.id].kind == "time_series"
    assert session.analytical_configs[cfg.id].query_id == query.id
    assert "GDP" in (session.queries[query.id].name or "")


def test_note_pin_round_trip(tmp_path: Path):
    inv = create_investigation(
        "pin-demo",
        title="Pin demo",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    query = add_query(
        inv,
        name="GDP · USA",
        metric=["gdp"],
        entity=["usa"],
        app_dir=tmp_path,
        persist=True,
    )
    session = load_session("pin-demo", app_dir=tmp_path)
    session.apply_investigation(inv)
    cfg = session.ensure_analytical_config(
        kind="time_series", query_id=query.id
    )
    save_session(session, app_dir=tmp_path)

    result = note_add(
        title="Pinned",
        text="See the time series",
        analytical_config_id=cfg.id,
        investigation="pin-demo",
        app_dir=tmp_path,
    )
    assert result.status == "success"
    note_id = result.data["note_id"]
    session = load_session("pin-demo", app_dir=tmp_path)
    assert session.notes[note_id].analytical_config_id == cfg.id

    # Persist clear pin via Note.to_dict / from_dict
    session.notes[note_id].analytical_config_id = None
    save_session(session, app_dir=tmp_path)
    session = load_session("pin-demo", app_dir=tmp_path)
    assert session.notes[note_id].analytical_config_id is None

    # Re-pin and ensure open path has config
    session.notes[note_id].analytical_config_id = cfg.id
    save_session(session, app_dir=tmp_path)
    session = load_session("pin-demo", app_dir=tmp_path)
    pin = session.notes[note_id].analytical_config_id
    assert pin in session.analytical_configs


def test_assistant_stays_under_jstdata_root(tmp_path: Path):
    from jstdata.investigation.local_llm import (
        bin_dir,
        ensure_bin_on_process_path,
        ensure_path_persistence,
        env_sh_path,
        resolve_llama_cli,
        vendor_llama_dir,
        write_env_sh,
        _install_cli_wrapper,
        PATH_MARKER,
    )

    real = tmp_path / "vendor" / "llama.cpp" / "llama-cli"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    real.chmod(0o755)

    wrapped = _install_cli_wrapper(real, app_dir=tmp_path)
    assert wrapped.is_file()
    assert wrapped.is_relative_to(tmp_path)
    ensure_bin_on_process_path(app_dir=tmp_path)
    assert str(bin_dir(app_dir=tmp_path)) in os.environ.get("PATH", "")
    assert resolve_llama_cli(app_dir=tmp_path) == str(wrapped)

    updated = ensure_path_persistence(app_dir=tmp_path)
    assert updated == [env_sh_path(app_dir=tmp_path)]
    env = write_env_sh(app_dir=tmp_path)
    text = env.read_text(encoding="utf-8")
    assert PATH_MARKER in text
    assert str(bin_dir(app_dir=tmp_path)) in text
    assert str(tmp_path) in text
    assert vendor_llama_dir(app_dir=tmp_path).is_relative_to(tmp_path)


def test_assistant_catalog_validation_without_model():
    assert "note.add" in ASSISTANT_OPS
    ok = validate_assistant_op(
        '{"op":"note.add","title":"T","text":"hello","analytical_config_id":"ac-1"}'
    )
    assert ok["op"] == "note.add"
    assert ok["text"] == "hello"
    assert ok["analytical_config_id"] == "ac-1"

    table = validate_assistant_op(
        {"op": "research.open_table", "kind": "time_series", "query_id": 2}
    )
    assert table["op"] == "research.open_table"
    assert table["kind"] == "time_series"
    assert table["query_id"] == 2

    add = validate_assistant_op(
        {"op": "query.add_resource", "query_id": 1, "metric": ["gdp"]}
    )
    assert add["metric"] == ["gdp"]

    bad = validate_assistant_op({"op": "hack.the.planet"})
    assert bad["op"] == "clarify"

    junk = validate_assistant_op("not json at all")
    assert junk["op"] == "clarify"


def test_assistant_panel_does_not_shadow_textual_context():
    """Regression: ``self._context = {}`` kills Textual's message pump."""
    from jstdata.investigation.assistant_screen import AssistantPanel

    panel = AssistantPanel()
    panel._assistant_context = {"session_id": "s1"}
    assert callable(panel._context)
    assert panel._assistant_context["session_id"] == "s1"


def test_assistant_retry_reruns_last_utterance(tmp_path: Path):
    """Ctrl+R should re-run the previous ask via the propose pipeline."""
    import asyncio

    from jstdata.investigation.assistant_screen import AssistantPanel
    from textual.app import App
    from textual.widgets import Input, Static

    calls: list[str] = []

    class _Host(App):
        def compose(self):
            yield AssistantPanel()

    async def run():
        app = _Host()
        async with app.run_test(size=(80, 24)) as pilot:
            panel = app.query_one(AssistantPanel)

            def _propose(text, on_progress, should_cancel):
                calls.append(text)
                on_progress(f"got {text}")
                return {
                    "op": "clarify",
                    "message": f"heard {text}",
                }

            panel.open_panel(propose=_propose, app_dir=tmp_path)
            await pilot.pause(0.05)
            inp = panel.query_one("#asst-input", Input)
            inp.value = "air products"
            await pilot.press("enter")
            await pilot.pause(0.25)
            assert calls == ["air products"]
            assert panel._last_utterance == "air products"
            reply = panel.query_one("#asst-reply", Static)
            assert "heard air products" in str(reply.render())

            await pilot.press("ctrl+r")
            await pilot.pause(0.25)
            assert calls == ["air products", "air products"]

    asyncio.run(run())


def test_llama_cli_invocation_is_captive(monkeypatch, tmp_path: Path):
    """llama-cli must not inherit the TUI tty or enter interactive chat."""
    import io

    from jstdata.investigation import local_llm

    model = tmp_path / "models" / "toy.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"gguf")
    cli = tmp_path / "bin" / "llama-cli"
    cli.parent.mkdir(parents=True)
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o755)

    captured: dict = {}
    payload = (
        'banner junk\n> what can you do?\n'
        '{"op":"clarify","message":"I can add a note."}\nExiting...\n'
    )

    class _FakeProc:
        def __init__(self):
            self.stdout = io.StringIO(payload)
            self.stderr = io.StringIO("")
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = kwargs
        return _FakeProc()

    monkeypatch.setattr(local_llm.subprocess, "Popen", fake_popen)
    monkeypatch.setenv("JST_ASSISTANT_MODEL", str(model))

    deltas: list[str] = []
    result = local_llm.complete_json_op(
        "what can you do?",
        context={"session_id": "s"},
        app_dir=tmp_path,
        auto_setup=False,
    )
    # Also exercise streaming deltas via stream_json_op
    stream_result = local_llm.stream_json_op(
        "what can you do?",
        context={"session_id": "s"},
        app_dir=tmp_path,
        on_delta=deltas.append,
    )
    assert captured["kwargs"]["stdin"] is local_llm.subprocess.DEVNULL
    assert captured["kwargs"]["stdout"] is local_llm.subprocess.PIPE
    assert captured["kwargs"]["stderr"] is local_llm.subprocess.PIPE
    assert captured["kwargs"].get("start_new_session") is True
    cmd = captured["cmd"]
    assert "-st" in cmd
    assert "--simple-io" in cmd
    assert "--reasoning" in cmd
    assert "off" in cmd
    assert result["op"] == "clarify"
    assert stream_result["op"] == "clarify"
    assert "".join(deltas).startswith("{")
    assert "note" in result["message"].lower() or "add" in result["message"].lower()


def test_strip_llama_noise_extracts_json():
    from jstdata.investigation.local_llm import _strip_llama_noise, validate_assistant_op

    raw = (
        "Loading model...\n"
        "> what can you do?\n"
        "[Start thinking]\nhmm\n[End thinking]\n"
        '{"op":"clarify","message":"ok"}\n'
        "Exiting...\n"
    )
    cleaned = _strip_llama_noise(raw)
    op = validate_assistant_op(cleaned)
    assert op["op"] == "clarify"
    assert op["message"] == "ok"


def test_colon_opens_assistant_bar_and_cycles_to_palette(tmp_path: Path):
    import asyncio

    from jstdata.investigation import resume_or_create_investigation
    from jstdata.investigation.assistant_screen import AssistantPanel
    from jstdata.investigation.command_palette import CommandPalette
    from jstdata.investigation.host import InvestigationHost
    from jstdata.onboarding import mark_prompted
    from textual.widgets import Input, Static

    class _Client:
        api_key = "k"

        def __getattr__(self, name):
            return lambda *args, **kwargs: []

    async def run():
        mark_prompted(tmp_path)
        resume_or_create_investigation(app_dir=tmp_path)
        app = InvestigationHost(_Client(), app_dir=tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.1)
            # ``:`` opens the footer assistant (not a modal).
            await pilot.press("colon")
            await pilot.pause(0.2)
            panel = app.screen.query_one("#assistant-panel", AssistantPanel)
            assert panel.is_open
            # Enter submits (Input.Submitted); no model → unavailable message.
            inp = panel.query_one("#asst-input", Input)
            inp.value = "hello without a local model"
            await pilot.press("enter")
            await pilot.pause(0.3)
            reply = panel.query_one("#asst-reply", Static)
            assert str(reply.render()).strip() != ""
            assert inp.value == ""
            # ``:`` cycles to the command palette.
            await pilot.press("colon")
            await pilot.pause(0.3)
            assert isinstance(app.screen, CommandPalette)
            # ``:`` with empty input cycles back to assistant.
            await pilot.press("colon")
            await pilot.pause(0.3)
            assert not isinstance(app.screen, CommandPalette)
            panel = app.screen.query_one("#assistant-panel", AssistantPanel)
            assert panel.is_open
            await pilot.press("escape")
            await pilot.pause(0.2)
            assert not panel.is_open

    asyncio.run(run())


def test_reply_stream_filter_emits_json_only():
    from jstdata.investigation.local_llm import _ReplyStreamFilter

    gate = _ReplyStreamFilter()
    banner = "Loading model...\n\n> what?\n"
    assert gate.feed(banner) == ""
    assert gate.feed('{"op":') == '{"op":'
    assert gate.feed('"clarify","message":"x"}') == '"clarify","message":"x"}'
    assert gate.feed("\n[ Prompt: 1 t/s ]\nExiting...\n") == ""
    assert "{" in gate.raw and "Exiting" in gate.raw


def test_validate_query_and_release_propose():
    from jstdata.investigation.local_llm import validate_assistant_op

    q = validate_assistant_op(
        {
            "op": "query.propose",
            "title": "Pakistan",
            "metric": ["gdp", "inflation-cpi"],
            "entity": ["pakistan"],
            "labels": {"gdp": "GDP", "pakistan": "Pakistan"},
        }
    )
    assert q["op"] == "query.propose"
    assert q["metric"] == ["gdp", "inflation-cpi"]
    assert q["entity"] == ["pakistan"]

    r = validate_assistant_op(
        {"op": "release.propose", "release_id": "rel-1", "label": "NVIDIA 10-K"}
    )
    assert r["op"] == "release.propose"
    assert r["release_id"] == "rel-1"


def test_heuristic_plan_query_vs_release():
    from jstdata.investigation.assistant_propose import (
        _heuristic_plan,
        format_proposal,
    )

    q = _heuristic_plan("I wanna get a rundown on the state of pakistan right now")
    assert q["kind"] == "query"
    assert "pakistan" in q["entity_query"]
    assert q["metric_queries"]

    rel = _heuristic_plan("I want to see the latest nvidia filing")
    assert rel["kind"] == "release"
    assert "nvidia" in rel["release_query"]

    # Stock-price asks stay on the query path (not global YFinance releases).
    price = _heuristic_plan("air products stock price")
    assert price["kind"] == "query"
    assert "air" in price["entity_query"] and "products" in price["entity_query"]
    assert any("price" in m for m in price["metric_queries"])

    text = format_proposal(
        {
            "op": "query.propose",
            "title": "Pakistan",
            "metric": ["gdp"],
            "entity": ["pakistan"],
            "labels": {"gdp": "GDP", "pakistan": "Pakistan"},
        }
    )
    assert "Propose query" in text
    assert "Enter accept" in text


def test_assistant_entity_rank_prefers_air_products_over_ticker_air():
    from jstdata.investigation.assistant_propose import _pick_best_entity

    picked = _pick_best_entity(
        "air products",
        [
            ("ticker:AIR", "AIR"),
            ("cik:2969", "Air Products & Chemicals, Inc."),
            ("cik:1009891", "AIR INDUSTRIES GROUP"),
        ],
    )
    assert picked is not None
    assert picked[0] == "cik:2969"


def test_assistant_release_search_ignores_yfinance_price_dumps():
    from datetime import date

    from jstdata.investigation import assistant_propose as ap
    from jstdata.models import Release

    class _Client:
        def list_releases(self, *a, **k):
            return [
                Release(
                    id="yf:2026-12-08",
                    label="YFinance Stock Prices 2026-12-08",
                    release_date=date(2026, 12, 8),
                    source="YFinance",
                ),
                Release(
                    id="0000002969-26-000050",
                    label="10-K — Air Products & Chemicals, Inc. (2026-11-19)",
                    release_date=date(2026, 11, 19),
                    source="10-K",
                ),
            ]

    # Soft "stock"/"price" tokens alone must not select the YFinance dump.
    hits = ap._search_releases(_Client(), "air products stock price")
    assert all(h[0] != "yf:2026-12-08" for h in hits)
    assert any("Air Products" in h[1] for h in hits)


def test_propose_from_utterance_uses_search_hits(monkeypatch, tmp_path: Path):
    from jstdata.investigation import assistant_propose as ap
    from jstdata.investigation.assistant_propose import propose_from_utterance

    class _Client:
        def list_releases(self, *a, **k):
            return []

    progress: list[str] = []

    monkeypatch.setattr(
        ap,
        "_search_entities",
        lambda client, query, **kw: [("pakistan", "Pakistan")],
    )
    monkeypatch.setattr(
        ap,
        "_search_metrics",
        lambda client, query, **kw: [(f"m-{query}", query.title())],
    )
    monkeypatch.setattr(ap, "model_available", lambda **kw: False)
    monkeypatch.setattr(ap, "resolve_llama_cli", lambda **kw: None)

    op = propose_from_utterance(
        "rundown on pakistan",
        client=_Client(),
        app_dir=tmp_path,
        on_progress=progress.append,
    )
    assert op["op"] == "query.propose"
    assert op["entity"] == ["pakistan"]
    assert op["metric"]
    assert any("Searching entities" in p for p in progress)
    assert any("Searching metrics" in p for p in progress)


def test_preview_session_sections_html(tmp_path: Path):
    inv = create_investigation(
        "preview-demo",
        title="Preview Demo",
        app_dir=tmp_path,
        activate=True,
        open_tui=False,
    )
    query = add_query(
        inv,
        name="GDP · USA",
        metric=["gdp"],
        entity=["usa"],
        app_dir=tmp_path,
        persist=True,
    )
    session = load_session("preview-demo", app_dir=tmp_path)
    session.apply_investigation(inv)
    cfg = session.ensure_analytical_config(
        kind="cross_section", query_id=query.id
    )
    session.notes["n-1"] = Note(
        id="n-1",
        title="Observation",
        text="Pinned note body",
        analytical_config_id=cfg.id,
    )
    save_session(session, app_dir=tmp_path)

    html = session_sections_html("preview-demo", app_dir=tmp_path)
    assert "Preview Demo" in html
    assert "GDP · USA" in html
    assert cfg.id in html
    assert "pin:" in html
    assert "Pinned note body" in html
    assert "workspace is vestigial" in html
