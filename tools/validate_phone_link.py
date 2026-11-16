"""Opt-in local Phone Link presence check; never opens or pairs a phone.

No messages, calls, contacts, Bluetooth device identifiers or notifications are read.
The resulting report deliberately keeps these functions NOT_TESTED.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from phone_link import detect_phone_link


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorize-local-detection", action="store_true")
    args = parser.parse_args()
    if not args.authorize_local_detection:
        parser.error("Explicit --authorize-local-detection required; does not open or pair Phone Link.")
    started = time.monotonic()
    result = detect_phone_link()
    report = {
        "status": "partial" if result.get("installed") is not None else "not_tested",
        "started_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "scope": "Local installed-package/version and aggregate BLE-driver presence only.",
        "source_sha256": hashlib.sha256((ROOT / "phone_link.py").read_bytes()).hexdigest(),
        "result": result,
        "functional_checks": {name: "NOT_TESTED" for name in
                              ("pairing", "calls", "messages", "notifications")},
        "private_data_accessed": False,
        "app_opened": False,
        "network_used": False,
        "limitations": ["Driver presence is not proof of adapter or iPhone compatibility.",
                        "No iPhone was paired or used; no private Phone Link API is implemented."],
        "seconds": round(time.monotonic() - started, 3),
    }
    (ROOT / "VALIDACAO_IPHONE.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if result.get("installed") is not None else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
