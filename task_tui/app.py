from __future__ import annotations

import argparse
import importlib.metadata
import os
import subprocess
import sys
from copy import deepcopy
from typing import Any, Callable, Sequence, TypeVar

from rich.markup import escape
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import (
    DataTable,
    Footer,
    Header,
    Static,
)

from .config import DEFAULT_CONFIG, load_app_config
from .editing import (
    CUSTOM_RECUR,
    add_dependency,
    dependency_candidates,
    build_task_fields,
    annotation_lines,
    diff_annotations,
    resolve_recur,
    split_recur,
)
from .filters import FilterActionsMixin
from .models import (
    commands,
    list_reports,
    load_pending_tasks,
    sync_tasks,
)
from .screens import (
    ALL_PENDING,
    AnnotateScreen,
    DenotateScreen,
    ConfirmScreen,
    ReportPickerScreen,
    DependencyListScreen,
    ErrorModalScreen,
    FuzzySearchScreen,
    InfoViewScreen,
    QuickMenuScreen,
    RecurrenceScopeScreen,
)
from .columns import cell_text, column_widths, local_stamp, normalize_columns
from .state import AppState, default_sort_state, sort_state_from_report
from .utils import format_urgency, get_priority_color, get_project_color, is_waiting
from .widgets import TaskEditor

T = TypeVar("T")


