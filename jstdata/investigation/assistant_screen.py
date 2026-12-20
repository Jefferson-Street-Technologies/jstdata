"""Footer Research assistant — small bottom bar, not a ModalScreen.

Opened via ``:`` (cycles with the command palette) or Shift+A.
Natural language → visible catalog search → propose query/release → Enter accept.

Critical: never assign ``self._context`` — Textual MessagePump uses
``_context()`` as a context-manager factory.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Input, Label, Static

from ..debug_log import debug_exception, debug_log


class AssistantInput(Input):
    """Input that forwards ``:`` / Ctrl+R to the assistant panel."""

    def on_key(self, event: events.Key) -> None:
        if event.key == "colon":
            event.prevent_default()
            event.stop()
            cycle = getattr(self.app, "action_colon_cycle", None)
            if callable(cycle):
                cycle()
            return
        if event.key == "ctrl+r":
            event.prevent_default()
            event.stop()
            panel = self.parent
            retry = getattr(panel, "action_retry", None)
            if callable(retry):
                retry()
            return


class AssistantPanel(Vertical):
    """Collapsible footer assistant: input + streaming / propose reply."""

    DEFAULT_CSS = """
    AssistantPanel {
        display: none;
        height: auto;
        max-height: 14;
        width: 100%;
        background: #0c1210;
        border-top: solid #4ade80;
        padding: 0 1 1 1;
    }
    AssistantPanel.-open {
        display: block;
    }
    #asst-title-row {
        height: 1;
        margin-top: 1;
        margin-bottom: 0;
    }
    #asst-title {
        width: 1fr;
        color: #4ade80;
        text-style: bold;
        height: 1;
    }
    #asst-keys {
        width: auto;
        color: #888;
        height: 1;
    }
    #asst-reply {
        color: #c8c8c8;
        height: auto;
        max-height: 8;
        margin-bottom: 0;
    }
    #asst-input {
        margin: 0;
        background: #0a0a0a;
        border: tall #333;
    }
    #asst-input:focus {
        border: tall #4ade80;
    }
    """

    BINDINGS = [
        Binding("escape", "close", "Close", show=False, priority=True),
        Binding("colon", "cycle_palette", "Commands", show=False, priority=True),
        Binding("ctrl+r", "retry", "Retry", show=False, priority=True),
    ]

    class Closed(Message):
        """Panel dismissed (Esc)."""

    class CyclePalette(Message):
        """User pressed ``:`` — host should switch to the command palette."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(id="assistant-panel", **kwargs)
        # NOT self._context — reserved by Textual MessagePump.
        self._assistant_context: dict[str, Any] = {}
        self._dispatch: Optional[Callable[[dict[str, Any]], str]] = None
        self._propose: Optional[Callable[..., dict[str, Any]]] = None
        self._app_dir: Any = None
        self._busy = False
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._stream_buf = ""
        self._pending: Optional[dict[str, Any]] = None
        self._progress_lines: list[str] = []
        self._last_utterance: str = ""
        # Prior proposals rejected via Ctrl+R → fed back as ``not X``.
        self._rejected: list[dict[str, Any]] = []

    @property
    def is_open(self) -> bool:
        return self.has_class("-open")

    def compose(self) -> ComposeResult:
        with Horizontal(id="asst-title-row"):
            yield Label("Assistant", id="asst-title")
            yield Label(
                "Enter send/accept · Ctrl+R retry · : commands · Esc close",
                id="asst-keys",
            )
        yield Static("", id="asst-reply", markup=True)
        inp = AssistantInput(
            placeholder="Ask for a research rundown or filing…",
            id="asst-input",
        )
        inp.can_focus = False
        yield inp

    def open_panel(
        self,
        *,
        context: Optional[dict[str, Any]] = None,
        dispatch: Optional[Callable[[dict[str, Any]], str]] = None,
        propose: Optional[Callable[..., dict[str, Any]]] = None,
        app_dir: Optional[Any] = None,
    ) -> None:
        self._assistant_context = dict(context or {})
        self._dispatch = dispatch
        self._propose = propose
        self._app_dir = app_dir
        self._cancel.clear()
        self._pending = None
        self._rejected = []
        self.add_class("-open")
        try:
            status = self._status_line()
            self.query_one("#asst-reply", Static).update(status)
            inp = self.query_one("#asst-input", Input)
            inp.can_focus = True
            inp.focus()
        except Exception as exc:  # noqa: BLE001
            debug_exception(
                "AssistantPanel.open failed", exc, app_dir=self._app_dir
            )

    def close_panel(self, *, cancel_work: bool = True) -> None:
        if cancel_work:
            self._cancel.set()
            self._busy = False
        self._pending = None
        try:
            inp = self.query_one("#asst-input", Input)
            inp.value = ""
            inp.can_focus = False
            self.query_one("#asst-reply", Static).update("")
        except Exception:  # noqa: BLE001
            pass
        self.remove_class("-open")

    def action_close(self) -> None:
        self.close_panel()
        self.post_message(self.Closed())

    def action_cycle_palette(self) -> None:
        self.close_panel()
        self.post_message(self.CyclePalette())

    def action_retry(self) -> None:
        """Re-run the last ask, excluding the last proposal as ``not X``."""
        reply = self.query_one("#asst-reply", Static)
        if self._busy:
            reply.update("[yellow]Still working… Esc cancels.[/]")
            return
        text = (self._last_utterance or "").strip()
        if not text:
            # Fall back to whatever is currently typed.
            text = self.query_one("#asst-input", Input).value.strip()
        if not text:
            reply.update("[dim]Nothing to retry yet — send an ask first.[/]")
            return
        # Remember the pending/last proposal so the next run avoids it.
        rejected = self._pending
        if rejected is not None and rejected.get("op") in {
            "query.propose",
            "release.propose",
        }:
            self._rejected.append(dict(rejected))
            from .assistant_trace import AssistantTrace

            tr = AssistantTrace(
                app_dir=self._app_dir,
                utterance=text,
                source="retry",
            )
            tr.stage("retry_reject", rejected=rejected)
        # Put the ask back in the box so the user can see what is re-running.
        self.query_one("#asst-input", Input).value = text
        self._run_utterance(text, retry=True)

    def _status_line(self) -> str:
        try:
            from .local_llm import setup_status

            info = setup_status(app_dir=self._app_dir)
            if info.get("runtime_ready"):
                return (
                    "[dim]Ask for a rundown or filing — I'll search, "
                    "propose metrics×entities or a release, Enter accepts. "
                    "Ctrl+R retries and skips the last suggestion.[/]"
                )
            return (
                "[dim]Model not installed — paste JSON ops still work. "
                "Run `jst assistant setup`.[/]"
            )
        except Exception:  # noqa: BLE001
            return "[dim]Assistant[/]"

    @on(Input.Submitted, "#asst-input")
    def _on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.action_submit()

    def action_submit(self) -> None:
        text = self.query_one("#asst-input", Input).value.strip()
        reply = self.query_one("#asst-reply", Static)

        # Accept pending proposal with empty Enter / yes.
        if self._pending is not None and (
            not text or text.lower() in {"y", "yes", "ok", "accept"}
        ):
            self.query_one("#asst-input", Input).value = ""
            self._accept_pending()
            return

        if not text:
            if self._pending is not None:
                reply.update(
                    "[dim]Enter accept · Ctrl+R retry · type to revise · Esc dismiss[/]"
                )
            else:
                reply.update("[dim]Type an instruction first.[/]")
            return
        if self._busy:
            reply.update("[yellow]Still working… Esc cancels.[/]")
            return

        # Fresh typed ask — drop prior Ctrl+R exclusions.
        self._rejected = []
        self._run_utterance(text)

    def _run_utterance(self, text: str, *, retry: bool = False) -> None:
        """Execute one ask (fresh submit or Ctrl+R retry)."""
        reply = self.query_one("#asst-reply", Static)
        self._last_utterance = text

        # Explicit JSON still supported (ops / propose).
        if text.startswith("{"):
            from .local_llm import validate_assistant_op

            self.query_one("#asst-input", Input).value = ""
            self._pending = None
            self._finish_op(validate_assistant_op(text))
            return

        from ..ops.session_commands import parse_command
        from .local_llm import validate_assistant_op

        try:
            parsed = parse_command(text)
        except ValueError:
            parsed = None
        if text.casefold() in {"save view", "save this view", "save this comparison", "save view as note"}:
            parsed = ("save.view", {})
        elif text.casefold() in {"publish", "publish investigation"}:
            parsed = ("publish.preview", {})
        if parsed:
            name, inputs = parsed
            # A natural-language request may happen to start with a command;
            # only use exact syntax if it supplies a valid typed request.
            op = validate_assistant_op({"op": name, **inputs})
            if op.get("op") != "clarify":
                self.query_one("#asst-input", Input).value = ""
                self._pending = None
                self._finish_op(op)
                return

        # Natural language → propose pipeline (search + optional local model).
        if self._propose is None:
            self.query_one("#asst-input", Input).value = ""
            self._finish_op(
                {
                    "op": "unavailable",
                    "message": "Propose pipeline not wired on this host.",
                }
            )
            return

        reject = None
        if retry and self._rejected:
            from .assistant_propose import rejection_bundle

            reject = rejection_bundle(self._rejected)

        self._busy = True
        self._cancel.clear()
        self._pending = None
        self._progress_lines = []
        self.query_one("#asst-input", Input).value = ""
        if reject and reject.get("hints"):
            not_bits = "; ".join(f"not {h}" for h in reject["hints"])
            reply.update(f"[dim]Retrying ({not_bits})…[/]")
        else:
            reply.update("[dim]Starting…[/]")
        user_text = text
        reject_payload = reject

        def _work() -> None:
            debug_log("AssistantPanel.propose start", app_dir=self._app_dir)
            try:
                assert self._propose is not None
                op = self._propose(
                    user_text,
                    lambda msg: self.app.call_from_thread(self._on_progress, msg),
                    lambda: self._cancel.is_set(),
                    reject_payload,
                )
            except TypeError:
                # Older host callbacks that only take (text, progress, cancel).
                try:
                    assert self._propose is not None
                    op = self._propose(
                        user_text,
                        lambda msg: self.app.call_from_thread(
                            self._on_progress, msg
                        ),
                        lambda: self._cancel.is_set(),
                    )
                except Exception as exc:  # noqa: BLE001
                    debug_exception(
                        "AssistantPanel.propose failed",
                        exc,
                        app_dir=self._app_dir,
                    )
                    self.app.call_from_thread(self._on_fail, str(exc))
                    return
            except Exception as exc:  # noqa: BLE001
                debug_exception(
                    "AssistantPanel.propose failed",
                    exc,
                    app_dir=self._app_dir,
                )
                self.app.call_from_thread(self._on_fail, str(exc))
                return
            if self._cancel.is_set():
                self.app.call_from_thread(self._on_cancelled)
                return
            debug_log(
                "AssistantPanel.propose done",
                app_dir=self._app_dir,
                op=op.get("op") if isinstance(op, dict) else type(op),
            )
            self.app.call_from_thread(self._on_op, op)

        self._thread = threading.Thread(
            target=_work, name="jst-assistant", daemon=True
        )
        self._thread.start()

    def _on_progress(self, message: str) -> None:
        if not self.is_mounted or not self.is_open or self._cancel.is_set():
            return
        self._progress_lines.append(message)
        # Keep a short trailing log so the footer stays readable.
        tail = self._progress_lines[-6:]
        body = "\n".join(f"[dim]→ {line}[/]" for line in tail)
        self.query_one("#asst-reply", Static).update(body)

    def _on_cancelled(self) -> None:
        self._busy = False
        if not self.is_mounted or not self.is_open:
            return
        self.query_one("#asst-reply", Static).update("[dim]Cancelled.[/]")

    def _on_fail(self, message: str) -> None:
        self._busy = False
        if not self.is_mounted or not self.is_open:
            return
        self.query_one("#asst-reply", Static).update(f"[red]{message}[/]")

    def _on_op(self, op: dict[str, Any]) -> None:
        self._busy = False
        if not self.is_mounted or not self.is_open:
            return
        self._finish_op(op)

    def _accept_pending(self) -> None:
        from .assistant_trace import AssistantTrace

        op = self._pending
        self._pending = None
        self._rejected = []
        if op is None:
            return
        trace = AssistantTrace(
            app_dir=self._app_dir,
            utterance=self._last_utterance,
            source="accept",
        )
        trace.stage("accept_begin", op=op.get("op"), payload=op)
        if self._dispatch is None:
            trace.stage("accept_fail", reason="no_dispatch")
            self.query_one("#asst-reply", Static).update(
                f"[dim]No dispatch:[/] {op}"
            )
            return
        try:
            message = self._dispatch(op)
        except Exception as exc:  # noqa: BLE001
            debug_exception(
                "AssistantPanel.accept failed",
                exc,
                app_dir=self._app_dir,
            )
            trace.stage("accept_fail", error=str(exc))
            self.query_one("#asst-reply", Static).update(f"[red]{exc}[/]")
            return
        trace.stage("accept_ok", message=str(message)[:200])
        trace.finish({"op": op.get("op"), "message": message})
        safe = str(message).replace("[", "\\[")
        self.query_one("#asst-reply", Static).update(
            f"[green]{safe}[/]\n[dim]op={op.get('op')}[/]"
        )

    def _finish_op(self, op: dict[str, Any]) -> None:
        reply = self.query_one("#asst-reply", Static)
        kind = op.get("op")
        if kind in ("clarify", "unavailable"):
            msg = str(op.get("message", kind)).replace("[", "\\[")
            reply.update(f"[yellow]{msg}[/]")
            return
        from ..ops.session_commands import COMMANDS

        proposal = kind in {"query.propose", "release.propose"}
        if proposal or kind == "save.view" or (kind in COMMANDS and COMMANDS[kind].writes):
            from rich.markup import escape
            from .assistant_propose import format_proposal

            self._pending = op
            if proposal:
                reply.update(format_proposal(op))
            else:
                fields = " · ".join(f"{key}={value}" for key, value in op.items() if key != "op")
                reply.update(f"{escape(str(kind))} {escape(fields)}\n[dim]Enter accept · Esc cancel[/]")
            # Focus the input so Enter reaches accept (not TableScreen drill).
            try:
                inp = self.query_one("#asst-input", Input)
                inp.focus()
            except Exception:  # noqa: BLE001
                pass
            return
        # Immediate ops (legacy JSON path).
        if self._dispatch is None:
            reply.update(f"[dim]Validated op:[/] {op}")
            return
        try:
            message = self._dispatch(op)
        except Exception as exc:  # noqa: BLE001
            debug_exception(
                "AssistantPanel.dispatch failed",
                exc,
                app_dir=self._app_dir,
            )
            reply.update(f"[red]{exc}[/]")
            return
        safe = str(message).replace("[", "\\[")
        reply.update(f"[green]{safe}[/]\n[dim]op={kind}[/]")


# Back-compat aliases (tests / older imports).
AssistantModal = AssistantPanel
AssistantOverlay = AssistantPanel
