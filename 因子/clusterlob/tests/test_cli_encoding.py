from __future__ import annotations

import sys

from clusterlob.cli import main


def test_cli_reconfigures_stdout_for_unicode_paths(monkeypatch) -> None:
    calls = {}

    class FakeStdout:
        def reconfigure(self, **kwargs) -> None:
            calls.update(kwargs)

        def write(self, _text: str) -> int:
            return len(_text)

        def flush(self) -> None:
            return None

    monkeypatch.setattr(sys, "stdout", FakeStdout())
    try:
        main(["--help"])
    except SystemExit:
        pass
    assert calls["encoding"] == "utf-8"
    assert calls["errors"] == "replace"
