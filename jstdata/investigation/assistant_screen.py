"""Universal native assistant stub (Milestone 6 thin — no local model yet)."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, Static


class AssistantModal(ModalScreen[None]):
    """Entry point for the native assistant before local inference ships."""

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("enter", "submit", "Submit", show=False),
    ]

    DEFAULT_CSS = """
    AssistantModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.45);
    }
    #assistant-box {
        width: 72;
        height: auto;
        max-height: 20;
        border: thick #4ade80;
        background: #111111;
        padding: 1 2;
    }
    #assistant-title {
        color: #4ade80;
        text-style: bold;
        margin-bottom: 1;
    }
    #assistant-status {
        color: #a3a3a3;
        margin-bottom: 1;
    }
    #assistant-input {
        background: #0a0a0a;
        border: tall #333;
        margin-bottom: 1;
    }
    #assistant-reply {
        color: #e0e0e0;
        height: auto;
        min-height: 3;
        margin-bottom: 1;
    }
    #assistant-hint { color: #666; }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="assistant-box"):
            yield Label("Assistant", id="assistant-title")
            yield Static(
                "Local inference is not connected yet. "
                "This entry point stays available without a model.",
                id="assistant-status",
            )
            yield Input(
                placeholder="Ask for a research operation…",
                id="assistant-input",
            )
            yield Static("", id="assistant-reply")
            yield Label("Enter submit · Esc close · :assistant", id="assistant-hint")

    def on_mount(self) -> None:
        self.query_one("#assistant-input", Input).focus()

    def action_close(self) -> None:
        self.dismiss(None)

    def action_submit(self) -> None:
        text = self.query_one("#assistant-input", Input).value.strip()
        reply = self.query_one("#assistant-reply", Static)
        if not text:
            reply.update("[dim]Type an instruction first.[/]")
            return
        reply.update(
            f"[dim]Heard:[/] {text}\n"
            "[yellow]Assistant not connected — local inference deferred.[/]\n"
            "[dim]Use :workspace, :search, Notes, or History u for now.[/]"
        )
        self.query_one("#assistant-input", Input).value = ""