def check_taskwarrior_installed() -> bool:
    try:
        subprocess.run(["task", "--version"], capture_output=True, check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


class TaskProApp(FilterActionsMixin, App):
    CSS = """
    #fuzzy_container { background: $surface; border: thick $primary; width: 70%; height: 70%; align: center middle; padding: 1; }
    #fuzzy_header { text-align: center; text-style: bold; color: $accent; }
    #fuzzy_help { text-align: center; color: $text-muted; margin-bottom: 1; }
    #fuzzy_list, #dep_list { height: 1fr; margin-top: 1; border: solid $accent; }
    /* The search keeps focus in its field, so show the pick as if the list had focus */
    #fuzzy_list > ListItem.-highlight {
        color: $block-cursor-foreground;
        background: $block-cursor-background;
        text-style: $block-cursor-text-style;
    }

    Screen { layout: vertical; }
    #workspace { height: 75%; layout: horizontal; }
    #list_panel { width: 60%; border: tall $accent; }

    #editor_panel { width: 40%; border: tall $primary; padding: 1; overflow-y: auto; }
    #editor_panel.view_mode { background: #002b36; border: tall #268bd2; }
    #editor_panel.edit_mode { background: #3b1010; border: tall #dc322f; }

    #mode_indicator { text-align: center; text-style: bold; margin-bottom: 1; }
    .metadata { color: #888888; text-style: bold; margin-top: 1; }
    Input, Select, TextArea { border: tall $primary; margin-bottom: 0; }

    #txt_notes { height: 6; }
    #context_bar { background: $accent; color: white; content-align: center middle; text-style: bold; display: none; height: 1; width: 100%; padding: 0 1; }
    .visible { display: block !important; }
    """

    KEY_BINDING_META = [
        ("global_search", "fuzzy_find", "Search", True),
        ("view_dependencies", "view_dependencies", "ViewDeps", True),
        ("undo", "undo", "Undo", True),
        ("toggle_selection", "toggle_selection", "Select", True),
        ("date_mode", "date_mode", "SetDate", True),
        ("prio_mode", "prio_mode", "SetPrio", True),
        ("wait_mode", "wait_mode", "Snooze", True),
        ("filter_mode", "filter_mode", "Filter", True),
        ("edit_mode", "edit_mode", "Modify/Edit", True),
        ("new_task", "new_task", "New", True),
        ("save_task", "save_task", "Save", True),
        ("toggle_start", "toggle_start", "Start/Stop", True),
        ("toggle_next", "toggle_next", "Pin/Unpin", True),
        ("mark_done", "mark_done", "Done", True),
        ("delete_task", "delete_task", "Delete", True),
        ("edit_external", "edit_external", "$EDITOR", True),
        ("annotate", "annotate", "Note", True),
        ("denotate", "denotate", "RmNote", False),
        ("refresh_tasks", "refresh_tasks", "Refresh", True),
        ("switch_report", "switch_report", "Report", True),
        ("sync", "sync", "Sync", True),
        ("info_views", "info_views", "Stats", True),
        ("cancel_edit", "cancel_edit", "Back", True),
        ("quit", "quit", "Quit", True),
        ("cursor_down", "cursor_down", "Down", False),
        ("cursor_up", "cursor_up", "Up", False),
        ("cursor_left", "cursor_left", "Left", False),
        ("cursor_right", "cursor_right", "Right", False),
        ("scroll_top", "scroll_top", "Top", False),
        ("scroll_bottom", "scroll_bottom", "Bottom", False),
    ]
    BINDINGS: list[Binding] = []

    is_dirty = False

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = config or deepcopy(DEFAULT_CONFIG)
        self.shortcuts = self.config.get("shortcuts", {})
        self.BINDINGS = self._build_bindings()
        super().__init__()
        self.state = AppState()
        self.state.set_columns(normalize_columns(self.config.get("ui", {}).get("columns")))
        self.is_modifying = False
        self.no_sync = False
        self._busy = False
        self._recurrence_setting: str | None = None  # read from taskrc on first use
        self._start_report = None  # ui.default_report once found; None is "all pending"

    # ------------------------------------------------------------------ #
    # State property shims (delegate to AppState for backward compat)
    # ------------------------------------------------------------------ #

    @property
    def raw_tasks(self) -> list[dict[str, Any]]:
        return self.state.raw_tasks

    @raw_tasks.setter
    def raw_tasks(self, value: list[dict[str, Any]]) -> None:
        self.state.raw_tasks = value

    @property
    def active_uuid(self) -> str | None:
        return self.state.active_uuid

    @active_uuid.setter
    def active_uuid(self, value: str | None) -> None:
        self.state.active_uuid = value

    @property
    def selected_uuids(self) -> set[str]:
        return self.state.selected_uuids

    @selected_uuids.setter
    def selected_uuids(self, value: set[str]) -> None:
        self.state.selected_uuids = value

    # ------------------------------------------------------------------ #
    # Bindings
    # ------------------------------------------------------------------ #

    def _build_bindings(self) -> list[Binding]:
        defaults = DEFAULT_CONFIG.get("shortcuts", {})
        return [
            Binding(
                self.shortcuts.get(sk, defaults.get(sk)),
                action,
                label,
                show=show,
            )
            for sk, action, label, show in self.KEY_BINDING_META
            if self.shortcuts.get(sk, defaults.get(sk))
        ]

    @staticmethod
    def _binding_keys(binding: Binding) -> set[str]:
        """The keys of a shortcut; several can be given separated by commas."""
        return {key.strip() for key in binding.key.split(",")}

    def _dependency_search_keys(self) -> list[str]:
        keys = self.shortcuts.get("dependency_search", ["/"])
        if isinstance(keys, str):
            return [keys]
        return list(keys) if isinstance(keys, list) else ["/"]

    def _is_dependency_search_key(self, key: str, character: str = "") -> bool:
        configured = {str(k).strip().lower() for k in self._dependency_search_keys()}
        candidates = {str(key).strip().lower()}
        if character:
            candidates.add(str(character).strip().lower())
        if key == "slash":
            candidates.add("/")
        return bool(candidates & configured)

    def _register_dynamic_bindings(self) -> None:
        for b in self.BINDINGS:
            self.bind(b.key, b.action, description=b.description, show=b.show)
        self.refresh_bindings()

    # ------------------------------------------------------------------ #
    # Compose & lifecycle
    # ------------------------------------------------------------------ #

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("", id="context_bar")
        with Horizontal(id="workspace"):
            yield DataTable(id="list_panel", cursor_type="row")
            yield TaskEditor(id="editor_panel", classes="view_mode")
        yield Static("DEBUG LOG", id="debug_panel")
        yield Footer()

    def on_mount(self) -> None:
        self._register_dynamic_bindings()
        self._sync_recur_widgets()
        if not self.config.get("ui", {}).get("show_debug_panel", True):
            self.query_one("#debug_panel").display = False
        self._init_report()
        self.refresh_tasks()

    def _init_report(self) -> None:
        """Select the configured ``ui.default_report`` if it exists."""
        name = self.config.get("ui", {}).get("default_report")
        if not name:
            self._update_subtitle()
            return
        report = next((r for r in list_reports() if r.name == name), None)
        if report is None:
            self.notify(f"Unknown report '{name}' in config", severity="warning")
        else:
            self._start_report = report
            self._select_report(report, reload=False)
        self._update_subtitle()

    def _update_subtitle(self) -> None:
        report = self.state.report
        self.sub_title = f"Report: {report.name}" if report else "All pending"

    def _select_report(self, report, reload: bool = True) -> None:
        self.state.report = report
        self.state.clear_filters()
        # Every switch settles the order: the report's own, or the default for
        # the plain pending list and for reports sorted by something that is
        # not displayed. Otherwise the previous report's sort lingers.
        report_sort = sort_state_from_report(report.sort, self.state.columns) if report else None
        self.state.sort_state = report_sort or default_sort_state(self.state.columns)
        self._update_subtitle()
        if reload:
            self.refresh_tasks()

    def on_unmount(self) -> None:
        os.system("clear")
        if self.no_sync:
            print("✓ Task-TUI closed (sync skipped).")
            return
        print("Finalizing... Syncing with Taskwarrior server.")
        if sync_tasks():
            print("✅ Sync Done!")
        else:
            print("⚠️ Sync timed out or failed. Your changes are saved locally.")

    # ------------------------------------------------------------------ #
    # Key handling
    # ------------------------------------------------------------------ #

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # In a picker Ctrl+P moves the highlight up (paired with Ctrl+N); Textual's
        # command palette, bound to Ctrl+P at app level, would open over it.
        if action == "command_palette" and isinstance(
            self.screen, (FuzzySearchScreen, ReportPickerScreen, DependencyListScreen)
        ):
            return False
        return super().check_action(action, parameters)

    def on_key(self, event) -> None:
        focused_id = getattr(getattr(self, "focused", None), "id", None)
        if (
            self.is_modifying
            and focused_id == "inp_dep"
            and self._is_dependency_search_key(event.key, event.character or "")
        ):
            self.action_fuzzy_find_dep()
            event.stop()
            return

        if not self.is_modifying and len(event.character or "") == 1:
            pressed = {event.key, event.character or ""}
            matched = next(
                (b for b in self.BINDINGS if pressed & self._binding_keys(b)),
                None,
            )
            if matched is None:
                self.notify("Press [b]i[/b] to enter Edit Mode", severity="warning")
                event.stop()
                return
            if event.key not in self._binding_keys(matched):
                action_method = getattr(self, f"action_{matched.action}", None)
                if action_method:
                    action_method()
                event.stop()
                return

        if event.key == "S":
            self.action_save_task()
            event.stop()

    # ------------------------------------------------------------------ #
    # App actions
    # ------------------------------------------------------------------ #

    def action_quit(self) -> None:
        if self.is_dirty:
            self.notify(
                "⚠️ UNSAVED CHANGES! Save with x or discard with Ctrl+Z before quitting.",
                severity="error",
            )
        else:
            self.exit()

    def action_refresh_tasks(self) -> None:
        self.refresh_tasks()

    def action_switch_report(self) -> None:
        def done(reports) -> None:
            if not reports:
                self.notify("No reports found in Taskwarrior config", severity="warning")
                return
            current = self.state.report.name if self.state.report else None

            def handle(choice: str | None) -> None:
                if choice is None:
                    return
                if choice == ALL_PENDING:
                    self._select_report(None)
                else:
                    self._select_report(next(r for r in reports if r.name == choice))

            self.push_screen(ReportPickerScreen(reports, current), handle)

        self._run_blocking(list_reports, done)

    def action_info_views(self) -> None:
        width = max(60, min(self.size.width - 12, 160))
        self.push_screen(InfoViewScreen(width=width))

    def action_sync(self) -> None:
        if self.is_dirty:
            self.notify("Save or discard your edits before syncing", severity="warning")
            return
        self.notify("Syncing…")

        def job() -> bool:
            return sync_tasks(timeout=30, capture=True)

        def done(ok: bool) -> None:
            if ok:
                self.refresh_tasks()
                self.notify("Sync done")
            else:
                self.notify(
                    "Sync failed or timed out. Is a sync server configured? "
                    "Your changes are saved locally.",
                    severity="error",
                )

        self._run_blocking(job, done)

    def action_undo(self) -> None:
        def job() -> tuple[bool, Exception | None]:
            try:
                return commands.undo_last_action(), None
            except Exception as e:
                return False, e

        def done(outcome: tuple[bool, Exception | None]) -> None:
            undone, error = outcome
            if error is not None:
                self.notify(f"Undo failed: {error}", severity="error")
            elif undone:
                self.refresh_tasks()
                self.notify("Last action undone")
            else:
                self.notify("No action to undo", severity="warning")

        self._run_blocking(job, done)

    # ------------------------------------------------------------------ #
    # Cursor actions
    # ------------------------------------------------------------------ #

    def action_cursor_down(self) -> None:
        self.query_one(DataTable).action_cursor_down()

    def action_cursor_up(self) -> None:
        self.query_one(DataTable).action_cursor_up()

    def action_cursor_left(self) -> None:
        self.query_one(DataTable).action_cursor_left()

    def action_cursor_right(self) -> None:
        self.query_one(DataTable).action_cursor_right()

    def action_scroll_top(self) -> None:
        table = self.query_one(DataTable)
        table.scroll_home()
        table.move_cursor(row=0)

    def action_scroll_bottom(self) -> None:
        table = self.query_one(DataTable)
        if table.row_count == 0:
            return
        table.scroll_end()
        table.move_cursor(row=table.row_count - 1)

    # ------------------------------------------------------------------ #
    # Task actions
    # ------------------------------------------------------------------ #

    def action_view_dependencies(self) -> None:
        uuid = self.state.active_uuid
        if not uuid or uuid == "NEW":
            return
        task = self.state.get_task_by_uuid(uuid)
        if task and "depends" in task:
            def on_jump(uuid: str | None) -> None:
                if uuid:
                    self._move_cursor_to_uuid(uuid)

            self.push_screen(
                DependencyListScreen(task["depends"], self.state.raw_tasks), on_jump
            )

    def action_new_task(self) -> None:
        self.set_modify_mode(True)
        self.state.active_uuid = "NEW"
        for field in ["#inp_desc", "#inp_proj", "#inp_due", "#inp_wait", "#inp_until", "#inp_dep", "#inp_tags"]:
            self.query_one(field).value = ""
        self._set_recur_widgets("")
        self.query_one("#uuid_display").update("NEW TASK")
        self._set_notes("")
        self.query_one("#inp_desc").focus()

    def action_toggle_start(self) -> None:
        uuid = self.state.active_uuid
        if not uuid or uuid == "NEW":
            return
        task = self.state.get_task_by_uuid(uuid)
        if task:
            stopping = bool(task.get("start"))
            verb = "stop" if stopping else "start"

            def job() -> bool:
                try:
                    commands.start_or_stop(uuid, stop=stopping)
                    return True
                except commands.TASK_FAILURES:
                    return False

            def done(ok: bool) -> None:
                if ok:
                    self.refresh_tasks()
                    self.notify("Task stopped" if stopping else "Task started")
                else:
                    self.notify(f"Failed to {verb} task", severity="error")

            self._run_blocking(job, done)

    def action_toggle_next(self) -> None:
        """Pin to the top: add the +next tag (a big urgency boost), or remove it.

        If every target already has the tag it is removed, otherwise it is
        added to all of them.
        """
        targets = self._target_uuids()
        if not targets:
            return
        tasks = [self.state.get_task_by_uuid(uid) or {} for uid in targets]
        unpin = all("next" in (t.get("tags") or []) for t in tasks)
        modification = "-next" if unpin else "+next"

        def done(failed: list[str]) -> None:
            self.refresh_tasks()
            if failed:
                self.notify(f"Failed to update {len(failed)} task(s)", severity="warning")
            else:
                self.notify("Unpinned" if unpin else "Pinned to top (+next)")

        def run(rc_overrides: Sequence[str]) -> None:
            def job() -> list[str]:
                failed = []
                for uid in targets:
                    try:
                        commands.modify_task(uid, modification, rc_overrides)
                    except commands.TASK_FAILURES:
                        failed.append(uid)
                return failed

            self._run_blocking(job, done)

        self._with_recurrence_scope(targets, run)

    def action_mark_done(self) -> None:
        targets = self._target_uuids()
        if not targets:
            return

        def job() -> list[str]:
            failed = []
            for uid in targets:
                try:
                    commands.mark_done(uid)
                except commands.TASK_FAILURES:
                    failed.append(uid)
            return failed

        def done(failed: list[str]) -> None:
            self.state.selected_uuids.clear()
            self.refresh_tasks()
            if failed:
                self.notify(
                    f"Completed {len(targets) - len(failed)}/{len(targets)} tasks",
                    severity="warning",
                )
            else:
                self.notify(f"Completed {len(targets)} task(s)!")

        self._run_blocking(job, done)

    def action_delete_task(self) -> None:
        targets = self._target_uuids()
        if not targets:
            return
        names = [
            (self.state.get_task_by_uuid(uid) or {}).get("description", uid)
            for uid in targets
        ]
        shown = "\n".join(f"• {n}" for n in names[:8])
        if len(names) > 8:
            shown += f"\n… and {len(names) - 8} more"

        def done(failed: list[str]) -> None:
            self.state.selected_uuids.clear()
            self.refresh_tasks()
            if failed:
                self.notify(
                    f"Deleted {len(targets) - len(failed)}/{len(targets)} tasks",
                    severity="warning",
                )
            else:
                self.notify(f"Deleted {len(targets)} task(s) (press u to undo)")

        def run(rc_overrides: Sequence[str]) -> None:
            def job() -> list[str]:
                failed = []
                for uid in targets:
                    try:
                        commands.delete_task(uid, rc_overrides)
                    except commands.TASK_FAILURES:
                        failed.append(uid)
                return failed

            self._run_blocking(job, done)

        def confirmed(yes: bool | None) -> None:
            if yes:
                self._with_recurrence_scope(targets, run, deleting=True)

        self.push_screen(
            ConfirmScreen(f"🗑  DELETE {len(targets)} TASK(S)?", shown), confirmed
        )

    def action_edit_external(self) -> None:
        """Open the active task in $EDITOR via ``task edit``, then reload."""
        uuid = self.state.active_uuid
        if not uuid or uuid == "NEW":
            return
        editor = self.config.get("ui", {}).get("editor") or None
        try:
            with self.suspend():
                code = commands.edit_in_editor(uuid, editor)
        except Exception as e:  # e.g. SuspendNotSupported on non-terminal drivers
            self.notify(f"Cannot open editor here: {e}", severity="error")
            return
        self.refresh_tasks()
        if code != 0:
            self.notify("Editor exited with an error; task may be unchanged", severity="warning")

    def action_annotate(self) -> None:
        uuid = self.state.active_uuid
        if not uuid or uuid == "NEW":
            return

        def on_text(text: str | None) -> None:
            if text:
                self._with_recurrence_scope(
                    [uuid],
                    lambda rc_overrides: self._annotation_job(
                        lambda: commands.annotate_task(uuid, text, rc_overrides), "Note added"
                    ),
                    templates=False,
                )

        self.push_screen(AnnotateScreen(), on_text)

    def action_denotate(self) -> None:
        uuid = self.state.active_uuid
        task = self.state.get_task_by_uuid(uuid) if uuid and uuid != "NEW" else None
        notes = (task or {}).get("annotations") or []
        if not notes:
            self.notify("This task has no notes", severity="warning")
            return

        def on_pick(text: str | None) -> None:
            if text is not None:
                self._annotation_job(lambda: commands.denotate_task(uuid, text), "Note removed")

        self.push_screen(DenotateScreen(notes), on_pick)

    def _annotation_job(self, call: Callable[[], None], success: str) -> None:
        def job() -> bool:
            try:
                call()
                return True
            except commands.TASK_FAILURES:
                return False

        def done(ok: bool) -> None:
            if ok:
                self.refresh_tasks()
                self.notify(success)
            else:
                self.notify("Note update failed", severity="error")

        self._run_blocking(job, done)

    def action_toggle_selection(self) -> None:
        uuid = self.state.active_uuid
        if uuid and uuid != "NEW":
            if uuid in self.state.selected_uuids:
                self.state.selected_uuids.discard(uuid)
            else:
                self.state.selected_uuids.add(uuid)
            self.update_table_view()

    # ------------------------------------------------------------------ #
    # Fuzzy search
    # ------------------------------------------------------------------ #

    def action_fuzzy_find(self) -> None:
        def on_select(uuid: str | None) -> None:
            if uuid:
                self.load_task_by_uuid(uuid, focus=False)
                self._move_cursor_to_uuid(uuid)

        self.push_screen(FuzzySearchScreen(self.state.raw_tasks), on_select)

    def action_fuzzy_find_dep(self) -> None:
        def on_select(selected_uuid: str | None) -> None:
            if selected_uuid:
                dep_input = self.query_one("#inp_dep")
                dep_input.value = add_dependency(dep_input.value, selected_uuid)

        # Not the task itself, not the ones it already depends on.
        candidates = dependency_candidates(
            self.state.raw_tasks,
            self.query_one("#inp_dep").value,
            self.state.active_uuid,
        )
        if not candidates:
            self.notify("No other tasks to depend on in this list.")
            return
        self.push_screen(FuzzySearchScreen(candidates), on_select)

    # ------------------------------------------------------------------ #
    # Date / priority quick menus
    # ------------------------------------------------------------------ #

    def action_date_mode(self) -> None:
        def handle(result: str | None) -> None:
            if result == "end_of":
                def handle_end_of(r: str | None) -> None:
                    if r == "back_to_main":
                        self.action_date_mode()
                    elif r is not None:
                        self.apply_quick_date(r)
                self.push_screen(QuickMenuScreen("end_of"), handle_end_of)
            elif result is not None:
                self.apply_quick_date(result)

        self.push_screen(QuickMenuScreen("main"), handle)

    def action_prio_mode(self) -> None:
        def handle(result: str | None) -> None:
            if result is not None:
                self.apply_quick_prio(result)

        self.push_screen(QuickMenuScreen("priority"), handle)

    def action_wait_mode(self) -> None:
        def handle(result: str | None) -> None:
            if result is not None:
                self._bulk_modify(f"wait:{result}")
                if result:
                    self.notify("Snoozed. Find it again with R → waiting")

        self.push_screen(QuickMenuScreen("wait"), handle)

    def apply_quick_date(self, date_str: str) -> None:
        self._bulk_modify(f"due:{date_str}")

    def apply_quick_prio(self, level: str) -> None:
        self._bulk_modify(f"priority:{level}")

    def _bulk_modify(self, modification: str) -> None:
        targets = self._target_uuids()

        def done(failed: list[str]) -> None:
            self.refresh_tasks()
            if failed:
                self.notify(f"Failed to update {len(failed)} task(s)", severity="warning")

        def run(rc_overrides: Sequence[str]) -> None:
            def job() -> list[str]:
                failed = []
                for uid in targets:
                    try:
                        commands.modify_task(uid, modification, rc_overrides)
                    except commands.TASK_FAILURES:
                        failed.append(uid)
                return failed

            self._run_blocking(job, done)

        self._with_recurrence_scope(targets, run)

    # ------------------------------------------------------------------ #
    # Data & table
    # ------------------------------------------------------------------ #

    def refresh_tasks(self) -> None:
        errors: list[str] = []
        report = self.state.report

        def job() -> list[dict[str, Any]]:
            return load_pending_tasks(on_error=errors.append, report=report)

        def done(tasks: list[dict[str, Any]]) -> None:
            if errors:
                # Keep showing the last good list rather than wiping it
                self.notify(f"Could not load tasks: {errors[0]}", severity="error")
                return
            self.state.raw_tasks = tasks
            self.state.init_filters_if_empty()
            self.update_table_view()
            target_uuid = self.state.active_uuid
            if target_uuid and target_uuid != "NEW":
                self._move_cursor_to_uuid(target_uuid)

        self._run_blocking(job, done)

    def update_table_view(self) -> None:
        table = self.query_one(DataTable)
        saved_cursor_row = table.cursor_row
        saved_scroll_x, saved_scroll_y = table.scroll_offset

        sort_idx = self.state.sort_state["index"]
        sort_rev = self.state.sort_state["reverse"]
        labels = []
        for i, (label, _key) in enumerate(self.state.columns):
            icon = " 🔽" if i == sort_idx and sort_rev else " 🔼" if i == sort_idx else ""
            labels.append(f"{label}{icon}")

        rows = []
        for t in self.state.get_visible_tasks():
            uuid = t.get("uuid")
            is_active = "▸ " if t.get("start") else "  "
            prefix = "⭐ " if uuid in self.state.selected_uuids else is_active
            cells = [self._render_cell(t, key) for _, key in self.state.columns]
            if cells:
                cells[0] = f"{prefix}{cells[0]}"
            rows.append((uuid, cells))

        # Explicit widths: DataTable measures auto-width columns only on idle and
        # does not invalidate rows painted before that, so a repaint right after
        # the rebuild left the header and the first rows truncated.
        widths = column_widths(labels, [cells for _, cells in rows])

        table.clear(columns=True)
        for (label, (_, key)), width in zip(zip(labels, self.state.columns), widths):
            table.add_column(label, key=key, width=width)
        for uuid, cells in rows:
            table.add_row(*cells, key=uuid)

        if table.row_count > 0:
            new_row = min(saved_cursor_row, table.row_count - 1)
            table.move_cursor(row=new_row)
            table.scroll_to(x=saved_scroll_x, y=saved_scroll_y, animate=False)

    def _render_cell(self, task: dict[str, Any], key: str) -> str:
        """Rich-markup text for one cell of the task table."""
        if key == "project":
            name = task.get("project", "")
            return f"[{get_project_color(name)}]{name}[/]"
        if key == "priority":
            prio = task.get("priority", "X")
            return f"[{get_priority_color(prio)}]{prio}[/]"
        if key == "urgency":
            return format_urgency(task.get("urgency", 0))
        if key == "description":
            icons = (
                ("🔗 " if task.get("depends") else "")
                + ("📌 " if "next" in (task.get("tags") or []) else "")
                + ("🔁 " if task.get("recur") else "")
                + ("💤 " if is_waiting(task) else "")
                # expires by itself; on a recurring task ``until`` ends the series instead
                + ("⏳ " if task.get("until") and not task.get("recur") else "")
            )
            return f"{icons}{escape(task.get('description', ''))}"
        return escape(cell_text(task, key))

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        if self.state.sort_state["index"] == event.column_index:
            self.state.sort_state["reverse"] = not self.state.sort_state["reverse"]
        else:
            self.state.sort_state["index"] = event.column_index
            self.state.sort_state["reverse"] = False
        self.update_table_view()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if self.is_dirty:
            self.notify(
                "⚠️ Save (x) or Discard (Ctrl+Z) before switching tasks!",
                severity="error",
            )
            return
        if event.row_key:
            self.load_task_by_uuid(event.row_key.value, focus=True)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self.is_dirty:
            return
        if not self.is_modifying and event.row_key:
            self.load_task_by_uuid(event.row_key.value, focus=False)

    def on_descendant_focus(self, event) -> None:
        if isinstance(event.control, DataTable) and self.is_dirty:
            self.notify(
                f"⚠️ UNSAVED CHANGES! Press '{self._key_name('save_task')}' to save or "
                f"'{self._key_name('cancel_edit')}' to discard.",
                severity="warning",
                timeout=3,
            )

    def _key_name(self, action: str) -> str:
        key = self.shortcuts.get(action, DEFAULT_CONFIG["shortcuts"].get(action, ""))
        return key if isinstance(key, str) else "/".join(key)

    def _modifying_label(self, unsaved: bool = False) -> str:
        """Mode indicator text with a reminder of how to leave edit mode."""
        save = self._key_name("save_task")
        discard = self._key_name("cancel_edit")
        label = "✏️ MODIFYING"
        if unsaved:
            label += " [b][blink][yellow](UNSAVED)[/][/][/]"
        # A single character is typed into text fields, so it only saves elsewhere.
        where = " outside text fields" if len(save) == 1 else ""
        return f"{label}\n[dim]\\[{escape(save)}] save{where} · \\[{escape(discard)}] discard[/]"

    def on_input_changed(self) -> None:
        if self.is_modifying:
            self.is_dirty = True
            self.query_one("#mode_indicator").update(self._modifying_label(unsaved=True))

    def on_select_changed(self, event=None) -> None:
        if event is not None and getattr(event.select, "id", "") == "sel_recur":
            self._sync_recur_widgets()
        if self.is_modifying:
            self.is_dirty = True

    def on_checkbox_changed(self) -> None:
        self._sync_recur_widgets()
        if self.is_modifying:
            self.is_dirty = True

    def _set_notes(self, text: str) -> None:
        self._notes_baseline = text
        self.query_one("#txt_notes").text = text

    def on_text_area_changed(self, event) -> None:
        # Loading a task also fires Changed; only a real edit makes it dirty
        if self.is_modifying and event.text_area.text != getattr(self, "_notes_baseline", ""):
            self.is_dirty = True
            self.query_one("#mode_indicator").update(self._modifying_label(unsaved=True))

    def _set_recur_widgets(self, recur: str | None) -> None:
        enabled, preset, custom = split_recur(recur)
        self.query_one("#chk_recur").value = enabled
        self.query_one("#sel_recur").value = preset
        self.query_one("#inp_recur").value = custom
        self._sync_recur_widgets()

    def _sync_recur_widgets(self) -> None:
        """Show the recurrence menu only when ticked, the text box only for Custom."""
        enabled = self.query_one("#chk_recur").value
        self.query_one("#sel_recur").display = bool(enabled)
        self.query_one("#inp_recur").display = bool(
            enabled and self.query_one("#sel_recur").value == CUSTOM_RECUR
        )

    # ------------------------------------------------------------------ #
    # Edit mode
    # ------------------------------------------------------------------ #

    def load_task_by_uuid(self, uuid: str, focus: bool = True) -> None:
        task = self.state.get_task_by_uuid(uuid)
        if not task:
            return
        self.state.active_uuid = uuid
        self.query_one("#uuid_display").update(uuid)
        self.query_one("#inp_desc").value = task.get("description", "")
        self.query_one("#inp_proj").value = task.get("project", "")
        due_date = local_stamp(task.get("due"), keep_time=True)
        self.query_one("#inp_due").value = due_date
        self.query_one("#inp_wait").value = local_stamp(task.get("wait"), keep_time=True)
        self.query_one("#inp_until").value = local_stamp(task.get("until"), keep_time=True)
        self.query_one("#inp_tags").value = ",".join(task.get("tags") or [])
        self.query_one("#inp_dep").value = ", ".join(map(str, task.get("depends") or []))
        self.query_one("#sel_prio").value = task.get("priority", "X")
        self._set_recur_widgets(task.get("recur", ""))
        self._set_notes(annotation_lines(task.get("annotations")))
        if focus:
            self.set_modify_mode(True)
            self.query_one("#inp_desc").focus()
        else:
            self.set_modify_mode(False)

    def set_modify_mode(self, active: bool) -> None:
        self.is_modifying = active
        self.is_dirty = False
        panel = self.query_one("#editor_panel")
        indicator = self.query_one("#mode_indicator")

        for node in self.query("Input, Select, TextArea, Checkbox"):
            node.disabled = not active
            if active and hasattr(node, "read_only"):
                node.read_only = False

        if active:
            panel.remove_class("view_mode")
            panel.add_class("edit_mode")
            indicator.update(self._modifying_label())
        else:
            panel.remove_class("edit_mode")
            panel.add_class("view_mode")
            indicator.update("🔒 VIEWING")
            self.query_one(DataTable).focus()

    def action_edit_mode(self) -> None:
        if self.state.active_uuid:
            self.load_task_by_uuid(self.state.active_uuid, focus=True)

    def action_save_task(self) -> None:
        if not self.state.active_uuid:
            return

        is_new = self.state.active_uuid == "NEW"
        target = "add" if is_new else self.state.active_uuid
        save_uuid = None if is_new else self.state.active_uuid
        task = None if is_new else self.state.get_task_by_uuid(self.state.active_uuid)
        new_recur = resolve_recur(
            bool(self.query_one("#chk_recur").value),
            self.query_one("#sel_recur").value,
            self.query_one("#inp_recur").value,
        )
        current_recur = (task or {}).get("recur", "") or ""
        # Only send recur when it changed (or is set on a new task)
        recur = new_recur if (new_recur != current_recur and (new_recur or not is_new)) else None
        if recur == "" and task and task.get("parent"):
            self.notify(
                "Taskwarrior cannot remove the recurrence of a recurring task. "
                "Delete the task to stop the series.",
                severity="error",
            )
            return
        rc_overrides = ["rc.recurrence.confirmation=yes"] if recur is not None and not is_new else []
        fields = build_task_fields(
            description=self.query_one("#inp_desc").value,
            project=self.query_one("#inp_proj").value,
            due=self.query_one("#inp_due").value,
            wait=self.query_one("#inp_wait").value,
            until=self.query_one("#inp_until").value,
            tags=self.query_one("#inp_tags").value,
            depends=self.query_one("#inp_dep").value,
            priority=self.query_one("#sel_prio").value,
            recur=recur,
        )

        def done(result: subprocess.CompletedProcess) -> None:
            if result.returncode != 0:
                error_msg = result.stderr.strip() or result.stdout.strip()
                self.query_one("#debug_panel").update(f"❌ ERROR: {error_msg}")
                self.push_screen(ErrorModalScreen(error_msg))
            else:
                self.query_one("#debug_panel").update(f"✅ Saved: {target}")
                self.set_modify_mode(False)
                self.refresh_tasks()
                self.query_one(DataTable).focus()
                self.notify("Saved!")

        to_remove, to_add = diff_annotations(
            (task or {}).get("annotations"), self.query_one("#txt_notes").text
        )

        def run(scope_overrides: Sequence[str]) -> None:
            overrides = [*rc_overrides, *scope_overrides]

            def job() -> subprocess.CompletedProcess:
                result = commands.save_task(save_uuid, fields, overrides)
                if result.returncode != 0 or not (to_remove or to_add):
                    return result
                uuid = save_uuid or commands.latest_uuid()
                try:
                    if uuid is None:
                        raise subprocess.CalledProcessError(1, "task", stderr="new task not found")
                    commands.apply_note_changes(uuid, to_remove, to_add, overrides)
                except commands.TASK_FAILURES:
                    return subprocess.CompletedProcess(
                        result.args, 1, "", "Task saved, but updating its notes failed."
                    )
                return result

            self._run_blocking(job, done)

        # A changed recurrence already applies to the whole series (rc_overrides);
        # otherwise ask once, and use the answer for the fields and the notes.
        self._with_recurrence_scope([save_uuid] if save_uuid and not rc_overrides else [], run)

    def action_cancel_edit(self) -> None:
        """Discard the edit; in the list, go one step back instead."""
        def discard() -> None:
            self.set_modify_mode(False)
            self.query_one(DataTable).focus()

        if not self.is_modifying:
            discard()
            self._step_back()
            return

        if not self.is_dirty:
            discard()
            return

        def confirmed(result: bool | None) -> None:
            if result:
                discard()

        self.push_screen(
            ConfirmScreen("DISCARD UNSAVED CHANGES?", "Your edits to this task will be lost."),
            confirmed,
        )

    def _step_back(self) -> None:
        """Undo the last narrowing of the list, one step per call.

        A project/tag filter is cleared first. Without one, a report is left
        for the list the app started with: ``ui.default_report`` if set,
        otherwise all pending tasks. In that list there is nothing to do.
        """
        state = self.state
        if state.is_project_filter_active or state.is_tag_filter_active:
            hidden = len(state.raw_tasks) - len(state.get_visible_tasks())
            state.clear_filters()
            if hidden:
                self.update_table_view()
                self.notify("Filter cleared")
                return
            # the filter hid nothing, so clearing it is not a step of its own
        if state.report != self._start_report:
            self._select_report(self._start_report)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _with_recurrence_scope(
        self,
        uuids: Sequence[str],
        action: Callable[[Sequence[str]], None],
        *,
        deleting: bool = False,
        templates: bool = True,
    ) -> None:
        """Call ``action(rc_overrides)``, asking first how far the change should reach.

        Taskwarrior asks "all pending recurrences of this same task?" when an
        occurrence of a recurring task is modified, annotated or deleted, and
        when a recurrence template is modified or deleted (``templates``;
        annotating a template does not ask). It cannot ask here, so the
        question is put in a dialog and the answer passed on as
        ``rc.recurrence.confirmation``. Cancelling the dialog drops the action.

        Nothing is asked, and no override is passed, when no recurring task
        is involved or when the user's taskrc already answers the question
        (``recurrence.confirmation`` other than ``prompt``).
        """
        tasks = [self.state.get_task_by_uuid(uid) or {} for uid in uuids]
        recurring = any(
            t.get("parent") or (templates and t.get("status") == "recurring") for t in tasks
        )
        if recurring and self._recurrence_setting is None:
            self._recurrence_setting = commands.recurrence_confirmation()
        if not recurring or self._recurrence_setting != "prompt":
            action(())
            return

        def chosen(scope: str | None) -> None:
            if scope is not None:
                action(commands.recurrence_overrides(scope))

        self.push_screen(RecurrenceScopeScreen(deleting=deleting), chosen)

    def _run_blocking(self, job: Callable[[], T], on_done: Callable[[T], None]) -> None:
        """Run a slow ``task`` CLI job without freezing the UI.

        While the app is running, ``job`` executes in a worker thread and
        ``on_done(result)`` is called back on the UI thread. Only one job runs
        at a time; extra requests are rejected so key repeats can't double-apply.
        Before the app is running (and in unit tests) the job runs inline.
        ``job`` must not touch widgets and must catch its own failures.
        """
        if not self.is_running:
            on_done(job())
            return
        if self._busy:
            self.notify("Still working on the previous command…", severity="warning")
            return
        self._busy = True

        def finish(result: T) -> None:
            self._busy = False
            on_done(result)

        def work() -> None:
            self.call_from_thread(finish, job())

        self.run_worker(work, thread=True, group="task-cli")

    def _target_uuids(self) -> list[str]:
        """Selected tasks if any, otherwise the active one; never the NEW placeholder."""
        candidates = (
            list(self.state.selected_uuids)
            if self.state.selected_uuids
            else [self.state.active_uuid]
        )
        return [uid for uid in candidates if uid and uid != "NEW"]

    def _move_cursor_to_uuid(self, uuid: str) -> None:
        table = self.query_one(DataTable)
        for idx, row_key in enumerate(table.rows):
            if row_key.value == uuid:
                table.move_cursor(row=idx)
                break


# ------------------------------------------------------------------ #
# Entry point
# ------------------------------------------------------------------ #

def run() -> None:
    parser = argparse.ArgumentParser(
        description="Task-TUI: A modern TUI for Taskwarrior",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="For more information, visit: https://github.com/lbesnard/task-tui",
    )
    try:
        version = importlib.metadata.version("task-tui")
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"
    parser.add_argument("--version", action="version", version=f"task-tui {version}")
    parser.add_argument(
        "--no-sync",
        action="store_true",
        help="Skip automatic sync on startup and exit",
    )

    args = parser.parse_args()

    if not check_taskwarrior_installed():
        print("❌ Error: Taskwarrior is not installed or not in PATH.")
        print("Please install Taskwarrior: https://taskwarrior.org/download/")
        sys.exit(1)

    try:
        app_config = load_app_config()
        app = TaskProApp(config=app_config)
        app.no_sync = args.no_sync

        if not args.no_sync:
            print("Syncing with Taskwarrior server...")
            if sync_tasks():
                print("✅ Sync Done!")
            else:
                print("⚠️ Sync timed out or failed. Starting with local data.")

        app.run()
    except KeyboardInterrupt:
        print("\n✓ Task-TUI closed.")
    except Exception as e:
        print(f"\n❌ Unexpected error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    run()
