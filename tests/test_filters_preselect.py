import pytest
from unittest.mock import Mock

from task_tui.filters import FilterActionsMixin
from task_tui.state import AppState


class Host(FilterActionsMixin):
    def __init__(self):
        self.state = AppState.__new__(AppState)
        self.state.raw_tasks = [{"project": "a", "tags": ["x"]}]
        self.state.project_filter = set()
        self.state.tag_filter = set()
        self.state.is_project_filter_active = False
        self.state.is_tag_filter_active = False
        self.state.show_unassigned_tasks = False
        self.state.show_untagged_tasks = False
        self.push_screen = Mock()
        self.notify = Mock()


@pytest.mark.unit
@pytest.mark.parametrize("opener,sentinel", [("_open_project_filter", "__unassigned__"), ("_open_tag_filter", "__untagged__")])
def test_sentinel_preselected_without_active_filter(opener, sentinel):
    host = Host()
    getattr(host, opener)()
    assert sentinel in host.push_screen.call_args.args[0].selected_items
