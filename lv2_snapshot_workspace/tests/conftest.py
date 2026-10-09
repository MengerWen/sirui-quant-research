from __future__ import annotations

from datetime import datetime

import pytest

from snapshot import io as doris_io


@pytest.fixture(autouse=True)
def _outside_doris_quiet_window(monkeypatch):
    """Fake Doris queries run at a fixed afternoon time unless a test sets its own."""

    monkeypatch.setattr(
        doris_io,
        "_beijing_now",
        lambda: datetime(2026, 10, 9, 14, 0, tzinfo=doris_io.BEIJING),
    )
