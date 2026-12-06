"""The pickers share their list keys.

From the search field the arrows (and Ctrl+N / Ctrl+P) move the highlight
and Enter picks it; in the list j / k move as well. Every picker opens with
its first row highlighted, so Enter always has something to pick.
"""

import asyncio
from copy import deepcopy
from unittest.mock import Mock, patch

import pytest
from textual.command import CommandPalette
from textual.widgets import Input, ListView

from task_tui.app import TaskProApp
from task_tui.config import DEFAULT_CONFIG
from task_tui.models.task import Report
from task_tui.screens import DependencyListScreen, FuzzySearchScreen, ReportPickerScreen
from task_tui.screens.list_keys import move_highlight

TASKS = [
    {
        "id": 1,
        "uuid": "u1",
        "description": "write exam",
        "project": "school.exams",
        "urgency": 9,
        "depends": ["u2", "u3"],
    },
    {"id": 2, "uuid": "u2", "description": "copy exam", "project": "school", "urgency": 5},
    {"id": 3, "uuid": "u3", "description": "buy milk", "urgency": 1},
]
REPORTS = [Report("week", "due.before:eow", "due+"), Report("next", "status:pending", "urgency-")]


def drive(scenario, **shortcuts):
    """Run ``scenario(app, pilot)`` against a headless app with fake tasks."""
    config = deepcopy(DEFAULT_CONFIG)
    config["shortcuts"].update(shortcuts)

    async def main():
        app = TaskProApp(config=config)
        app.no_sync = True
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(app, pilot)
            await scenario(app, pilot)

    with (
        patch("task_tui.app.load_pending_tasks", return_value=deepcopy(TASKS)),
        patch("task_tui.app.list_reports", return_value=list(REPORTS)),
        patch("task_tui.app.sync_tasks"),
    ):
        asyncio.run(main())


async def settle(app, pilot):
    """Wait for the worker thread behind ``_run_blocking`` and the redraw."""
    for _ in range(100):
        await pilot.pause(0.02)
        if not app._busy:
            break
    await pilot.pause()


async def press(app, pilot, *keys):
    for key in keys:
        await pilot.press(key)
        await settle(app, pilot)


def highlight(app) -> int | None:
    return app.screen.query_one(ListView).index


# ---------------------------------------------------------------------------
# The shared helper
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestMoveHighlight:
    @pytest.mark.parametrize("focused", [Input(), ListView()], ids=["field", "list"])
    @pytest.mark.parametrize(
        "key, move", [("down", "down"), ("ctrl+n", "down"), ("up", "up"), ("ctrl+p", "up")]
    )
    def test_arrows_and_ctrl_move_from_field_and_list(self, focused, key, move):
        screen, lv = Mock(focused=focused), Mock()
        assert move_highlight(screen, lv, key)
        getattr(lv, f"action_cursor_{move}").assert_called_once()

    @pytest.mark.parametrize("key, move", [("j", "down"), ("k", "up")])
    def test_vim_keys_move_in_the_list(self, key, move):
        screen, lv = Mock(focused=ListView()), Mock()
        assert move_highlight(screen, lv, key)
        getattr(lv, f"action_cursor_{move}").assert_called_once()

    @pytest.mark.parametrize("key", ["j", "k"])
    def test_vim_keys_are_left_to_the_search_field(self, key):
        screen, lv = Mock(focused=Input()), Mock()
        assert not move_highlight(screen, lv, key)
        lv.action_cursor_down.assert_not_called()
        lv.action_cursor_up.assert_not_called()

    @pytest.mark.parametrize("key", ["enter", "tab", "a", "escape"])
    def test_other_keys_are_not_moves(self, key):
        assert not move_highlight(Mock(focused=ListView()), Mock(), key)


