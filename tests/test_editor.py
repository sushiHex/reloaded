from __future__ import annotations

from conftest import drive_editor, one_window_layout

import reloaded.editor as editor_mod
from reloaded.tabs import UIAUnavailable


def test_recapture_reports_a_missing_uiautomation_and_keeps_the_current_layout(monkeypatch, tmp_path, capsys):
    """The regression this guards: the editor's `c` (recapture) command let
    UIAUnavailable propagate straight out of the interactive loop and crash
    it, instead of reporting the problem and letting the user keep editing."""
    def raises(*a, **k):
        raise UIAUnavailable("uiautomation is not installed")

    monkeypatch.setattr(editor_mod.capture_mod, "capture_live", raises)

    rc = drive_editor(monkeypatch, one_window_layout("demo-app"),
                      tmp_path / "default.json", ["c"], ending=("q",))

    assert rc == 1  # quit without saving, since nothing changed
    out = capsys.readouterr().out
    assert "uiautomation is not installed" in out
    assert "pip install uiautomation" in out
