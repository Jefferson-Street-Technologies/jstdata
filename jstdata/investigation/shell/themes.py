"""JST's dark and light Textual palettes."""

from textual.app import App
from textual.theme import Theme

NOCTURNE_SAGE = Theme(
    name="nocturne-sage",
    dark=True,
    background="#121614",
    surface="#181c1a",
    panel="#1a201c",
    boost="#2a3a32",
    foreground="#a8b5ac",
    primary="#8aaf97",
    secondary="#8a9e90",
    accent="#9abda7",
    warning="#d8b381",
    error="#e5a69c",
    success="#98c3a9",
    variables={
        "border": "#6a8a74",
        "border-blurred": "#3a4a40",
        "surface-active": "#2a3a32",
        "block-cursor-background": "#2a3a32",
        "block-cursor-foreground": "#d0ddd4",
        "block-cursor-blurred-background": "#232e28",
    },
)

MOSS_PAPER = Theme(
    name="moss-paper",
    dark=False,
    background="#f3efe6",
    surface="#e8e2d4",
    panel="#faf7f0",
    boost="#ebe4d6",
    foreground="#1a221c",
    primary="#2d5a3d",
    secondary="#3d5a45",
    accent="#2d5a3d",
    warning="#78501c",
    error="#9b3330",
    success="#2d5a3d",
    variables={
        "border": "#2d5a3d",
        "border-blurred": "#b8b09e",
        "surface-active": "#dce5d8",
        "block-cursor-background": "#2d5a3d",
        "block-cursor-foreground": "#f3efe6",
        "block-cursor-blurred-background": "#dce5d8",
    },
)


def register_shell_themes(app: App) -> None:
    """Make both approved palettes selectable and start in Nocturne Sage."""
    app.register_theme(NOCTURNE_SAGE)
    app.register_theme(MOSS_PAPER)
    app.theme = NOCTURNE_SAGE.name
