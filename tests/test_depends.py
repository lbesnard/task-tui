"""Tests for the DEPENDS ON field: saving replaces the dependencies."""

from unittest.mock import Mock

import pytest

from task_tui.editing import build_task_fields
from task_tui.models import commands

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
U3 = "33333333-3333-4333-8333-333333333333"

BASE = {"description": "d", "project": "", "due": "", "tags": "", "priority": "X"}


def _depends_args(cmd):
    return [a for a in cmd if a.startswith("depends:")]


@pytest.mark.unit
class TestBuildTaskFields:
    def test_blanks_and_stray_slash_are_dropped(self):
        assert build_task_fields(**BASE, depends=f" {U1} , , / ,{U2}")["depends"] == f"{U1},{U2}"


class TestSaveTaskCommand:
    def test_modify_clears_before_setting(self, mock_subprocess):
        commands.save_task("abc", {"project": "P", "depends": f"{U1},{U2}"})

        assert mock_subprocess.call_args[0][0] == [
            "task",
            "abc",
            "modify",
            "project:P",
            "depends:",
            f"depends:{U1},{U2}",
        ]

    def test_modify_with_empty_field_only_clears(self, mock_subprocess):
        commands.save_task("abc", {"depends": ""})

        assert mock_subprocess.call_args[0][0] == ["task", "abc", "modify", "depends:"]

    def test_add_only_sets(self, mock_subprocess):
        commands.save_task(None, {"description": "x", "depends": U1})

        assert mock_subprocess.call_args[0][0] == ["task", "add", "description:x", f"depends:{U1}"]


class TestSaveAction:
    @pytest.fixture
    def app(self, sample_app):
        sample_app.refresh_tasks = Mock()
        sample_app.notify = Mock()
        sample_app.set_modify_mode = Mock()
        sample_app.push_screen = Mock()
        widgets = {
            "#inp_desc": Mock(value="d"),
            "#inp_proj": Mock(value=""),
            "#inp_due": Mock(value=""),
            "#inp_wait": Mock(value=""),
            "#inp_until": Mock(value=""),
            "#txt_notes": Mock(text=""),
            "#inp_dep": Mock(value=""),
            "#inp_tags": Mock(value=""),
            "#sel_prio": Mock(value="X"),
            "#chk_recur": Mock(value=False),
            "#sel_recur": Mock(value="weekly"),
            "#inp_recur": Mock(value=""),
            "#debug_panel": Mock(),
            "#mode_indicator": Mock(),
        }
        sample_app.query_one = Mock(side_effect=lambda sel: widgets.get(str(sel), Mock()))
        sample_app._widgets = widgets
        return sample_app

    def _save(self, mock_run, app, field):
        app._widgets["#inp_dep"].value = field
        app.action_save_task()
        return _depends_args(mock_run.call_args.args[0])

    def test_dropping_one_of_two_dependencies(self, mock_subprocess_app, app):
        app.raw_tasks[0]["depends"] = [U1, U2]
        assert self._save(mock_subprocess_app, app, U1) == ["depends:", f"depends:{U1}"]

    def test_replacing_a_dependency(self, mock_subprocess_app, app):
        app.raw_tasks[0]["depends"] = [U1]
        assert self._save(mock_subprocess_app, app, U2) == ["depends:", f"depends:{U2}"]

    def test_unchanged_field_is_set_again(self, mock_subprocess_app, app):
        # Clearing and re-adding leaves no trace: Taskwarrior stores the result.
        app.raw_tasks[0]["depends"] = [U1, U2]
        field = f"{U1}, {U2}"
        assert self._save(mock_subprocess_app, app, field) == ["depends:", f"depends:{U1},{U2}"]

    def test_ids_and_short_uuids_pass_through(self, mock_subprocess_app, app):
        app.raw_tasks[0]["depends"] = [U1]
        assert self._save(mock_subprocess_app, app, "11111111, 7") == [
            "depends:",
            "depends:11111111,7",
        ]

    def test_clearing_the_field(self, mock_subprocess_app, app):
        app.raw_tasks[0]["depends"] = [U1, U2]
        assert self._save(mock_subprocess_app, app, "") == ["depends:"]

    def test_new_task_only_adds(self, mock_subprocess_app, app):
        app.active_uuid = "NEW"
        assert self._save(mock_subprocess_app, app, f"{U1}, {U2}") == [f"depends:{U1},{U2}"]
