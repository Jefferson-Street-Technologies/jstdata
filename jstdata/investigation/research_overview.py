"""The Session's curated Investigation, separate from private research."""

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Static

from ..actions.screen import BaseScreen
from .ui_primitives import ActionButton


class ResearchOverview(BaseScreen):
    DEFAULT_CSS = """
    #investigation-overview { height: 1fr; padding: 1 2; }
    #investigation-overview ActionButton { margin-top: 1; }
    #investigation-composition { margin-top: 1; color: $foreground-muted; }
    """
    FOOTER_CHROME = ("[bold]N[/] new query", "[bold]:[/] commands")

    def compose_body(self) -> ComposeResult:
        with VerticalScroll(id="investigation-overview"):
            yield Static("", id="investigation-composition")
            yield ActionButton("New query", action_id="new-query", shortcut="N")

    def on_mount(self) -> None:
        super().on_mount()
        self.refresh_live()

    def refresh_live(self) -> None:
        session = self.app._load_active_session()
        if session is None:
            return
        document = session.investigation
        lines = [f"[bold]{escape(document.title or 'Investigation')}[/]", ""]
        for i, block in enumerate(document.blocks, 1):
            if block.type == "note":
                note = session.notes.get(block.ref)
                title = note.title if note else None
                label = f"{title or 'Note'} · {block.ref}"
            elif block.type == "query":
                ref = block.ref or ""
                query = session.queries.get(int(ref)) if ref.isdecimal() else None
                label = (query.name if query else None) or f"Query {ref}"
            else:
                label = block.content or ""
            lines.append(f"{i:>2}  {escape(label)}")
        if not document.blocks:
            lines.extend((
                "Nothing selected for publication.",
                "Queries and Notes stay private until you add them here.",
                "",
                "Use the query rail to open a table, or Notes to reopen a saved view.",
                "In the palette: investigation add note n-1",
            ))
        self.query_one("#investigation-composition", Static).update("\n".join(lines))

    def on_action_button_pressed(self, event: ActionButton.Pressed) -> None:
        if event.action_id == "new-query":
            self.app.action_new_query()
