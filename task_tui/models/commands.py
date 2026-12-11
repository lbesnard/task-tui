"""Taskwarrior write commands.

Every function here shells out to the ``task`` CLI with TASK_TIMEOUT. The
helpers that report success/failure treat a timeout like any other failure.

None of them may wait for the user: ``task`` runs with stdin detached, so a
confirmation Taskwarrior would ask on the terminal is answered "no" at once
instead of blocking until the timeout (and stealing the TUI's key presses).
The one question that matters, how far a change to a recurring task reaches,
is asked by the app and passed in as ``rc_overrides``.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Mapping, Sequence

from .task import TASK_TIMEOUT

TASK_FAILURES = (subprocess.CalledProcessError, subprocess.TimeoutExpired)

# How far a change to a recurring task reaches; the values are the answers
# Taskwarrior accepts for ``rc.recurrence.confirmation``.
RECUR_THIS = "no"  # only the task itself
RECUR_SERIES = "yes"  # every pending occurrence and the recurrence template


def recurrence_overrides(scope: str) -> list[str]:
    """The ``rc.`` override that answers Taskwarrior's recurrence question."""
    return [f"rc.recurrence.confirmation={scope}"]


def recurrence_confirmation() -> str:
    """Taskwarrior's ``recurrence.confirmation`` setting.

    ``prompt`` (the default) means Taskwarrior would ask on the terminal;
    anything else is a fixed answer from the user's taskrc. Falls back to
    ``prompt`` when the setting cannot be read.
    """
    try:
        res = subprocess.run(
            ["task", "rc.verbose=nothing", "_get", "rc.recurrence.confirmation"],
            capture_output=True,
            text=True,
            check=True,
            stdin=subprocess.DEVNULL,
            timeout=TASK_TIMEOUT,
        )
    except (*TASK_FAILURES, OSError):
        return "prompt"
    return res.stdout.strip() or "prompt"


def undo_last_action() -> bool:
    """Run ``task undo``. Returns False when there was nothing to undo."""
    result = subprocess.run(
        ["task", "rc.confirmation=off", "undo"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=TASK_TIMEOUT,
    )
    return result.returncode == 0


def start_or_stop(uuid: str, stop: bool) -> None:
    """Start or stop a task. Raises one of TASK_FAILURES on failure."""
    subprocess.run(
        ["task", uuid, "stop" if stop else "start"],
        check=True,
        stdin=subprocess.DEVNULL,
        timeout=TASK_TIMEOUT,
    )


def mark_done(uuid: str) -> None:
    """Complete a task. Raises one of TASK_FAILURES on failure."""
    subprocess.run(
        ["task", uuid, "done"], check=True, stdin=subprocess.DEVNULL, timeout=TASK_TIMEOUT
    )


def delete_task(uuid: str, rc_overrides: Sequence[str] = ()) -> None:
    """Delete a task without the interactive prompt. Raises one of TASK_FAILURES."""
    subprocess.run(
        ["task", "rc.confirmation=off", *rc_overrides, uuid, "delete"],
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=TASK_TIMEOUT,
    )


def annotate_task(uuid: str, text: str, rc_overrides: Sequence[str] = ()) -> None:
    """Add an annotation. ``--`` keeps text like ``due:friday`` literal."""
    subprocess.run(
        ["task", *rc_overrides, uuid, "annotate", "--", text],
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=TASK_TIMEOUT,
    )


def denotate_task(uuid: str, text: str) -> None:
    """Remove the annotation with exactly this text. Raises one of TASK_FAILURES."""
    subprocess.run(
        ["task", "rc.confirmation=off", uuid, "denotate", "--", text],
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=TASK_TIMEOUT,
    )


def latest_uuid() -> str | None:
    """UUID of the most recently added task, or None if it cannot be found."""
    try:
        res = subprocess.run(
            ["task", "rc.verbose=nothing", "+LATEST", "_uuids"],
            capture_output=True,
            text=True,
            check=True,
            timeout=TASK_TIMEOUT,
        )
    except (*TASK_FAILURES, OSError):
        return None
    uuids = res.stdout.split()
    return uuids[0] if uuids else None


def apply_note_changes(
    uuid: str,
    to_remove: Sequence[str],
    to_add: Sequence[str],
    rc_overrides: Sequence[str] = (),
) -> None:
    """Denotate then annotate. Raises one of TASK_FAILURES on the first failure.

    ``rc_overrides`` go to ``annotate`` only: Taskwarrior does not propagate
    ``denotate`` to other occurrences of a recurring task.
    """
    for text in to_remove:
        denotate_task(uuid, text)
    for text in to_add:
        annotate_task(uuid, text, rc_overrides)


def edit_in_editor(uuid: str, editor: str | None = None) -> int:
    """Run ``task <uuid> edit`` attached to the terminal; returns its exit code.

    ``editor`` overrides ``$VISUAL``/``$EDITOR`` for this call only. There is
    deliberately no timeout: the user is typing in the editor. The caller must
    hand the terminal over first (e.g. ``App.suspend``).
    """
    env = os.environ.copy()
    if editor:
        env["VISUAL"] = editor
        env["EDITOR"] = editor
    try:
        return subprocess.run(["task", uuid, "edit"], env=env).returncode
    except OSError:
        return 1


def modify_task(uuid: str, modification: str, rc_overrides: Sequence[str] = ()) -> None:
    """Apply a single ``attr:value`` modification. Raises one of TASK_FAILURES."""
    subprocess.run(
        ["task", *rc_overrides, uuid, "modify", modification],
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=TASK_TIMEOUT,
    )


def save_task(
    uuid: str | None,
    fields: Mapping[str, str],
    rc_overrides: Sequence[str] = (),
) -> subprocess.CompletedProcess:
    """Add a new task (uuid=None) or modify an existing one with ``fields``.

    ``rc_overrides`` are ``rc.name=value`` settings placed before the command.
    Never raises on failure: a non-zero returncode and the error text in
    stderr are returned instead, including for timeouts.

    On modify, ``depends`` replaces the task's dependencies: ``depends:a,b``
    alone only adds, so ``depends:`` (remove all) goes first. Taskwarrior
    applies both in order and stores only the result. Unlike ``-uuid``, this
    never fails for a dependency the task (or, for the whole series, one of
    its occurrences) does not have.
    """
    cmd = ["task", *rc_overrides, uuid or "add"]
    if uuid:
        cmd.append("modify")
    for name, value in fields.items():
        if uuid and name == "depends" and value:
            cmd.append("depends:")
        cmd.append(f"{name}:{value}")

    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TASK_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            cmd, 1, "", f"task timed out after {TASK_TIMEOUT}s"
        )


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def run_info_view(name: str, width: int = 100) -> str:
    """Return the plain-text output of a Taskwarrior report such as ``stats``.

    Colors are disabled and any stray escape codes stripped so the text can be
    shown as-is. Failures are returned as readable text, never raised.
    """
    try:
        res = subprocess.run(
            ["task", "rc.color=off", f"rc.defaultwidth={width}", "rc.detection=off", name],
            capture_output=True,
            text=True,
            timeout=TASK_TIMEOUT,
        )
    except TASK_FAILURES as e:
        return f"Could not run 'task {name}': {e}"
    except OSError as e:
        return f"Could not run 'task {name}': {e}"
    text = _ANSI.sub("", res.stdout).rstrip()
    if res.returncode != 0 and not text:
        text = (res.stderr or "").strip() or f"'task {name}' exited with status {res.returncode}"
    return text or f"'task {name}' produced no output"
