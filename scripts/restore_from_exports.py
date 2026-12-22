"""Refill an empty central tier from the CSV exports in `submission/`.

Rebuilds the camera registry and the recorded plate reads, and sends them
through the normal edge channel (`/api/sync/push`), which skips rows that
already exist, so running it twice is safe. The exports hold no images, alerts
or watchlist entries, so those are not restored. Cameras come back with health
"unknown" and monitoring off, because no edge node is feeding them.

    python scripts/restore_from_exports.py --dry-run
    python scripts/restore_from_exports.py            # asks for the sync key

The key is SUTRA_SYNC_API_KEY from the central tier's environment. It is read
from that variable or from a hidden prompt, never from the command line.
"""

import argparse
import csv
import getpass
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

EXPORTS = Path(__file__).resolve().parent.parent / "submission"
CAMERA_FIELDS = (
    "external_id", "name", "location", "department", "district", "camera_type",
    "ownership", "install_date", "source_type", "codec", "container",
)


def _rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def build_payload(exports: Path = EXPORTS) -> dict:
    cameras = []
    for row in _rows(exports / "sutra_camera_registry.csv"):
        cam = {field: row[field] for field in CAMERA_FIELDS}
        cam["lat"] = float(row["lat"]) if row["lat"] else None
        cam["lon"] = float(row["lon"]) if row["lon"] else None
        cameras.append(cam)
    # cameras were renamed between exports; the location never changed
    by_location = {c["location"]: c["external_id"] for c in cameras}

    detections = {}
    for path in sorted(exports.glob("sutra_*output_report*.csv")):
        for row in _rows(path):
            ext_id = by_location[row["location"]]
            # the exports overlap, so one read can appear in two files
            detections[(ext_id, row["timestamp_utc"], row["plate_number"])] = {
                "camera_external_id": ext_id,
                "ts": row["timestamp_utc"].replace(" ", "T") + "+00:00",
                "plate_text": row["plate_number"],
                "plate_conf": float(row["ocr_confidence"]) if row["ocr_confidence"] else None,
                # the report reads the vote count back from "<id>:<votes>"
                "track_id": f"export:{row['reads_in_vote']}",
            }
    return {"node": "export-restore", "cameras": cameras, "detections": list(detections.values())}


def push(url: str, key: str, payload: dict) -> dict:
    request = urllib.request.Request(
        url.rstrip("/") + "/api/sync/push",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Sync-Key": key},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.load(response)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="https://sutra-central.onrender.com")
    parser.add_argument("--dry-run", action="store_true", help="show the counts, send nothing")
    args = parser.parse_args()

    payload = build_payload()
    print(f"{len(payload['cameras'])} cameras, {len(payload['detections'])} plate reads -> {args.url}")
    if args.dry_run:
        return 0
    key = os.environ.get("SUTRA_SYNC_API_KEY") or getpass.getpass("SUTRA_SYNC_API_KEY (hidden): ")
    try:
        print("restored:", push(args.url, key.strip(), payload))
    except urllib.error.HTTPError as err:
        print(f"failed: HTTP {err.code} {err.read().decode(errors='replace')[:300]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
