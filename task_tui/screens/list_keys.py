"""Keys shared by the pickers: move the highlight in a list.

The arrows and Ctrl+N / Ctrl+P move from the search field as well as from
the list, so a search can be narrowed and picked without leaving the field.
``j`` / ``k`` move only when the list has focus; in the search field they
are typed.
"""

from __future__ import annotations

from textual.screen import Screen
from textual.widgets import Input, ListView

DOWN_KEYS = ("down", "ctrl+n")
UP_KEYS = ("up", "ctrl+p")


def move_highlight(screen: Screen, list_view: ListView, key: str) -> bool:
    """Move the highlight of ``list_view`` for ``key``; True if it was a move key."""
    in_field = isinstance(screen.focused, Input)
    if key in DOWN_KEYS or (key == "j" and not in_field):
        list_view.action_cursor_down()
        return True
    if key in UP_KEYS or (key == "k" and not in_field):
        list_view.action_cursor_up()
        return True
    return False
