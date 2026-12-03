import sys
import types

import pytest

from omnicore.desktop import launcher


@pytest.mark.parametrize(
    ("argv", "expected_argv"),
    [
        (["OmniCore", "--server"], ["OmniCore"]),
        (
            ["OmniCore", "--server", "--host", "0.0.0.0", "--port", "8765"],
            ["OmniCore", "--host", "0.0.0.0", "--port", "8765"],
        ),
        (
            ["OmniCore", "--host", "0.0.0.0", "--port", "8765"],
            ["OmniCore", "--host", "0.0.0.0", "--port", "8765"],
        ),
        (
            ["OmniCore", "--host=127.0.0.1", "--port=8765"],
            ["OmniCore", "--host=127.0.0.1", "--port=8765"],
        ),
        (["OmniCore", "--port", "8765"], ["OmniCore", "--port", "8765"]),
        (
            ["OmniCore", "--data-dir", "/var/lib/omnicore-test"],
            ["OmniCore", "--data-dir", "/var/lib/omnicore-test"],
        ),
        (["OmniCore", "-h"], ["OmniCore", "-h"]),
        (["OmniCore", "--help"], ["OmniCore", "--help"]),
    ],
)
def test_launcher_dispatches_server_cli_flags_without_protect_parent(
    monkeypatch, argv, expected_argv
):
    captured: list[list[str]] = []
    protected: list[int] = []

    monkeypatch.setattr(sys, "argv", list(argv))
    monkeypatch.setattr(launcher, "protect_parent", lambda pid: protected.append(pid))
    monkeypatch.setitem(
        sys.modules,
        "omnicore.cli",
        types.SimpleNamespace(main=lambda: captured.append(list(sys.argv))),
    )

    launcher.main()

    assert protected == []
    assert captured == [expected_argv]


def test_launcher_preserves_internal_backend_parent_protection(monkeypatch):
    captured: list[list[str]] = []
    protected: list[int] = []

    monkeypatch.setattr(sys, "argv", ["OmniCore", "--backend", "4242", "--port", "8765"])
    monkeypatch.setattr(launcher, "protect_parent", lambda pid: protected.append(pid))
    monkeypatch.setitem(
        sys.modules,
        "omnicore.cli",
        types.SimpleNamespace(main=lambda: captured.append(list(sys.argv))),
    )

    launcher.main()

    assert protected == [4242]
    assert captured == [["OmniCore", "--port", "8765"]]


def test_launcher_default_no_args_invokes_desktop_gui(monkeypatch):
    desktop_called: list[bool] = []

    monkeypatch.setattr(sys, "argv", ["OmniCore"])
    monkeypatch.setitem(
        sys.modules,
        "omnicore.desktop.main",
        types.SimpleNamespace(main=lambda: (desktop_called.append(True), 0)[1]),
    )

    with pytest.raises(SystemExit) as exc:
        launcher.main()

    assert exc.value.code == 0
    assert desktop_called == [True]
