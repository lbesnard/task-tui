from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, ListItem, ListView, Static

from ..models.task import Report
from .list_keys import move_highlight

ALL_PENDING = "__all_pending__"


class ReportPickerScreen(ModalScreen):
    """Pick a Taskwarrior report to display.

    Dismisses with the chosen report name, ``ALL_PENDING`` for the plain
    pending list, or None on cancel.
    """

    def __init__(self, reports: list[Report], current: str | None) -> None:
        super().__init__()
        self.reports = reports
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical(id="fuzzy_container"):
            yield Label("📊 SWITCH REPORT", id="fuzzy_header")
            yield Label(
                "Type to filter | [b]Enter[/b] to select | [b]Esc[/b] to cancel",
                id="fuzzy_help",
            )
            yield Input(placeholder="Report name...", id="fuzzy_input")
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

    async def update_list(self, term: str) -> None:
        lv = self.query_one("#fuzzy_list")
        items = []
        entries = [(ALL_PENDING, "all pending", "every pending task")]
        entries += [(r.name, r.name, r.filter) for r in self.reports]
        for value, label, detail in entries:
            if term not in label.lower():
                continue
            marker = "●" if value == (self.current or ALL_PENDING) else " "
            item = ListItem(Static(f"{marker} {label:<14} [dim]{detail}[/dim]"))
            item.report_name = value  # type: ignore[attr-defined]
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
            self.dismiss(lv.highlighted_child.report_name)  # type: ignore[attr-defined]

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        self.dismiss(event.item.report_name)  # type: ignore[attr-defined]
