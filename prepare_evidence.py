#!/usr/bin/env python3
"""Reproduce the two evidence bundles used by desk_scenario.json.

This script copies the two ready-made fictional records into separate source
directories, uses snapshot.py to capture/verify them, and stages complete copies
under cases/staged.  The snapshot IDs are content-addressed and asserted.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import snapshot as custody  # noqa: E402

SPEC = [
    {
        "source": ROOT / "examples" / "stock.json",
        "source_dir": ROOT / "cases" / "evidence" / "water-manifest",
        "filename": "stock.json",
        "label": "water-replenishment",
        "stage_dir": ROOT / "cases" / "staged" / "water",
        "expected_snapshot": "c20abfe3cc53d06cf8816dbebee8eddc5b52437d50f22a4fa5395a00fde21243",
    },
    {
        "source": ROOT / "examples" / "pickups.json",
        "source_dir": ROOT / "cases" / "evidence" / "dispatch-manifest",
        "filename": "pickups.json",
        "label": "dispatch-pickup",
        "stage_dir": ROOT / "cases" / "staged" / "dispatch",
        "expected_snapshot": "542f39e38a22bd3f08c7b6f688f6bbbf288a6cb9e8c005f132acdfe1e6bd8aff",
    },
]


def main() -> int:
    store = ROOT / ".snapshots"
    for item in SPEC:
        item["source_dir"].mkdir(parents=True, exist_ok=True)
        shutil.copyfile(item["source"], item["source_dir"] / item["filename"])

        result = custody.snapshot(item["source_dir"], store, item["label"])
        snapshot_id = result["snapshot"]
        if snapshot_id != item["expected_snapshot"]:
            raise AssertionError(
                f"{item['label']} snapshot changed: {snapshot_id} != {item['expected_snapshot']}"
            )

        value = custody.load(store, snapshot_id)
        checks = custody.verify(value)
        if not all(checks.values()):
            raise AssertionError(f"verification failed for {snapshot_id}: {checks}")

        if item["stage_dir"].exists():
            shutil.rmtree(item["stage_dir"])
        staged = custody.stage(value, item["stage_dir"])
        print(
            f"{item['label']}: {snapshot_id} verified={checks} "
            f"staged={staged} -> {item['stage_dir'].relative_to(ROOT)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
