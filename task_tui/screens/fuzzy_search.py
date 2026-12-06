from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, ListItem, ListView, Static

from ..utils import format_task_label
from .list_keys import move_highlight


class FuzzySearchScreen(ModalScreen):
    """Fuzzy task search modal.

    Receives RawTasks from the caller — no subprocess call.
    Dismisses with the selected task UUID, or None on cancel.
    """

    def __init__(self, tasks: list[dict[str, Any]]) -> None:
        super().__init__()
        self.all_tasks = tasks

    def compose(self) -> ComposeResult:
        with Vertical(id="fuzzy_container"):
            yield Label("🔍 TASK SEARCH", id="fuzzy_header")
            yield Label(
                "Type to filter | [b]Enter[/b] to select | [b]Esc[/b] to cancel",
                id="fuzzy_help",
            )
            yield Input(placeholder="Search description or project...", id="fuzzy_input")
            yield ListView(id="fuzzy_list")

    async def on_mount(self) -> None:
        await self.update_list("")
        self.query_one("#fuzzy_input").focus()

    def on_key(self, event) -> None:
        if event.key == "escape":
            self.dismiss(None)
            event.stop()
            return
        if move_highlight(self, self.query_one("#fuzzy_list"), event.key):
            event.stop()

    async def on_input_changed(self, event: Input.Changed) -> None:
        await self.update_list(event.value.lower())

    async def update_list(self, search_term: str) -> None:
        lv = self.query_one("#fuzzy_list")
        items = []
        for t in self.all_tasks:
            desc = t.get("description", "")
            proj = t.get("project", "")
            if search_term in desc.lower() or search_term in proj.lower():
                item = ListItem(Static(format_task_label(t)))
                item.uuid = t.get("uuid")  # type: ignore[attr-defined]
                items.append(item)
        # Wait until the old rows are gone: before that, index 0 would point at
        # the old first row, and the new first row would never be drawn
        # highlighted (visible once a single match is left).
        await lv.clear()
        await lv.extend(items)
        if items:
            lv.index = 0

    def on_input_submitted(self, event: Input.Submitted) -> None:
        lv = self.query_one("#fuzzy_list")
        if lv.highlighted_child is not None:
            self.dismiss(lv.highlighted_child.uuid)  # type: ignore[attr-defined]

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        self.dismiss(event.item.uuid)  # type: ignore[attr-defined]
