"""Read-only modal for a historical action-log artifact (progressive disclosure)."""

from __future__ import annotations

import json

from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Footer, Static

from ..ops.event_present import format_event


class ArtifactModal(ModalScreen[None]):
    """Structured inspect: summary → sample rows → request details JSON."""

    BINDINGS = [
        Binding("escape", "close", "Close", show=True),
        Binding("q", "close", "Close", show=False),
    ]

    CSS = """
    ArtifactModal {
        align: center middle;
    }
    #artifact-panel {
        width: 90%;
        height: 80%;
        border: solid $border;
        background: $surface;
        padding: 1;
    }
    #artifact-title {
        text-style: bold;
        color: $foreground;
        padding-bottom: 0;
        height: auto;
    }
    #artifact-meta {
        color: $foreground-muted;
        height: auto;
        margin-bottom: 1;
    }
    #artifact-summary {
        color: $foreground;
        height: auto;
        margin-bottom: 1;
    }
    #artifact-preview {
        color: $foreground;
        height: auto;
        margin-bottom: 1;
        background: $background;
        padding: 0 1;
    }
    #artifact-details-kicker {
        color: $accent;
        text-style: bold;
        height: 1;
        margin-top: 1;
    }
    #artifact-body {
        color: $foreground-muted;
        height: auto;
    }
    """

    def __init__(self, event: dict) -> None:
        super().__init__()
        self.event = event

    def compose(self) -> ComposeResult:
        with Vertical(id="artifact-panel"):
            yield Static("Inspect", id="artifact-title", markup=True)
            yield Static("", id="artifact-meta", markup=True)
            with VerticalScroll():
                yield Static("", id="artifact-summary", markup=True)
                yield Static("", id="artifact-preview", markup=True)
                yield Static(
                    "Request details",
                    id="artifact-details-kicker",
                    markup=False,
                )
                yield Static("", id="artifact-body", markup=False)
            yield Footer()

    def on_mount(self) -> None:
        art = self.event.get("artifact")
        artifact_data = art.get("data") if isinstance(art, dict) else None
        presented = format_event(self.event, artifact_data=artifact_data)
        self.query_one("#artifact-title", Static).update(
            escape(presented.title)
        )
        actor = presented.actor_label
        self.query_one("#artifact-meta", Static).update(
            f"[dim]{escape(presented.when)}[/] · "
            f"[bold]{escape(actor)}[/] · "
            f"[dim]{escape(presented.operation)} · {escape(presented.event_id)}[/]"
        )

        summary_bits = list(presented.secondary_lines)
        if presented.stats_line:
            summary_bits.append(presented.stats_line)
        if presented.error:
            summary_bits.append(presented.error)
        summary = "\n".join(f"• {escape(line)}" for line in summary_bits) or (
            "[dim]No summary[/]"
        )
        self.query_one("#artifact-summary", Static).update(summary)

        if presented.preview_rows:
            rows = ["[bold]Sample observations[/]"]
            for row in presented.preview_rows:
                rows.append(
                    f"  {escape(row.label[:28]):<28}  "
                    f"{escape(row.period):<10}  {escape(row.value)}"
                )
            self.query_one("#artifact-preview", Static).update("\n".join(rows))
            self.query_one("#artifact-preview", Static).display = True
        else:
            self.query_one("#artifact-preview", Static).update("")
            self.query_one("#artifact-preview", Static).display = False

        details = {
            "event": presented.details,
            "artifact": artifact_data,
        }
        text = json.dumps(details, indent=2, default=str)
        if len(text) > 40_000:
            text = text[:40_000] + "\n… truncated …"
        self.query_one("#artifact-body", Static).update(text)

    def action_close(self) -> None:
        self.dismiss(None)
