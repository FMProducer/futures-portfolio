"""The operator-executable READ-ONLY preflight for exactly ONE PAPER cycle (live host).

The operator runs THIS before any one-cycle coordination. It answers one question: is there
exactly one concrete blocker on the path to a single PAPER observation cycle, or is that path
ready for a separate owner decision? Nothing else: no PM2 CLI, no autostart, no ETW session, no
deploy, no pilot, no secret, no runtime write.

The checks (every one read-only, in a fixed priority order; the FIRST failure is the whole
verdict - one concrete blocker, never a list to argue with):

    1. the PIN - the sha256 of the kit's call file and of the six components the one-cycle
       protocol depends on (the writer, the recorder witness, the real interval witness, the
       regular reader, the accepted ETW v4 probe and the proven pre-cycle caller): a drift is a
       refusal, because every offline proof was accepted against exactly those versions;
    2. the PM2 read - ONLY `core.pm2_status.read_pm2_status` (the function every producer uses: a
       read-only daemon RPC socket read that starts no daemon and runs no PM2 CLI): an error is a
       refusal, never an autostart, exactly as in the accepted bundle;
    3. the PAPER composition - every `paper-*` app identified (a `--ticker` argument and a pid),
       online, unambiguous (no duplicate ticker), no `real-*` process in the roster, the
       supervisor service itself online, and - when the operator states one - the composition
       exactly as expected;
    4. the SQLite ledger - the same read-only ledger read the supervisor's own `read_budget`
       performs, so the DB exists and the account/allocations/events queries work: this is the
       SQLite path the pre-cycle snapshot will read, proven before it is used; and the roster the
       live PM2 args actually describe is reconciled against the ledger's own allocations (no
       hardcoded roster - `--expect` is opt-in, a mismatch is an ambiguous first snapshot);
    5. the ETW session rights - from the process TOKEN's group membership (Administrator or
       Performance Log Users, as the accepted v4 protocol states): NO session is opened, no CLI is
       run, no privilege is escalated - a missing right is the exact blocker, and the only
       remedies are an authorized session or the documented acceptance that ETW stays unproven;
    6. the initial-record path - the recorder env pair (`ORCA_DECISION_RECORDER_DIR` /
       `_PERMISSION`) present and matching the live permission signal, that signal live and not
       expired, the GENERATION PROVEN the way the regular reader proves it (`generation.json`
       linked to the current permission by a one-way fingerprint - the link the two-evidence
       chain requires, never a text trust), and the supervisor service log readable so the
       pre-cycle call can control the time boundary.

Output: the verdict line `PREFLIGHT verdict=ready blocker=-` or `verdict=refuse blocker=<exact
reason>`, plus a JSON report. Exit 0 = ready for a SEPARATE coordination of one cycle (it is NOT
a launch command), exit 1 = one exact blocker. The permission token is never printed.

Isolated: this module opens no file for writing. The write path lives in `precycle_call.py` and
is NOT executed by this module. `precycle_call.py --check-only` re-runs the same checks, so the
time-boundary gate can be seen without ever writing.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
STAGE3 = REPO / "reports" / "paper_decision_recorder_stage3_20261202"
READER_DIR = REPO / "reports" / "swarm_prelaunch_20261129" / "decision_recorder"
KIT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(READER_DIR))

from core import pm2_status                                                   # noqa: E402
from core.paper_budget import read_budget                                     # noqa: E402
from supervisor.decision_recorder import recorder                             # noqa: E402
import interval_report                                                        # noqa: E402

# --- the PIN: the kit's executables and the six components the one-cycle protocol depends on ----
PINS = {
    "precycle_call": KIT / "precycle_call.py",
    "stop_collection": KIT / "stop_collection.py",
    "etw_cycle_capture": KIT / "etw_cycle_capture.py",
    "operator_sequence": KIT / "operator_sequence.py",
    "writer": REPO / "supervisor" / "swarm_manager.py",
    "witness": REPO / "supervisor" / "decision_recorder.py",
    "live_witness": STAGE3 / "live_witness.py",
    "reader": READER_DIR / "interval_report.py",
    "etw_v4": STAGE3 / "rehearsal" / "kernel_process_probe_v4.py",
    "precycle_caller_proof": STAGE3 / "rehearsal" / "initial_chain_binding_acceptance.py",
}
# RECORDED literals, never a self-computation: a tampered file has to be detectable against values
# that do not move with the tampering. This module's OWN sha256 is pinned by the acceptance harness
# (operator_kit_acceptance.py) and published in the kit artifact, so the recorded literals below are
# exactly the versions the offline proofs were accepted against.
PINNED = {
    "precycle_call": "32057fa6c88a38eddca6deb876d11150d49c1a57553744b90f84d181c9bb6c6d",
    "stop_collection": "4cf6eab347be3433531953d1ba495054edfe2801330f9afa14e854800f42c2c6",
    "etw_cycle_capture": "764234707e98b38cddb316a5e315239c8c9053ad46fb3aae93d700132b5b505b",
    "writer": "712985ffe93424ff08a84154732cc5de26cb8c2d1251fc9dff5235b7df5a9c34",
    "operator_sequence": "964b59fef4d7f77dded577b8f26cb6b2db2c6eb7e75ae25b2466e5d0c3b5738f",
    "witness": "02cbdf51b94953995865bbdbde38b7b1997d3446b18b53fce5e696ae655a87d7",
    "live_witness": "0b1fa258803dafcdcb6e74ba64de7f2708f5779ee76ba89a76d8c2a5641e8fe7",
    "reader": "7bf3c48efd7aca02f6ec53a3bb346022a6b41aaf9727252d79975c0aa2638dfa",
    "etw_v4": "c71882ba622976ea02b4f043de3810d4841785c6086359bdb31f4d5b14ed0175",
    "precycle_caller_proof": "1e211ed6415ff0d4e91a9be0a035b4a27b19de9938f48c60f040a4e3df93686e",
}

# the boundary safety margin: the pre-cycle write takes well under a second, so the margin covers
# the log-flush lag and a possible PAPER-return reset (which only pushes the next cycle later).
# The config floors the supervisor interval at 300 s, so a 180 s margin keeps real headroom.
MARGIN_S = 180.0
STALE_FACTOR = 2.0        # the last service-log write older than two wait-periods: not cycling


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_pins():
    """Every pinned file must still be the version the offline proofs were accepted against."""
    drifted = {name: {"pinned": PINNED[name], "current": sha256(path)}
              for name, path in PINS.items() if sha256(path) != PINNED[name]}
    return (not drifted), drifted


# --- the ETW read-only rights probe (NO session is opened, no CLI is run) ------------------------
_ADMIN_ALIAS, _PERFLOG_ALIAS = 544, 558      # DOMAIN_ALIAS_RID_ADMINS, ..._PERFLOG_USERS (S-1-5-32-*)


def etw_session_rights():
    """READ-ONLY: may THIS principal create an ETW trace session? (no session, no CLI, no escalation)

    The accepted v4 protocol states the requirement verbatim: the Kernel-Process provider needs a
    session creator that is Administrator or Performance Log Users. On Windows that is answered
    from the process TOKEN's group membership, never by opening a session: a UAC-filtered
    (non-elevated) Administrators membership is deny-only and reads as absent, which is the
    correct fail-closed answer for session creation. `None` means the fact could not be read at
    all - it is never treated as a granted right.
    """
    result = {"os": os.name, "administrator": None, "performance_log_users": None}
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            advapi32 = ctypes.WinDLL("advapi32")

            class _SidAuthority(ctypes.Structure):
                _fields_ = [("value", ctypes.c_byte * 6)]

            def member(alias):
                authority = _SidAuthority()
                authority.value[:] = [0, 0, 0, 0, 0, 5]        # SECURITY_NT_AUTHORITY
                sid = ctypes.c_void_p()
                if not advapi32.AllocateAndInitializeSid(ctypes.byref(authority), 2, 32, alias,
                                                         0, 0, 0, 0, 0, 0, ctypes.byref(sid)):
                    return None
                try:
                    flag = wintypes.BOOL()
                    if not advapi32.CheckTokenMembership(None, sid, ctypes.byref(flag)):
                        return None
                    return bool(flag.value)
                finally:
                    advapi32.FreeSid(sid)

            result["administrator"] = member(_ADMIN_ALIAS)
            result["performance_log_users"] = member(_PERFLOG_ALIAS)
        except Exception as exc:                                # unreadable = unknown, never granted
            result["error"] = "%s:%s" % (type(exc).__name__, exc)
    granted = bool(result.get("administrator")) or bool(result.get("performance_log_users"))
    result["session_creator"] = granted
    return result


# --- the supervisor service log: the read-only time boundary of the next cycle -------------------
# The LIVE log is PM2's error file: every line carries the PM2 write prefix "YYYY-MM-DD HH:MM:SS: "
# BEFORE the service's own asctime line (and CRLF endings) - proven on the live log of the working
# swarm (the fixtures keep the plain shape, so the prefix is OPTIONAL here and the captured stamp is
# always the SERVICE's own asctime, exactly what the accepted fixtures used).
LINE_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}: )?"
                     r"(?P<stamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) (?P<level>\w+): "
                     r"(?P<body>.*)$")
ANNOUNCE_RE = re.compile(r"--- Running Supervisor Cycle at .* ---$")
SLEEP_RE = re.compile(r"^Sleeping for (?P<hours>\d+(?:\.\d+)?) hours")
RESET_RE = re.compile(r"Selection timer reset after confirmed PAPER return")
SERVICE_START_RE = re.compile(r"Supervisor Service started")


def _local_offset():
    return datetime.now(timezone.utc).astimezone().utcoffset()


def parse_service_events(text, offset=None):
    """The read-only parse of the service log into (utc, kind) events.

    The log's timestamps are the host's LOCAL wall clock; they are localised with the host's
    current offset, so a DST or host change is read from the clock instead of assumed.
    """
    offset = _local_offset() if offset is None else offset
    events = []
    for line in text.splitlines():
        match = LINE_RE.match(line)
        if not match:
            continue
        naive = datetime.strptime(match.group("stamp"), "%Y-%m-%d %H:%M:%S,%f")
        event_utc = (naive - offset).replace(tzinfo=timezone.utc)
        body = match.group("body")
        if ANNOUNCE_RE.search(body):
            events.append((event_utc, "announce"))
        elif SLEEP_RE.match(body):
            events.append((event_utc, "sleep", float(SLEEP_RE.match(body).group("hours"))))
        elif RESET_RE.search(body):
            events.append((event_utc, "reset"))
        elif SERVICE_START_RE.search(body):
            events.append((event_utc, "service_start"))
        else:
            events.append((event_utc, "other"))
    return events


def config_wait_seconds(repo):
    """The exact wait the configured `supervisor_interval_days` implies (the service's own floor)."""
    try:
        config = json.loads((Path(repo) / "config.json").read_text(encoding="utf-8"))
        days = float(config.get("supervisor_interval_days", 0.125))
    except (OSError, ValueError, TypeError):
        return None
    return max(300.0, days * 86400.0)


def service_boundary(path, repo=None, now=None, margin_s=MARGIN_S, staler=None,
                     offset=None):
    """READ-ONLY estimate of the earliest next cycle and the margin state.

    The wait after the last schedule event (a `Sleeping for` line or a PAPER-return reset, which
    only pushes the deadline later) ends at last_event + interval. The interval is taken from the
    MINIMUM of the config value and the log's own rounded hours, and the two must agree within the
    print rounding - otherwise the boundary is not provable and stays fail-closed. A cycle may not
    have started while the last event is not a wait (an in-flight announcement, a service start),
    and a service that stopped logging is stale. Both are exact refusals, never estimates.
    """
    path = Path(path)
    now = datetime.now(timezone.utc) if now is None else now
    out = {"log": str(path), "checked_utc": now.isoformat(), "margin_s": margin_s}
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8", "replace")
    except OSError as exc:
        out.update({"state": "unknown", "reason": "service_log_unreadable:%s:%s"
                    % (type(exc).__name__, exc)})
        return out
    if not raw:
        out.update({"state": "unknown", "reason": "service_log_empty"})
        return out
    events = parse_service_events(text, offset=offset)
    if not events:
        out.update({"state": "unknown", "reason": "service_log_unparsable"})
        return out
    last = events[-1]
    phase = last[1]
    out["last_event"] = {"utc": last[0].isoformat(), "kind": phase}
    sleeps = [e for e in events if e[1] == "sleep"]
    if not sleeps:
        out.update({"state": "unknown", "reason": "boundary_interval_unknown:no_sleep_line"})
        return out
    printed_hours = sleeps[-1][2]
    config_wait = config_wait_seconds(repo) if repo is not None else None
    printed_wait = printed_hours * 3600.0
    if config_wait is None:
        out.update({"state": "unknown", "reason": "boundary_interval_unknown:no_config"})
        return out
    if abs(printed_wait - config_wait) > 360.0:      # the 0.1 h print rounding is 360 s
        out.update({"state": "unknown",
                    "reason": "boundary_interval_unverifiable:config_vs_log:%s:%s"
                              % (config_wait, printed_wait)})
        return out
    interval_used = min(config_wait, printed_wait)
    out["interval_s"] = interval_used
    if phase not in ("sleep", "reset"):
        out.update({"state": "unknown",
                    "reason": "boundary_phase_unknown:%s" % phase,
                    "earliest_next_cycle_utc": None, "remaining_s": None})
        return out
    earliest = last[0] + timedelta(seconds=interval_used)
    remaining = (earliest - now).total_seconds()
    age = (now - last[0]).total_seconds()
    out["earliest_next_cycle_utc"] = earliest.isoformat()
    out["remaining_s"] = round(remaining, 3)
    out["log_age_s"] = round(age, 3)
    stale_bound = staler if staler is not None else STALE_FACTOR * interval_used
    if age > stale_bound:
        # the service stopped logging: the next cycle is not provable and the initial would
        # never be consumed by a cycle, so this is a refusal and not an estimate
        out.update({"state": "refuse", "reason": "service_log_stale:%.0fs>%.0fs"
                    % (age, stale_bound)})
        return out
    if remaining <= 0:
        out.update({"state": "refuse", "reason": "boundary_cycle_overdue:%.0fs" % remaining})
        return out
    out["state"] = "ok" if remaining >= margin_s else "refuse"
    out["reason"] = None if remaining >= margin_s else \
        "boundary_margin_insufficient:%.0fs<%.0fs" % (remaining, margin_s)
    return out


# --- the initial-record path (the recorder env pair, the live permission, the proven generation) -
def initial_path_state(directory, now=None):
    """READ-ONLY state of the path the initial wallet_slice will be written through.

    Returns (verdict, detail): ("refuse", reason) with the FIRST exact problem, or
    ("ok", detail) with the generation identifier the initial must carry (read from the host's
    manifest, never invented) and the recorder-issued record generation the reader requires.
    """
    now = datetime.now(timezone.utc) if now is None else now
    if not directory:
        return "refuse", "journal_dir_unset"
    directory = Path(directory)
    permission_path = directory / "recorder_permission.json"
    if not permission_path.exists():
        return "refuse", "permission_not_archived"
    try:
        payload = json.loads(permission_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return "refuse", "permission_unreadable:%s" % exc
    if not isinstance(payload, dict) or payload.get("revoked"):
        return "refuse", "permission_revoked"
    if payload.get("paper_only") is not True:
        return "refuse", "permission_not_paper"
    if "expires_utc" in payload and not recorder._deadline_open(payload.get("expires_utc")):
        return "refuse", "permission_expired:%s" % payload.get("expires_utc")
    token = os.environ.get("ORCA_DECISION_RECORDER_PERMISSION")
    if not token:
        return "refuse", "permission_env_unset"
    if token != payload.get("generation"):
        return "refuse", "permission_generation_env_mismatch"
    chain = interval_report._chain_generation(directory)
    if chain.get("state") != "verified":
        return "refuse", "initial_path_generation_unverifiable:%s" % chain.get("state")
    return "ok", {"generation": chain["generation"],
                  "record_generation": chain["record_generation"],
                  "permission_state": interval_report.permission_state(directory)["state"],
                  "expires_utc": payload.get("expires_utc")}


# --- the preflight itself (read-only, ONE blocker) ------------------------------------------------
def supervisor_barrier_state(service_log, offset=None, now=None):
    """The STRICT barrier check (read-only): after `pm2 stop supervisor-service` no cycle child may
    be in flight. A stopped parent cannot start a NEW child, but a child started before the stop
    would still be running, so the service log's LAST event must not be an announcement (a cycle
    that started and never completed) nor a service start. Returns (verdict, reason, detail)."""
    try:
        raw = Path(service_log).read_bytes()
    except OSError as exc:
        return "refuse", "service_log_unreadable:%s:%s" % (type(exc).__name__, exc), {}
    events = parse_service_events(raw.decode("utf-8", "replace"), offset=offset)
    if not events:
        return "refuse", "service_log_unparsable", {}
    last = events[-1]
    detail = {"last_event": {"utc": last[0].isoformat(), "kind": last[1]}}
    if last[1] == "announce":
        return "refuse", "cycle_child_in_flight:%s" % last[0].isoformat(), detail
    if last[1] == "service_start":
        return "refuse", "service_start_after_stop:%s" % last[0].isoformat(), detail
    return "ok", None, detail


def run_preflight(sources=None, *, repo=None, journal_dir=None, service_log=None,
                  expect=(), supervisor_name="supervisor-service", margin_s=MARGIN_S,
                  now=None, supervisor_expect="online"):
    """Run every read-only check in the fixed priority order and return the verdict.

    `sources` injects the substituted reads for the offline verification: `pm2` (the daemon list,
    default `core.pm2_status.read_pm2_status`), `etw` (the session-rights probe) and `ledger`
    (the read-only ledger read). The defaults are the REAL functions the production path uses.

    `supervisor_expect` selects the composition branch and does NOT weaken either mode:
      * "online" (the DEFAULT, unchanged) - the supervisor service must be online;
      * "stopped" (the strict BARRIER mode, opt-in) - exactly one supervisor service that is NOT
        online (the deliberate stop), the PAPER bots still online, and no cycle child in flight.
    Returns (verdict, blocker, checks, report); verdict is "ready" or "refuse" and blocker is the
    single exact reason (None when ready).
    """
    repo = REPO if repo is None else Path(repo)
    now = datetime.now(timezone.utc) if now is None else now
    sources = dict({"pm2": pm2_status.read_pm2_status, "etw": etw_session_rights,
                    "ledger": lambda: read_budget(repo)}, **(sources or {}))
    checks, verdict, blocker = [], "ready", None

    def fail(check, reason, detail=None):
        checks.append({"check": check, "ok": False, "reason": reason, "detail": detail or {}})
        return "refuse", reason, checks, report()

    def note(check, detail):
        checks.append({"check": check, "ok": True, "detail": detail})

    composition = []
    generation = {}

    if not isinstance(journal_dir, str) or not journal_dir:
        journal_dir = journal_dir or os.environ.get("ORCA_DECISION_RECORDER_DIR")
    if service_log is None:
        service_log = str(repo / "logs" / "err_supervisor_service.log")

    def report():
        failed = [c for c in checks if not c["ok"]]
        return {"verdict": "refuse" if failed else "ready",
                "blocker": failed[0]["reason"] if failed else None,
                "checked_utc": now.isoformat(), "repo": str(repo),
                "journal_dir": str(journal_dir) if journal_dir else None,
                "service_log": str(service_log), "composition": composition,
                "initial_path": generation, "boundary_estimate": boundary,
                "checks": checks,
                "prepared_for": "one PAPER cycle under a SEPARATE owner coordination - this "
                               "verdict is not a launch command",
                "constraints": {"read_only": True, "pm2_cli": False, "autostart": False,
                                "etw_session_opened": False, "privilege_escalation": False,
                                "deploy": False, "pilot": False, "secret_printed": False}}

    boundary = None

    # 1. the PIN
    pins_ok, drifted = verify_pins()
    if not pins_ok:
        return fail("pins", "pinned_hash_mismatch:%s" % sorted(drifted),
                    {"drifted": drifted, "pinned": {k: v[:16] for k, v in PINNED.items()}})
    note("pins", {"pinned_files": len(PINS),
                  "pins": {k: v[:16] for k, v in PINNED.items()}})

    # 2. the PM2 read - the real read-only function, no CLI, no autostart
    try:
        apps = sources["pm2"]()
    except Exception as exc:
        return fail("pm2_read", "pm2_rpc_unavailable_no_autostart:%s:%s"
                    % (type(exc).__name__, exc))
    if not isinstance(apps, list) or not apps:
        return fail("pm2_read", "pm2_rpc_empty_list")

    # 3. the PAPER composition
    supervisor_state, supervisor_count, paper, real_names = None, 0, [], []
    for app in apps:
        if not isinstance(app, dict):
            return fail("composition", "composition_entry_malformed:%s" % type(app).__name__)
        name = app.get("name") or ""
        env = app.get("pm2_env") or {}
        args = env.get("args") or []
        if name.startswith("real-"):
            real_names.append(name)
            continue
        if name == supervisor_name:
            supervisor_count += 1
            supervisor_state = env.get("status")
            continue
        if not name.startswith("paper-"):
            continue
        ticker = next((args[i + 1] for i, a in enumerate(args) if a == "--ticker"), None)
        if not ticker or not app.get("pid"):
            return fail("composition", "composition_unknown:%s" % name)
        if str(env.get("status")) != "online":
            return fail("composition", "composition_process_offline:%s:%s"
                        % (name, env.get("status")))
        paper.append({"name": name, "pid": app.get("pid"), "ticker": ticker})
    if real_names:
        return fail("composition", "real_process_running:%s" % real_names[0])
    if supervisor_state is None:
        return fail("composition", "supervisor_service_absent:%s" % supervisor_name)
    if supervisor_count > 1:
        # the one-cycle guarantee rests on the single-supervisor invariant: two supervisors of one
        # generation would produce two concurrent cycle writers, and a read-only roster that shows
        # two of them refuses instead of trusting the bound alone
        return fail("composition", "supervisor_singleton_violated:%d" % supervisor_count)
    if supervisor_expect == "stopped" and str(supervisor_state) == "online":
        # the STRICT barrier branch: the supervisor is deliberately stopped, so it must NOT be
        # online, and no cycle child may be in flight (a stopped parent cannot start a new one,
        # but a child started before the stop would still be running)
        return fail("composition", "supervisor_not_stopped:%s" % supervisor_state)
    if supervisor_expect != "stopped" and str(supervisor_state) != "online":
        return fail("composition", "supervisor_service_offline:%s" % supervisor_state)
    tickers = [p["ticker"] for p in paper]
    duplicates = sorted({t for t in tickers if tickers.count(t) > 1})
    if duplicates:
        return fail("composition", "composition_duplicate_ticker:%s" % duplicates[0])
    if not paper:
        return fail("composition", "composition_empty")
    if expect and sorted(tickers) != sorted(expect):
        return fail("composition", "composition_unexpected:%s" % tickers)
    composition = paper
    note("composition", {"tickers": tickers, "supervisor": {"name": supervisor_name,
                                                            "status": supervisor_state,
                                                            "expect": supervisor_expect},
                         "barrier": supervisor_expect == "stopped"})
    if supervisor_expect == "stopped":
        barrier_state, barrier_reason, barrier_detail = supervisor_barrier_state(service_log)
        if barrier_state != "ok":
            return fail("barrier", barrier_reason, barrier_detail)
        note("barrier", dict(barrier_detail, supervisor_stopped=True))

    # 4. the SQLite ledger (the same read-only read the trading path performs) and the
    #    composition-vs-ledger reconciliation: NO hardcoded roster - the roster the live PM2 args
    #    actually describe must be exactly the roster the live ledger holds, or the two-evidence
    #    chain's first snapshot is ambiguous and the cycle is not ready
    if not (repo / "core" / "paper_budget.sqlite").exists():
        return fail("ledger", "ledger_database_absent")
    try:
        budget = sources["ledger"]()
    except Exception as exc:
        return fail("ledger", "ledger_unreadable:%s:%s" % (type(exc).__name__, exc))
    if budget is None:
        return fail("ledger", "ledger_database_absent")
    allocations = sorted(budget.get("allocations") or {})
    if allocations != sorted(tickers):
        return fail("ledger", "composition_ledger_mismatch:pm2=%s ledger=%s"
                    % (sorted(tickers), allocations))
    note("ledger", {"allocations": allocations, "composition_reconciled": True,
                    "cash": budget.get("cash"), "read": "core.paper_budget.read_budget (mode=ro)"})

    # 5. the ETW session rights (no session is opened)
    etw = sources["etw"]()
    if etw.get("error") or etw.get("os") != "nt":
        return fail("etw_rights", "etw_rights_unreadable:%s" % (etw.get("error") or etw.get("os")))
    if not etw.get("session_creator"):
        return fail("etw_rights", "etw_session_rights_missing",
                    {"administrator": etw.get("administrator"),
                     "performance_log_users": etw.get("performance_log_users"),
                     "requirement": "the accepted ETW v4 protocol: a session creator that is "
                                    "Administrator or Performance Log Users - no escalation, no "
                                    "bypass, no audit change"})
    note("etw_rights", {"session_creator": True,
                        "performance_log_users": etw.get("performance_log_users"),
                        "administrator": etw.get("administrator")})

    # 6. the initial-record path plus the read-only boundary estimate
    state, detail = initial_path_state(journal_dir, now=now)
    if state != "ok":
        return fail("initial_path", detail)
    generation = detail
    note("initial_path", detail)
    boundary = service_boundary(service_log, repo=repo, now=now, margin_s=margin_s)
    note("time_boundary", {k: boundary.get(k) for k in ("state", "reason", "last_event",
                                                        "interval_s", "earliest_next_cycle_utc",
                                                        "remaining_s")})
    # an unprovable boundary (unreadable/stale/overdue/in-phase/interval-unknown log) closes the
    # gate: the initial write would have no time control. A too-small margin is NOT a blocker -
    # the boundary is time-dependent and the call enforces it a moment before the write.
    if boundary.get("state") == "unknown":
        return fail("time_boundary", boundary.get("reason"))
    if boundary.get("state") == "refuse" and not str(boundary.get("reason") or "").startswith(
            "boundary_margin_insufficient"):
        return fail("time_boundary", boundary.get("reason"))

    return "ready", None, checks, report()


def default_cli_args(argv=None):
    parser = argparse.ArgumentParser(
        description="READ-ONLY operator preflight for ONE PAPER cycle: it prints exactly one "
                    "concrete blocker or readiness for a separate one-cycle coordination, opens "
                    "no ETW session, runs no PM2 CLI and writes no runtime file")
    parser.add_argument("--repo", default=str(REPO))
    parser.add_argument("--journal-dir", default=None,
                        help="recorder journal directory (defaults to ORCA_DECISION_RECORDER_DIR)")
    parser.add_argument("--service-log", default=None,
                        help="the supervisor_service stderr log (defaults to <repo>/logs/"
                             "err_supervisor_service.log)")
    parser.add_argument("--expect", action="append", default=[], metavar="TICKER",
                        help="require exactly this PAPER composition (repeatable; default: the "
                             "live roster, fully identified)")
    parser.add_argument("--supervisor-name", default="supervisor-service")
    parser.add_argument("--expect-supervisor-stopped", action="store_true",
                        help="the STRICT barrier mode (opt-in, the default online mode is "
                             "unchanged): the supervisor service must NOT be online, the PAPER "
                             "bots must stay online and no cycle child may be in flight")
    parser.add_argument("--margin-s", type=float, default=MARGIN_S)
    parser.add_argument("--json-out", default=None,
                        help="optional artifact path; without it the preflight only prints")
    return parser.parse_args(argv)


def main(argv=None):
    args = default_cli_args(argv)
    verdict, blocker, checks, report = run_preflight(
        repo=args.repo, journal_dir=args.journal_dir, service_log=args.service_log,
        expect=args.expect, supervisor_name=args.supervisor_name, margin_s=args.margin_s,
        supervisor_expect="stopped" if args.expect_supervisor_stopped else "online")
    print("PREFLIGHT verdict=%s blocker=%s" % (verdict, blocker or "-"), flush=True)
    print(json.dumps(report, indent=2, default=str), flush=True)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return 0 if verdict == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())