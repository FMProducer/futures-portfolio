"""Schedule the one-shot universe scanner on two fixed UTC slots."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import subprocess
import sys
import time

from daily_universe import exclusive_run, write_json

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports" / "daily_universe"


def utc_now():
    return datetime.now(timezone.utc)


def next_slot(now):
    morning = now.replace(hour=5, minute=10, second=0, microsecond=0)
    evening = morning + timedelta(hours=12)
    return morning if now < morning else evening if now < evening else morning + timedelta(days=1)


def run_scanner(slot):
    log = REPORTS / f"scheduled_pm2_{slot.strftime('%Y%m%dT%H%M%SZ')}.log"
    try:
        with log.open("ab") as output:
            result = subprocess.run(
                [sys.executable, str(ROOT / "scanner" / "daily_universe.py")],
                cwd=ROOT, stdout=output, stderr=subprocess.STDOUT, timeout=21600,
            )
        return result.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"daily universe: {exc}", flush=True)
        return 1


def load_schedule(path, now):
    if not path.exists():
        return next_slot(now)
    slot = datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["next_utc"])
    if slot.utcoffset() != timedelta(0) or (slot.hour, slot.minute) not in ((5, 10), (17, 10)) or slot.second or slot.microsecond:
        raise ValueError(f"Invalid next UTC slot in {path}")
    return slot


def dispatch_due(slot, now, save, run):
    if now < slot:
        return slot
    upcoming = next_slot(now)
    latest_due = upcoming - timedelta(hours=12)
    # Claim the slot before spawning so a restart never replays the same publication.
    save(upcoming)
    code = run(latest_due)
    print(f"daily universe slot {latest_due.isoformat()} exit={code}; next={upcoming.isoformat()}", flush=True)
    return upcoming


def main():
    REPORTS.mkdir(parents=True, exist_ok=True)
    state = REPORTS / "scheduler_pm2.json"
    with exclusive_run(REPORTS / "scheduler_pm2.lock"):
        def save(slot):
            write_json(state, {"next_utc": slot.isoformat()})

        slot = load_schedule(state, utc_now())
        save(slot)
        print(f"daily universe scheduler ready; next={slot.isoformat()}", flush=True)
        while True:
            slot = dispatch_due(slot, utc_now(), save, run_scanner)
            time.sleep(max(0, min(30, (slot - utc_now()).total_seconds())))


if __name__ == "__main__":
    main()
