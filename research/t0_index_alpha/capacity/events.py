"""逐日复核已锁定的开发期事件权重，只输出匿名汇总。"""

import argparse
from datetime import date
from hashlib import sha256
from pathlib import Path

from .day_source import _EVENT_BLOBS, INDEX, _legacy, commit_bytes, encode
from .quality import _match


def publish_events(output):
    events = []
    for stamp, blob in sorted(_EVENT_BLOBS.items()):
        doc = _legacy(date.fromisoformat(stamp))
        events.append(
            {
                "day": stamp,
                "blob": blob,
                "sha256": doc["sha256"] if doc else None,
                "daily_check": _match(None, doc),
            }
        )
    report = {
        "schema": "csi2000-archived-events-v1",
        "index": INDEX,
        "source": "archived_index_weights_ex",
        "duplicates_before_dictionary": None,
        "events": events,
        "observed_days": sum(e["sha256"] is not None for e in events),
    }
    path = output / "events-anonymous.json"
    commit_bytes(path, encode(report))
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    path = publish_events(parser.parse_args().output)
    print(
        encode(
            {"file": path.name, "sha256": sha256(path.read_bytes()).hexdigest()}
        ).decode()
    )


if __name__ == "__main__":
    main()
