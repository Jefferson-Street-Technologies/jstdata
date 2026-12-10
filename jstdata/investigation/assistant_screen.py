"""Footer Research assistant — small bottom bar, not a ModalScreen.

Opened via ``:`` (cycles with the command palette) or Shift+A.
Streams llama.cpp tokens into the reply strip; Esc closes / cancels.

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
    """Input that forwards ``:`` to the host colon-cycle (palette)."""

    def on_key(self, event: events.Key) -> None:
        if event.key == "colon":
            event.prevent_default()
            event.stop()
            cycle = getattr(self.app, "action_colon_cycle", None)
            if callable(cycle):
                cycle()
            return


class AssistantPanel(Vertical):
    """Collapsible footer assistant: input + streaming reply."""

    DEFAULT_CSS = """
    AssistantPanel {
        display: none;
        height: auto;
        max-height: 12;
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
        max-height: 5;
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
        self._app_dir: Any = None
        self._busy = False
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._stream_buf = ""

    @property
    def is_open(self) -> bool:
        return self.has_class("-open")

    def compose(self) -> ComposeResult:
        with Horizontal(id="asst-title-row"):
            yield Label("Assistant", id="asst-title")
            yield Label(
                "Enter send · : commands · Esc close",
                id="asst-keys",
            )
        yield Static("", id="asst-reply", markup=True)
        inp = AssistantInput(
            placeholder="Ask for a research operation…",
            id="asst-input",
        )
        inp.can_focus = False
        yield inp

    def open_panel(
        self,
        *,
        context: Optional[dict[str, Any]] = None,
        dispatch: Optional[Callable[[dict[str, Any]], str]] = None,
        app_dir: Optional[Any] = None,
    ) -> None:
        self._assistant_context = dict(context or {})
        self._dispatch = dispatch
        self._app_dir = app_dir
        self._cancel.clear()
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

    def _status_line(self) -> str:
        try:
            from .local_llm import setup_status

            info = setup_status(app_dir=self._app_dir)
            if info.get("runtime_ready"):
                return (
                    "[dim]Qwen ready — add-to-query / open-table / note "
                    "(or paste JSON).[/]"
                )
            return (
                "[dim]Model not installed — JSON ops still work. "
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
        if not text:
            reply.update("[dim]Type an instruction first.[/]")
            return
        if self._busy:
            reply.update("[yellow]Still working… Esc cancels.[/]")
            return

        if text.startswith("{"):
            from .local_llm import validate_assistant_op

            self.query_one("#asst-input", Input).value = ""
            self._finish_op(validate_assistant_op(text))
            return

        from .local_llm import model_available, resolve_llama_cli

        ready = model_available(app_dir=self._app_dir) and (
            resolve_llama_cli(app_dir=self._app_dir) is not None
        )
        if not ready:
            self.query_one("#asst-input", Input).value = ""
            self._finish_op(
                {
                    "op": "unavailable",
                    "message": (
                        "Local model not ready. Run `jst assistant setup`, "
                        'or paste JSON like {"op":"note.add","text":"…"}.'
                    ),
                }
            )
            return

        self._busy = True
        self._cancel.clear()
        self._stream_buf = ""
        self.query_one("#asst-input", Input).value = ""
        reply.update("[dim]…[/]")

        user_text = text

        def _work() -> None:
            debug_log("AssistantPanel.stream start", app_dir=self._app_dir)
            try:
                from .local_llm import stream_json_op

                op = stream_json_op(
                    user_text,
                    context=self._assistant_context,
                    app_dir=self._app_dir,
                    auto_setup=False,
                    on_delta=lambda chunk: self.app.call_from_thread(
                        self._on_delta, chunk
                    ),
                    should_cancel=lambda: self._cancel.is_set(),
                )
            except Exception as exc:  # noqa: BLE001
                debug_exception(
                    "AssistantPanel.stream failed",
                    exc,
                    app_dir=self._app_dir,
                )
                self.app.call_from_thread(self._on_fail, str(exc))
                return
            if self._cancel.is_set():
                self.app.call_from_thread(self._on_cancelled)
                return
            debug_log(
                "AssistantPanel.stream done",
                app_dir=self._app_dir,
                op=op.get("op") if isinstance(op, dict) else type(op),
            )
            self.app.call_from_thread(self._on_op, op)

        self._thread = threading.Thread(
            target=_work, name="jst-assistant", daemon=True
        )
        self._thread.start()

    def _on_delta(self, chunk: str) -> None:
        if not self.is_mounted or not self.is_open or self._cancel.is_set():
            return
        self._stream_buf += chunk
        # Show a compact trailing window so the footer stays small.
        shown = self._stream_buf[-400:]
        safe = shown.replace("[", "\\[")
        self.query_one("#asst-reply", Static).update(f"[dim]{safe}[/]")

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

    def _finish_op(self, op: dict[str, Any]) -> None:
        reply = self.query_one("#asst-reply", Static)
        kind = op.get("op")
        if kind in ("clarify", "unavailable"):
            msg = str(op.get("message", kind)).replace("[", "\\[")
            reply.update(f"[yellow]{msg}[/]")
            return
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