# ---------------------------------------------------------------------------
# Task search (/) and dependency picker (/ in DEPENDS ON)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestSearch:
    def test_opens_with_the_first_row_highlighted(self):
        async def scenario(app, pilot):
            await press(app, pilot, "slash")
            assert highlight(app) == 0

        drive(scenario)

    def test_picks_from_the_field(self):
        async def scenario(app, pilot):
            with patch.object(TaskProApp, "load_task_by_uuid") as load:
                await press(app, pilot, "slash", *"exam")  # write exam, copy exam
                await press(app, pilot, "down", "enter")
            assert not isinstance(app.screen, FuzzySearchScreen)
            assert load.call_args.args[0] == "u2"

        drive(scenario)

    def test_arrows_move_from_the_field(self):
        async def scenario(app, pilot):
            await press(app, pilot, "slash", "down", "down")
            assert highlight(app) == 2
            await press(app, pilot, "up")
            assert highlight(app) == 1
            assert isinstance(app.focused, Input)

        drive(scenario)

    def test_filtering_highlights_the_first_match(self):
        async def scenario(app, pilot):
            await press(app, pilot, "slash", "down", "down")
            assert highlight(app) == 2
            await press(app, pilot, *"milk")
            assert highlight(app) == 0
            assert app.screen.query_one(ListView).highlighted_child.uuid == "u3"

        drive(scenario)

    def test_enter_without_a_match_keeps_the_search_open(self):
        async def scenario(app, pilot):
            await press(app, pilot, "slash", *"zzz", "enter")
            assert isinstance(app.screen, FuzzySearchScreen)

        drive(scenario)

    def test_j_and_k_are_typed_into_the_field(self):
        async def scenario(app, pilot):
            await press(app, pilot, "slash", "j", "k")
            assert app.screen.query_one(Input).value == "jk"

        drive(scenario)

    def test_j_and_k_move_in_the_list(self):
        async def scenario(app, pilot):
            await press(app, pilot, "slash", "tab", "j", "j")
            assert isinstance(app.focused, ListView)
            assert highlight(app) == 2
            await press(app, pilot, "k")
            assert highlight(app) == 1

        drive(scenario)

    def test_list_picks_its_first_row_with_enter(self):
        async def scenario(app, pilot):
            with patch.object(TaskProApp, "load_task_by_uuid") as load:
                await press(app, pilot, "slash", "tab", "enter")
            assert load.call_args.args[0] == "u1"

        drive(scenario)

    def test_dependency_picker_adds_the_highlighted_task_from_the_field(self):
        async def scenario(app, pilot):
            with patch("task_tui.app.commands.save_task") as save:
                await press(app, pilot, "j", "i")  # copy exam, no dependencies yet
                app.query_one("#inp_dep").focus()
                await press(app, pilot, "slash", *"milk", "enter")
            assert not isinstance(app.screen, FuzzySearchScreen)
            assert app.is_modifying
            assert app.query_one("#inp_dep").value == "u3"
            assert app.focused.id == "inp_dep"
            save.assert_not_called()  # Enter picked, it did not save the form

        drive(scenario)

    def test_each_change_draws_the_first_match(self):
        async def scenario(app, pilot):
            await press(app, pilot, "slash")
            for key in "milk":  # three matches for "m", one from "mi" on
                await press(app, pilot, key)
                lv = app.screen.query_one(ListView)
                drawn = [item for item in lv.children if item.has_class("-highlight")]
                assert drawn == [lv.highlighted_child], key

        drive(scenario)


# ---------------------------------------------------------------------------
# Report picker (R): the first match is drawn highlighted after filtering
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestReportPickerFilter:
    def test_each_change_draws_the_first_match(self):
        async def scenario(app, pilot):
            await press(app, pilot, "R")
            for key in "ne":  # "next" and "all pending", then only "next"
                await press(app, pilot, key)
                lv = app.screen.query_one(ListView)
                drawn = [item for item in lv.children if item.has_class("-highlight")]
                assert drawn == [lv.highlighted_child], key

        drive(scenario)


# ---------------------------------------------------------------------------
# Report picker (R) and dependency list (v)
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestReportPickerAndDependencyList:
    def test_report_picker_picks_from_the_field(self):
        async def scenario(app, pilot):
            await press(app, pilot, "R", "down", "down", "up", "enter")  # all pending, week, next
            assert not isinstance(app.screen, ReportPickerScreen)
            assert app.state.report.name == "week"

        drive(scenario)

    def test_report_picker_types_j_and_k_into_the_field(self):
        async def scenario(app, pilot):
            await press(app, pilot, "R", "j", "k")
            assert app.screen.query_one(Input).value == "jk"

        drive(scenario)

    def test_report_list_moves_with_j_and_k(self):
        async def scenario(app, pilot):
            await press(app, pilot, "R", "tab", "j", "j")
            assert isinstance(app.focused, ListView)
            assert highlight(app) == 2
            await press(app, pilot, "k", "enter")
            assert app.state.report.name == "week"

        drive(scenario)

    def test_dependency_list_starts_on_the_first_row(self):
        async def scenario(app, pilot):
            with patch.object(TaskProApp, "load_task_by_uuid") as load:
                await press(app, pilot, "v")
                assert isinstance(app.screen, DependencyListScreen)
                assert highlight(app) == 0
                await press(app, pilot, "enter")
            assert load.call_args.args[0] == "u2"

        drive(scenario)

    def test_dependency_list_moves_with_j_and_k(self):
        async def scenario(app, pilot):
            with patch.object(TaskProApp, "load_task_by_uuid") as load:
                await press(app, pilot, "v", "j")
                assert highlight(app) == 1
                await press(app, pilot, "k", "j", "enter")
            assert load.call_args.args[0] == "u3"

        drive(scenario)


# ---------------------------------------------------------------------------
# Ctrl+N / Ctrl+P and Textual's command palette
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestCtrlKeys:
    @pytest.mark.parametrize("opener", ["slash", "R", "v"])
    def test_ctrl_n_and_ctrl_p_move_in_the_picker(self, opener):
        async def scenario(app, pilot):
            await press(app, pilot, opener, "ctrl+n")
            assert highlight(app) == 1
            await press(app, pilot, "ctrl+p")
            assert not isinstance(app.screen, CommandPalette)
            assert highlight(app) == 0

        drive(scenario)

    def test_command_palette_still_opens_from_the_task_list(self):
        async def scenario(app, pilot):
            await press(app, pilot, "ctrl+p")
            assert isinstance(app.screen, CommandPalette)

        drive(scenario)


# ---------------------------------------------------------------------------
# The highlight while typing
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestHighlightStyle:
    @pytest.mark.parametrize("opener", ["slash", "R"])
    def test_highlight_looks_the_same_from_the_field_and_the_list(self, opener):
        async def scenario(app, pilot):
            await press(app, pilot, opener, "down")
            lv = app.screen.query_one(ListView)
            assert isinstance(app.focused, Input)
            from_field = lv.highlighted_child.styles.background
            await press(app, pilot, "tab")
            assert app.focused is lv
            assert lv.highlighted_child.styles.background == from_field

        drive(scenario)
