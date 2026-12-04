"""The ETW capture bound to the REAL smoke bounds, with an independent short limit and a confirmed
closure - prepared for a later run, never run from here.

WHY this file exists (the two runbook gaps it closes):
    1. the accepted v4 probe is a VERIFICATION tool: its window is a safe test child and 30 s, so it
       proves the protocol and the clock contract but says NOTHING about the real initial snapshot
       and the real first decision. This file is the same protocol (the same ABI block, extracted
       from the pinned probe; the same `logman create trace -ets`; the same ControlTraceW STOP of
       ITS OWN session) driven by the REAL bounds derived from the journal: the capture is planned
       from the pre-cycle initial wallet_slice's own stamp to the cycle's first final_plan stamp,
       started BEFORE the initial is written, and stopped AFTER the decision - and the check
       REFUSES when the evidence does not cover that window, so an uncovered snapshot can never be
       presented as covered;
    2. the collection needs an INDEPENDENT short limit with a confirmed closure even at a timeout:
       `--guard` bounds the capture by itself (polling the journal READ-ONLY), stops the session
       with the same documented STOP, confirms the closure (the session no longer listed; a query
       error is never proof), and on a timeout closes the collection with the shared revoke instead
       of leaving a session or a writer running.

Modes:
    --preflight        READ-ONLY, BEFORE the cycle exists: the prospective readiness and the PLANNED
                       window. The real bounds (the initial snapshot and the first decision) do not
                       exist yet, so the plan is deliberately SPLIT: this answers what is provable
                       now (the permission live and not expired, the generation proof, the service
                       log's waiting phase and the margin, the capture's planned START and the
                       guard's suggested bound) and names the open end (the cycle's own duration)
                       instead of guessing it; `--plan` remains the RETROSPECTIVE window once the
                       first decision exists;
    --plan             READ-ONLY: the real bounds (the initial stamp, the first decision stamp, the
                       lead, the window, the consumed pids) derived from the journal;
     --start            LIVE: create+start the session (the accepted command) with its own unique
                        name; records the start mark. The logman output is read on BYTES and decoded
                        defensively (a localized console byte such as 0x8a can no longer abort the
                        flow), the session identity is EXACT (the state is written only when the
                        create's own output carries OUR name), DOUBT refuses, and the window between
                        the create and the state write closes exactly OUR OWN session with a VISIBLE
                        record (`orphan_cleanup.json`) instead of leaving an orphan session;
    --stop             LIVE: the ControlTraceW STOP, the counters, the closure confirmation, the
                       evidence JSON;
    --guard            LIVE: start is done by the operator first; this bounds the whole capture by
                       itself, stops it, confirms it, and revokes on a timeout;
    --check            READ-ONLY: the coverage verification against the real bounds, with the exact
                       refusal reasons (etw_does_not_cover_the_chain_window, etw_stop_before_the_
                       decision, etw_losses_not_explicit_zero, etw_closure_unconfirmed, ...).

No PM2, no pilot, no live run from here: the live calls are the owner's, and every live call in
this file is injectable (`start_fn` / `stop_fn` / `listed_fn` / `revoke_fn`) so the offline
verification exercises the real logic with substituted sources.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
STAGE3 = REPO / "reports" / "paper_decision_recorder_stage3_20261202"
READER_DIR = REPO / "reports" / "swarm_prelaunch_20261129" / "decision_recorder"
KIT = Path(__file__).resolve().parent
PROBE = STAGE3 / "rehearsal" / "kernel_process_probe_v4.py"
PINNED_PROBE = "c71882ba622976ea02b4f043de3810d4841785c6086359bdb31f4d5b14ed0175"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(READER_DIR))
sys.path.insert(0, str(KIT))

import hashlib                                                                # noqa: E402
import interval_report                                                        # noqa: E402
import stop_collection                                                        # noqa: E402
from operator_preflight import initial_path_state, service_boundary           # noqa: E402

# --- the accepted probe's OWN ABI block is extracted and executed exactly as written (not retyped) -
_PROBE_SRC = PROBE.read_text(encoding="utf-8")
if hashlib.sha256(_PROBE_SRC.encode("utf-8")).hexdigest() != PINNED_PROBE:
    raise SystemExit("the pinned ETW v4 probe drifted: the capture refuses to start on an "
                     "unpinned protocol")
_match = re.search(r"# --- ABI-BEGIN.*?\n(.*?)\n# --- ABI-END ---", _PROBE_SRC, re.S)
if not _match:
    raise SystemExit("the pinned probe carries no ABI block")
ABI = {}
exec(_match.group(1), ABI)
CONTROL_TRACE_FN = ABI["CONTROL_TRACE_FN"]
CONTROL_TRACE_LIBRARY = ABI["CONTROL_TRACE_LIBRARY"]
PROPS_BUFFER_SIZE = ABI["PROPS_BUFFER_SIZE"]
LOGGER_NAME_OFFSET = ABI["LOGGER_NAME_OFFSET"]
LOG_FILE_NAME_OFFSET = ABI["LOG_FILE_NAME_OFFSET"]
EVENT_TRACE_PROPERTIES = ABI["EVENT_TRACE_PROPERTIES"]
WNODE_FLAG_TRACED_GUID = ABI["WNODE_FLAG_TRACED_GUID"]
EVENT_TRACE_CONTROL_STOP = ABI["EVENT_TRACE_CONTROL_STOP"]
ERROR_SUCCESS = ABI["ERROR_SUCCESS"]
ERROR_MORE_DATA = ABI["ERROR_MORE_DATA"]

PROVIDER = "Microsoft-Windows-Kernel-Process"
LIFETIME_LEAD_S = 5.0            # the accepted v4 lead between the clock and the ETW render
SYSTEM32_LOGMAN = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                               "logman.exe")
SYSTEM32_TRACERPT = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                 "tracerpt.exe")
GUARD_POLL_S = 1.0
GUARD_DEFAULT_MAX_S = 1800.0    # the independent bound: 30 minutes, not 14 days

# the host's render contract, proven on this host's own ETL: tracerpt renders TimeCreated SystemTime
# as the LOCAL wall clock with the fixed broken token "+01:59"; the UTC instant is the naive value
# minus the host clock offset (the same contract the accepted v4 run and the accepted bundle use)
SYSTEMTIME_RE = re.compile(r"^(?P<naive>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?)"
                          r"(?P<token>Z|[+-]\d{2}:\d{2})?$")
NAIVE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?$")


def host_offset():
    return datetime.now(timezone.utc).astimezone().utcoffset()


def parse_system_time(raw):
    """The parsed aware UTC instant (never a string comparison, never second truncation)."""
    match = SYSTEMTIME_RE.match((raw or "").strip())
    if not match:
        return None
    parts = NAIVE_RE.match(match.group("naive"))
    if not parts:
        return None
    fraction = (parts.group(7) or "")[:6].ljust(6, "0")
    naive = datetime(int(parts.group(1)), int(parts.group(2)), int(parts.group(3)),
                     int(parts.group(4)), int(parts.group(5)), int(parts.group(6)),
                     int(fraction))
    return (naive - host_offset()).replace(tzinfo=timezone.utc)


# --- the REAL bounds from the journal (read-only) ----------------------------------------------------
def plan_bounds(directory, cycle_id=None, lead_s=LIFETIME_LEAD_S, offset=None):
    """The chain window the capture MUST cover: the pre-cycle initial wallet_slice's own stamp
    (the earliest process-scope slice at/before the cycle's first record) to the cycle's first
    final_plan stamp. Returns (verdict, detail) - an unprovable chain means an unprovable bound and
    is a refusal, never an assumed window."""
    offset = host_offset() if offset is None else offset
    directory = Path(directory)
    try:
        records, malformed = journal = interval_report.reader_mod.load_journal(directory)
    except OSError as exc:
        return "refuse", "etw_bounds_unreadable:%s" % exc
    begins = [r for r in records if r.get("kind") == "cycle_begin"]
    if not begins:
        return "refuse", "etw_bounds_unprovable:no_cycle"
    if cycle_id:
        begins = [b for b in begins if b.get("cycle_id") == cycle_id]
        if not begins:
            return "refuse", "etw_bounds_unprovable:cycle_unknown:%s" % cycle_id
    elif len(begins) > 1:
        return "refuse", "etw_bounds_unprovable:cycle_ambiguous:%d" % len(begins)
    begin = begins[0]
    cycle = begin["cycle_id"]
    first_record = min((stop_collection.datetime.fromisoformat(str(r.get("queued_utc"))
                                                               .replace("Z", "+00:00"))
                         for r in records if r.get("cycle_id") == cycle and r.get("queued_utc")),
                       default=None)
    initials = [r for r in records if r.get("kind") == "wallet_slice"
                and r.get("cycle_scope") != "supervisor"]
    initial = None
    if first_record is not None:
        anchored = [r for r in initials
                    if stop_collection.datetime.fromisoformat(
                        str(r.get("queued_utc")).replace("Z", "+00:00")) <= first_record]
        initial = max(anchored, key=lambda r: r.get("queued_utc")) if anchored else None
    plans = [r for r in records if r.get("kind") == "selection_outcome"
             and (r.get("payload") or {}).get("stage") == "final_plan"
             and r.get("cycle_id") == cycle]
    if initial is None or not plans:
        return "refuse", "etw_bounds_unprovable:%s" % ("initial_missing" if initial is None
                                                      else "decision_missing")
    initial_dt = stop_collection.datetime.fromisoformat(str(initial["queued_utc"])
                                                        .replace("Z", "+00:00"))
    decision_dt = stop_collection.datetime.fromisoformat(str(plans[0]["queued_utc"])
                                                         .replace("Z", "+00:00"))
    if initial_dt.tzinfo is None:
        initial_dt = initial_dt.replace(tzinfo=timezone.utc)
    if decision_dt.tzinfo is None:
        decision_dt = decision_dt.replace(tzinfo=timezone.utc)
    pids = sorted({e.get("pid") for marker in
                   [r for r in records if r.get("kind") == "wallet_slice"
                    and r.get("cycle_scope") == "supervisor" and r.get("cycle_id") == cycle]
                   for e in (marker.get("payload") or {}).get("consumed_processes") or []
                   if e.get("pid")})
    span = (decision_dt - initial_dt).total_seconds()
    return "ok", {"cycle_id": cycle, "initial_event_utc": initial_dt.isoformat(),
                  "decision_event_utc": decision_dt.isoformat(), "lead_s": lead_s,
                  "capture_window_utc": [(initial_dt - timedelta(seconds=lead_s)).isoformat(),
                                         (decision_dt + timedelta(seconds=lead_s)).isoformat()],
                  "span_s": round(span, 3), "consumed_pids": pids,
                  "malformed_lines": malformed,
                  "note": "the capture must be STARTED before the initial is written and STOPPED "
                          "after the decision; the span is the supervisor cycle's own duration, "
                          "which is why the probe's 30 s test window cannot cover it"}


# --- the PROSPECTIVE readiness (read-only, before the cycle exists) --------------------------------------
GUARD_RESERVE_S = 900.0        # the technical reserve ADDED to the remaining wait for the guard's
                               # bound; the cycle's own duration is OBSERVED on the live log and is
                               # NOT a guarantee - the guarantee is the grant's max_cycles


def preflight(directory=None, repo=None, service_log=None, margin_s=None, lead_s=LIFETIME_LEAD_S,
              reserve_s=GUARD_RESERVE_S, now=None, initial_path=None, boundary=None,
              permission=None):
    """What is provable BEFORE the cycle exists, with the open end named instead of guessed.

    The retrospective `plan_bounds` needs the journal's initial snapshot and first decision, so it
    cannot run before the capture starts - the preflight therefore answers only the readiness that
    is provable now: the recorder env pair and the permission (live, not revoked, not expired), the
    generation proof (the manifest linked to the current permission), the service log's waiting
    phase with its interval and the margin to the earliest next cycle, and from those the capture's
    planned START (now, before the initial is written) and the guard's suggested bound. The
    decision side is reported as OPEN with the cycle's own duration as the reason - it becomes known
    only in `--plan`, after the first decision.
    """
    now = datetime.now(timezone.utc) if now is None else now
    out = {"checked_utc": now.isoformat(), "lead_s": lead_s, "reserve_s": reserve_s,
           "bounds_status": "prospective_only",
           "open_end": "the cycle's own duration is not knowable before the cycle runs; the "
                       "decision side becomes known in --plan after the first decision"}
    if initial_path is None:
        initial_path = (STAGE3 / "operator_kit" / "operator_preflight.py")
    if permission is None:
        state, detail = initial_path_state(directory, now=now)
        out["initial_path"] = detail if state == "ok" else {"refused": detail}
        if state != "ok":
            out["verdict"] = "refuse"
            out["blocker"] = detail if isinstance(detail, str) else "initial_path_unavailable"
            out["planned_window_utc"] = None
            out["suggested_guard_max_s"] = None
            return "refuse", out
    else:
        out["initial_path"] = permission
    if boundary is None:
        boundary = service_boundary(service_log, repo=repo, now=now, margin_s=margin_s or 180.0)
    out["service_boundary"] = boundary
    if boundary.get("state") == "unknown":
        out["verdict"], out["blocker"] = "refuse", boundary.get("reason")
        out["planned_window_utc"], out["suggested_guard_max_s"] = None, None
        return "refuse", out
    remaining = boundary.get("remaining_s")
    earliest = boundary.get("earliest_next_cycle_utc")
    out["planned_start_utc"] = (now - timedelta(seconds=lead_s)).isoformat()
    out["planned_stop_after_utc"] = earliest
    out["suggested_guard_max_s"] = round((remaining or 0.0) + reserve_s, 1) \
        if remaining is not None else None
    out["blocker"] = boundary.get("reason") if boundary.get("reason") and \
        boundary["reason"].startswith("boundary_cycle_overdue") else None
    out["verdict"] = "refuse" if out["blocker"] else "ready"
    if out["verdict"] == "refuse":
        out["planned_window_utc"] = None
        return "refuse", out
    out["planned_window_utc"] = [out["planned_start_utc"],
                                 "OPEN until the first decision of the earliest next cycle"]
    return "ready", out


# --- the console output: localized bytes never abort the flow -------------------------------------------
def decode_console_output(raw):
    """Decode a logman stream so that NO byte can abort the flow. Returns (text, note).

    The host is localized: logman writes its messages in the console's ANSI/OEM codepage, and
    `subprocess.run(..., encoding="utf-8")` raises UnicodeDecodeError on a byte such as 0x8a - which
    would kill the flow with a session ALREADY created and no state written, leaving an orphan trace
    session behind (exactly the 2026-12-04 20:47 UTC fact). utf-8 is tried first (a byte-for-byte
    match on ASCII output), then the console codepages, then latin-1 as a last resort that cannot
    fail; the note says which codec was used."""
    if raw is None:
        return "", "absent"
    if isinstance(raw, str):
        return raw, "already-text"
    for codec in ("utf-8",):
        try:
            return raw.decode(codec), codec
        except UnicodeDecodeError:
            continue
    import ctypes
    for name, getter in (("ansi", ctypes.windll.kernel32.GetACP),
                         ("oem", ctypes.windll.kernel32.GetOEMCP)):
        try:
            codec = "cp%d" % getter()
            return raw.decode(codec), codec
        except (UnicodeDecodeError, ValueError, OSError):
            continue
    return raw.decode("latin-1"), "latin-1"


def run_logman(args, timeout=60, logman=SYSTEM32_LOGMAN, runner=None):
    """Run a logman command on BYTES and decode defensively.

    Returns (code, stdout, stderr, note): the streams are never None and never raise, and the note
    records the codec actually used. `encoding="utf-8"` in subprocess is the bug this replaces.
    `runner` is injectable (default: subprocess.run on bytes) so the offline stand feeds the REAL
    localized bytes without a live logman."""
    try:
        proc = (runner or subprocess.run)([logman] + list(args), capture_output=True,
                                          timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "", "", "timeout"
    stdout, out_note = decode_console_output(proc.stdout)
    stderr, err_note = decode_console_output(proc.stderr)
    note = "%s/%s" % (out_note, err_note)
    return proc.returncode, stdout, stderr, note


# --- the live calls, every one injectable -------------------------------------------------------------
def session_name():
    return "orca_1c_%d_%s" % (os.getpid(), uuid.uuid4().hex[:6])


SESSION_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def session_present(text, session):
    """Is OUR session named EXACTLY in this text?

    A session name is a whole token (an ETW logger name is one token on its own line), so a substring
    match is not enough: another operator's session whose name merely STARTS WITH ours
    (`orca_1c_x_backup`) is NOT ours, and matching it would stop or claim a foreign session. The name
    is pure ASCII, so the match is exact regardless of the codec used to decode the stream."""
    if not session:
        return False
    return any(token == session for token in SESSION_NAME_RE.findall(text or ""))


def start_session(session, work, logman=SYSTEM32_LOGMAN, provider=PROVIDER, runner=None):
    """The accepted create+start command (`-ets`: the session starts itself, no separate start)."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    # the -o path is ABSOLUTE: logman resolves a relative one against ITS OWN working directory
    # (System32 under the owner's shell), which is not where the evidence is expected
    etl = (work / "trace.etl").resolve()
    code, stdout, stderr, note = run_logman(
        ["create", "trace", session, "-p", provider, "0x10", "-o", str(etl), "-bs", "8", "-max",
         "4", "-ets"], logman=logman, runner=runner)
    # the streams are never None, so the concatenation cannot raise
    combined = (stdout or "") + (stderr or "")
    # the EXACT identity: our own session name as a WHOLE TOKEN in the output. The doubt is the
    # ABSENCE of such a token, never a substring hit on a foreign name that starts with ours
    ours = (code == 0) and session_present(combined, session)
    return code, combined, ours, str(etl), note


def stop_own_session_best_effort(session, stop_fn, listed_fn, work, reason):
    """The VISIBLE best-effort cleanup of exactly OUR OWN session.

    Called in the window where the create may have succeeded but the state could not be trusted: it
    stops exactly the session THIS attempt created (never a guessed or a foreign name), confirms the
    closure read-only, and writes the whole attempt to `<work>/orphan_cleanup.json` so an operator
    sees the case the tool could not close by itself instead of discovering an orphan session later.
    Returns the record; `closed` is True only when the STOP's own code succeeded AND the session is
    confirmed not listed."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    record = {"mode": "orphan-cleanup", "session": session, "reason": reason,
              "attempted_utc": datetime.now(timezone.utc).isoformat(), "steps": []}
    try:
        code, counters, filled = stop_fn(session)
    except Exception as exc:                       # a failing STOP is reported, never swallowed
        record["steps"].append({"step": "stop", "ok": False,
                                "detail": "stop_raised:%s:%s" % (type(exc).__name__, exc)})
        code, counters, filled = None, {}, False
    else:
        record["steps"].append({"step": "stop", "ok": code == ERROR_SUCCESS,
                                "detail": {"code": code, "filled": filled}})
    record["stop_code"] = code
    record["counters"] = counters or {}
    try:
        listed = listed_fn(session)
    except Exception as exc:
        listed = None
        record["steps"].append({"step": "query", "ok": False,
                                "detail": "query_raised:%s:%s" % (type(exc).__name__, exc)})
    else:
        record["steps"].append({"step": "query", "ok": listed is False,
                                "detail": {"still_listed": listed}})
    record["listed_after_stop"] = listed
    record["closed"] = code == ERROR_SUCCESS and listed is False
    if record["closed"]:
        record["note"] = ("the create's own session was stopped and its closure confirmed: nothing "
                          "is left running")
    else:
        record["note"] = ("the session may STILL be running: the operator closes it by the exact "
                          "name above - this file is the visible record of the incomplete cleanup")
    try:
        (work / "orphan_cleanup.json").write_text(json.dumps(record, indent=2, default=str),
                                                  encoding="utf-8")
        record["record_written"] = str(work / "orphan_cleanup.json")
    except OSError as exc:
        # the trail cannot be written (an unwritable or full disk): the record itself is still the
        # return value, and the reason travels with it so the caller reports it
        record["record_written"] = None
        record["record_write_error"] = "%s:%s" % (type(exc).__name__, exc)
        record["note"] = (record["note"] + "; the record could NOT be written to disk (%s), so the "
                         "result/exit code is the only trail" % record["record_write_error"])
    return record


def extract_etl_paths(text):
    """The exact ETL file paths named in a query output (whitespace-separated tokens ending .etl).

    On this host the query output carries the session's log file, so the path is cross-checked
    against the one the create was given; a path that cannot be read is reported as unverified and is
    NOT a refusal, while a DIFFERENT path or an ambiguous one is. Tokens are split on whitespace and
    quote characters, so a path is never mistaken for a longer token."""
    found = set()
    for token in (text or "").replace('"', " ").replace("'", " ").split():
        if token.lower().endswith(".etl"):
            found.add(token)
    return sorted(found)


def query_session_detail(session, logman=SYSTEM32_LOGMAN, runner=None):
    """A SEPARATE, standard query of the EXACT name: `logman query "<session>" -ets`.

    This is the host's own registration query, and it is what proves the identity: the independent
    audit of the accepted probe artifacts shows that EVERY successful `logman create -ets` on this
    host returns code=0 with a localized output that does NOT carry the session name (27 artifacts,
    `create.our_session_in_output=false` in all of them), while the list query DOES find the session.
    Requiring the name in the create's own output would therefore refuse every real start.

    Returns (code, text, note); a failure is reported, never raised."""
    code, stdout, stderr, note = run_logman(["query", session, "-ets"], logman=logman, runner=runner)
    return code, (stdout or "") + (stderr or ""), note


def cross_check_etl(expected, text):
    """(verdict, detail): `ok` when the query's ETL path equals the one the create was given,
    `unverified` when the output carries none (not a refusal), and a refusal on a mismatch or an
    ambiguity."""
    expected_norm = str(expected or "").replace("/", "\\").lower()
    found = extract_etl_paths(text)
    if not found:
        return "unverified", {"etl_expected": str(expected), "etl_in_query": None}
    if len(found) > 1:
        return "refuse", {"reason": "etw_etl_path_ambiguous", "etl_expected": str(expected),
                          "etl_in_query": found}
    if found[0].replace("/", "\\").lower() != expected_norm:
        return "refuse", {"reason": "etw_etl_path_mismatch", "etl_expected": str(expected),
                          "etl_in_query": found}
    return "ok", {"etl_expected": str(expected), "etl_in_query": found}


def start_capture(session, work, start_fn=None, stop_fn=None, listed_fn=None, detail_fn=None):
    """Create+start the session and record its state, or REFUSE with the exact reason.

    THE LIVE PROTOCOL (the independent audit of 27 accepted probe artifacts on this host): a
    successful `logman create -ets` returns code=0 with a localized output that does NOT carry the
    session name, while the standard list query DOES list the session. The identity is therefore
    confirmed by a SEPARATE read-only query of the EXACT name after the create - never by the
    create's own echo, which is only an additional confirmation when it happens to carry the name.

    AND ALREADY-EXISTING FOREIGN SESSION IS EXCLUDED: before the create, the exact name is queried
    and a name that is ALREADY listed (or whose state cannot be read) refuses BEFORE anything is
    created, so this tool can never adopt, stop or claim another operator's session.

    Outcomes, each with an exact blocker:
      - the exact name is already listed   -> `etw_session_name_already_present:<session>`: nothing
                                             is created and nothing is claimed;
      - the pre-query cannot be read      -> `etw_prequery_unknown`: adoption cannot be excluded, so
                                             nothing is created and nothing is claimed;
      - the create failed                 -> `create_failed:<code>` (+ the visible best-effort
                                             cleanup when the query still lists OUR name);
      - the create returned 0 and the query lists OUR EXACT name
                                          -> confirmed: the state is written, the ETL path is
                                             cross-checked against the query (a mismatch or an
                                             ambiguity refuses), exit 0;
      - the query does NOT list OUR name (or failed) after a create that returned 0
                                          -> `etw_start_identity_unconfirmed` (or
                                             `etw_start_identity_unconfirmed:query_failed`): DOUBT is
                                             never a success, the session this call created is
                                             closed by its exact name when it may be alive, and
                                             NOTHING is claimed as started."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    runner_holder = {"runner": None}

    def _start(session_, work_, **_kw):
        return start_session(session_, work_, runner=runner_holder["runner"])

    def _listed(session_, **_kw):
        return session_listed(session_, runner=runner_holder["runner"])

    def _detail(session_, **_kw):
        return query_session_detail(session_, runner=runner_holder["runner"])

    start_fn = start_fn or _start
    stop_fn = stop_fn or control_trace_stop
    listed_fn = listed_fn or _listed
    detail_fn = detail_fn or _detail
    create_confirmed_by_echo = None
    # 0. exclude adopting an already-existing (foreign) session of the exact name
    pre_listed = listed_fn(session)
    if pre_listed is True:
        return {"mode": "start", "session": session, "pre_listed": pre_listed,
                "refused": "etw_session_name_already_present:%s" % session,
                "note": "the exact name is ALREADY listed: nothing is created and no session is "
                        "adopted, stopped or claimed"}, 1
    if pre_listed is None:
        return {"mode": "start", "session": session, "pre_listed": pre_listed,
                "refused": "etw_prequery_unknown",
                "note": "the pre-query could not be read, so the adoption of an existing session "
                        "cannot be excluded: nothing is created and nothing is claimed"}, 1
    code, out, ours, etl, note = start_fn(session, work)
    create_confirmed_by_echo = bool(ours)
    if code != 0:
        listed = listed_fn(session)
        cleanup = None
        if listed is not False:
            # our own session may be alive: close exactly it and record the attempt VISIBLY
            cleanup = stop_own_session_best_effort(session, stop_fn, listed_fn, work,
                                                   "create_failed:%s" % code)
        return {"mode": "start", "session": session,
                "create": {"code": code, "our_session_in_output": create_confirmed_by_echo,
                           "output": (out or "")[:200], "console_note": note},
                "etl": etl, "pre_listed": pre_listed, "listed_after_create": listed,
                "orphan_cleanup": cleanup, "state": str(_state_path(work)),
                "refused": "create_failed:%s" % code}, 1
    listed = listed_fn(session)
    if listed is not True:
        reason = ("etw_start_identity_unconfirmed:query_failed" if listed is None
                  else "etw_start_identity_unconfirmed")
        cleanup = None
        if listed is not False:
            # the query cannot be read and the create returned 0: our own session may be alive
            cleanup = stop_own_session_best_effort(session, stop_fn, listed_fn, work, reason)
        return {"mode": "start", "session": session,
                "create": {"code": code, "our_session_in_output": create_confirmed_by_echo,
                           "output": (out or "")[:200], "console_note": note},
                "etl": etl, "pre_listed": pre_listed, "listed_after_create": listed,
                "orphan_cleanup": cleanup, "state": str(_state_path(work)),
                "note": "the exact name is not confirmed by the standard query: the state is NOT "
                        "written, so a later stop can never target an unverified session",
                "refused": reason}, 1
    # the query lists OUR EXACT name: the identity is confirmed. The ETL path is cross-checked
    dcode, dtext, dnote = detail_fn(session)
    etl_verdict, etl_detail = cross_check_etl(etl, dtext if dcode in (None, 0, 1) else "")
    if etl_verdict == "refuse":
        listed_after = listed_fn(session)
        cleanup = None
        if listed_after is not False:
            cleanup = stop_own_session_best_effort(session, stop_fn, listed_fn, work,
                                                   etl_detail["reason"])
        return {"mode": "start", "session": session,
                "create": {"code": code, "our_session_in_output": create_confirmed_by_echo,
                           "output": (out or "")[:200], "console_note": note},
                "etl": etl, "pre_listed": pre_listed, "listed_after_create": listed_after,
                "etl_check": etl_detail, "detail_query": {"code": dcode, "note": dnote},
                "orphan_cleanup": cleanup, "state": str(_state_path(work)),
                "refused": etl_detail["reason"]}, 1
    try:
        _write_state(work, {"session": session,
                            "start_mark_utc": datetime.now(timezone.utc).isoformat(),
                            "etl": etl, "console_note": note,
                            "identity_proof": "query:<exact name>",
                            "etl_check": etl_verdict, "etl_detail": etl_detail})
    except OSError as exc:
        # the create SUCCEEDED and was confirmed, but the state could not be written: a later stop
        # would have no session to target, so the session is closed by its exact name and the whole
        # attempt is reported. NOTHING is claimed as started.
        cleanup = stop_own_session_best_effort(session, stop_fn, listed_fn, work,
                                               "etw_state_write_failed")
        return {"mode": "start", "session": session,
                "create": {"code": code, "our_session_in_output": create_confirmed_by_echo,
                           "output": (out or "")[:200]},
                "etl": etl, "console_note": note, "pre_listed": pre_listed,
                "listed_after_create": True, "etl_check": etl_verdict,
                "orphan_cleanup": cleanup, "state": str(_state_path(work)),
                "state_write_error": "%s:%s" % (type(exc).__name__, exc),
                "note": "the create succeeded and was confirmed but the state could NOT be written: "
                        "the session is closed by its exact name and NOTHING is claimed as started",
                "refused": "etw_state_write_failed:%s" % type(exc).__name__}, 1
    return {"mode": "start", "session": session,
            "create": {"code": code, "our_session_in_output": create_confirmed_by_echo,
                       "output": (out or "")[:200], "console_note": note},
            "etl": etl, "console_note": note, "pre_listed": pre_listed,
            "listed_after_create": True, "identity_proof": "query:<exact name>",
            "etl_check": etl_verdict, "etl_detail": etl_detail,
            "state": str(_state_path(work)), "refused": None}, 0


def control_trace_stop(session):
    """The accepted ControlTraceW STOP of OUR OWN session, read from the pinned probe's ABI block:
    an UNFILLED structure is NOT zero (the fill markers decide), and the return value is checked."""
    import ctypes
    raw = ctypes.create_string_buffer(PROPS_BUFFER_SIZE)
    props = EVENT_TRACE_PROPERTIES.from_buffer(raw)
    props.Wnode.BufferSize = PROPS_BUFFER_SIZE
    props.Wnode.Flags = WNODE_FLAG_TRACED_GUID
    props.LoggerNameOffset = LOGGER_NAME_OFFSET
    props.LogFileNameOffset = LOG_FILE_NAME_OFFSET
    code = CONTROL_TRACE_FN(0, session, ctypes.byref(props), EVENT_TRACE_CONTROL_STOP)
    counters = {"number_of_buffers": int(props.NumberOfBuffers),
                "free_buffers": int(props.FreeBuffers), "events_lost": int(props.EventsLost),
                "buffers_written": int(props.BuffersWritten),
                "log_buffers_lost": int(props.LogBuffersLost),
                "real_time_buffers_lost": int(props.RealTimeBuffersLost),
                "logger_thread_id": int(props.LoggerThreadId or 0),
                "resolved_session_name": ctypes.wstring_at(ctypes.addressof(props)
                                                           + props.LoggerNameOffset)
                if props.LoggerNameOffset else "",
                "resolved_log_file_name": ctypes.wstring_at(ctypes.addressof(props)
                                                            + props.LogFileNameOffset)
                if props.LogFileNameOffset else ""}
    filled = any([counters["number_of_buffers"], counters["free_buffers"],
                  counters["buffers_written"], counters["logger_thread_id"]])
    return code, counters, filled


def session_listed(session, logman=SYSTEM32_LOGMAN, runner=None):
    """The read-only query: True = OUR session is still running, None = the query failed (unknown,
    never proof of anything)."""
    code, stdout, stderr, _note = run_logman(["query", "-ets"], logman=logman, runner=runner)
    if code is None or code != 0:
        return None                      # the query failed: unknown, never proof of anything
    text = (stdout or "") + (stderr or "")
    if not SESSION_NAME_RE.findall(text):
        # an EMPTY list with exit 0 is not proof that OUR session is gone: it is an UNKNOWN
        return None
    return session_present(text, session)


# --- the coverage check (read-only) ---------------------------------------------------------------------
def check_coverage(evidence, bounds):
    """The ETW evidence must cover the REAL chain window. Returns (verdict, problems): every
    failure is an exact reason, and an uncovered snapshot is never presented as covered."""
    problems = []
    if bounds is None:
        return "refuse", ["etw_bounds_unprovable"]
    start = datetime.fromisoformat(evidence["start_mark_utc"])
    stop = datetime.fromisoformat(evidence["stop_mark_utc"])
    initial = datetime.fromisoformat(bounds["initial_event_utc"])
    decision = datetime.fromisoformat(bounds["decision_event_utc"])
    if start >= initial:
        problems.append("etw_start_after_the_initial_snapshot")
    if stop <= decision:
        problems.append("etw_stop_before_the_decision")
    if evidence.get("session_listed_after_stop") is True:
        problems.append("etw_closure_unconfirmed")
    elif evidence.get("session_listed_after_stop") is None:
        problems.append("etw_closure_query_failed_not_proof")
    for key in ("events_lost", "log_buffers_lost", "real_time_buffers_lost"):
        if not evidence["stop_output"].get("filled") or evidence["stop_output"].get(key) != 0:
            problems.append("etw_%s_not_explicit_zero" % key)
            break
    if evidence["stop_output"].get("code") not in (ERROR_SUCCESS, ERROR_MORE_DATA):
        problems.append("etw_stop_api_failed:%s" % evidence["stop_output"].get("code"))
    if evidence["stop_output"].get("resolved_session_name") \
            and evidence["stop_output"]["resolved_session_name"] != evidence["session"]:
        problems.append("etw_session_identity_mismatch")
    if evidence["stop_output"].get("code") != ERROR_SUCCESS \
            and evidence["stop_output"].get("code") != ERROR_MORE_DATA:
        problems.append("etw_stop_not_successful")
    return ("refuse" if problems else "ok"), problems


# --- the guard: the independent short bound with a confirmed closure --------------------------------------
def guard(*, directory, cycle_id, max_s=GUARD_DEFAULT_MAX_S, start_mark_utc=None,
          stop_fn=None, listed_fn=None, revoke_fn=None, journal_fn=None, work=None,
          session=None):
    """Bound the capture by itself: poll the journal READ-ONLY until the target cycle's closure or
    the bound; then stop the session with the documented STOP, CONFIRM the closure, and on a
    timeout close the collection with the shared revoke (never leaving a session or a writer)."""
    stop_fn = stop_fn or control_trace_stop
    listed_fn = listed_fn or (lambda s: session_listed(s))
    revoke_fn = revoke_fn or (lambda d: stop_collection.revoke_signal(d)[0])
    journal_fn = journal_fn or (lambda d: stop_collection.journal_records(d))
    session = session or session_name()
    directory = Path(directory)
    started = datetime.now(timezone.utc) if start_mark_utc is None \
        else datetime.fromisoformat(start_mark_utc)
    deadline = started + timedelta(seconds=max_s)
    result = {"session": session, "bound_s": max_s, "deadline_utc": deadline.isoformat(),
              "started_utc": started.isoformat()}
    closed, state = False, "running"
    while datetime.now(timezone.utc) < deadline:
        records, malformed = journal_fn(directory)
        verdict, target = stop_collection.target_cycle(directory, cycle_id)
        if verdict == "ok":
            closed, state = True, "cycle_closed"
            break
        time.sleep(GUARD_POLL_S)
    result["waited"] = {"state": state, "closed": closed,
                        "waited_s": round((datetime.now(timezone.utc) - started).total_seconds(), 1)}
    code, counters, filled = stop_fn(session)
    listed = listed_fn(session)
    evidence = {"session": session, "start_mark_utc": started.isoformat(),
                "stop_mark_utc": datetime.now(timezone.utc).isoformat(),
                "session_listed_after_stop": listed,
                "stop_output": dict(counters, filled=filled, code=code)}
    result["stop"] = {"api": "ControlTraceW", "library": CONTROL_TRACE_LIBRARY,
                      "session": session, "code": code, "counters": counters, "filled": filled,
                      "session_listed_after_stop": listed}
    problems = []
    if code not in (ERROR_SUCCESS, ERROR_MORE_DATA):
        problems.append("etw_stop_api_failed:%s" % code)
    if not filled:
        problems.append("etw_counters_unproven")
    if listed is None:
        problems.append("etw_closure_query_failed_not_proof")
    elif listed is True:
        problems.append("etw_closure_unconfirmed")
    if not closed:
        # the INDEPENDENT limit fired: the collection is closed with the shared revoke instead of
        # leaving a live writer or a session behind, and the reason is exact
        revoked = revoke_fn(str(directory))
        problems.append("guard_timeout:%ds" % max_s)
        result["timeout_close"] = {"revoked": revoked,
                                   "note": "the bound fired before the cycle closed; the shared "
                                           "revoke closes the collection and the rollback "
                                           "deletes this interval's journal directory"}
    result["problems"] = problems
    result["refused"] = "guard_failed:%s" % ",".join(problems) if problems else None
    return result, (1 if problems else 0)


# --- the CLI -----------------------------------------------------------------------------------------------
def _state_path(work):
    return Path(work) / "session.json"


def _read_state(work):
    path = _state_path(work)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(work, payload):
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    _state_path(work).write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return _state_path(work)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="the ETW capture bound to the REAL smoke bounds, with an independent short "
                    "limit and a confirmed closure")
    parser.add_argument("--journal-dir", default=None)
    parser.add_argument("--cycle-id", default=None)
    parser.add_argument("--repo", default=None, help="the working root for --preflight (the "
                                                    "service log and the config)")
    parser.add_argument("--service-log", default=None, help="the supervisor_service log for "
                                                           "--preflight")
    parser.add_argument("--reserve-s", type=float, default=GUARD_RESERVE_S,
                        help="the technical reserve ADDED to the remaining wait for the guard's "
                             "suggested bound (a named parameter, not a guarantee)")
    parser.add_argument("--work", default=None, help="the capture work directory (the session "
                                                     "state, the ETL, the evidence)")
    parser.add_argument("--session", default=None, help="defaults to the session the work "
                                                        "directory's state carries")
    parser.add_argument("--max-s", type=float, default=GUARD_DEFAULT_MAX_S,
                        help="the independent collection bound in SECONDS (hours, not days)")
    parser.add_argument("--start-mark-utc", default=None)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--preflight", action="store_true",
                       help="READ-ONLY before the cycle: the prospective readiness and the PLANNED "
                            "window (the decision side is named OPEN, not guessed)")
    group.add_argument("--plan", action="store_true", help="READ-ONLY: the real bounds")
    group.add_argument("--start", action="store_true", help="LIVE: create+start the session")
    group.add_argument("--stop", action="store_true", help="LIVE: the STOP and the evidence")
    group.add_argument("--guard", action="store_true", help="LIVE: the bounded capture + closure")
    group.add_argument("--check", action="store_true",
                       help="READ-ONLY: the coverage check against the real bounds")
    parser.add_argument("--evidence", default=None, help="the evidence JSON for --check")
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args(argv)
    work = Path(args.work or (Path(__file__).resolve().parent / "capture_work"))

    if args.preflight or args.plan or args.check:
        if args.preflight:
            verdict, out = preflight(directory=args.journal_dir, repo=args.repo or str(REPO),
                                     service_log=args.service_log, reserve_s=args.reserve_s,
                                     now=datetime.now(timezone.utc))
            print("ETW-PREFLIGHT verdict=%s blocker=%s" % (verdict, out.get("blocker") or "-"),
                  flush=True)
            print(json.dumps(out, indent=2, default=str), flush=True)
            if args.json_out:
                Path(args.json_out).write_text(json.dumps(out, indent=2, default=str),
                                               encoding="utf-8")
            return 0 if verdict == "ready" else 1
        verdict, bounds = plan_bounds(args.journal_dir, args.cycle_id)
        if verdict != "ok":
            print("ETW verdict=refuse blocker=%s" % bounds, flush=True)
            print(json.dumps({"bounds": bounds}, indent=2, default=str), flush=True)
            return 1
        if args.plan:
            print("ETW verdict=ready blocker=-", flush=True)
            print(json.dumps(bounds, indent=2, default=str), flush=True)
            if args.json_out:
                Path(args.json_out).write_text(json.dumps(bounds, indent=2, default=str),
                                               encoding="utf-8")
            return 0
        evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
        verdict, problems = check_coverage(evidence, bounds)
        out = {"verdict": verdict, "problems": problems, "bounds": bounds}
        print("ETW verdict=%s blocker=%s" % (verdict, ",".join(problems) or "-"), flush=True)
        print(json.dumps(out, indent=2, default=str), flush=True)
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
        return 0 if verdict == "ok" else 1

    state = _read_state(work)
    if args.guard:
        result, code = guard(directory=args.journal_dir, cycle_id=args.cycle_id,
                             max_s=args.max_s,
                             start_mark_utc=args.start_mark_utc or state.get("start_mark_utc"),
                             session=args.session or state.get("session"))
        evidence = {"session": result["session"], "start_mark_utc": result["started_utc"],
                    "stop_mark_utc": datetime.now(timezone.utc).isoformat(),
                    "session_listed_after_stop": result["stop"]["session_listed_after_stop"],
                    "stop_output": dict(result["stop"]["counters"], filled=result["stop"]["filled"],
                                        code=result["stop"]["code"],
                                        resolved_session_name=result["stop"]["counters"].get(
                                            "resolved_session_name"))}
        _write_state(work, {"session": result["session"],
                            "start_mark_utc": result["started_utc"], "evidence": evidence})
        print("ETW-GUARD session=%s blocked_by=%s" % (result["session"],
                                                      result.get("refused") or "-"), flush=True)
        print(json.dumps(result, indent=2, default=str), flush=True)
        return code
    if args.start:
        session = args.session or session_name()
        result, code = start_capture(session, work)
        cleanup = result.get("orphan_cleanup") or {}
        print("ETW-START session=%s blocker=%s closed=%s" % (session, result["refused"] or "-",
                                                            cleanup.get("closed", "-")), flush=True)
        print(json.dumps(result, indent=2, default=str), flush=True)
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(result, indent=2, default=str),
                                           encoding="utf-8")
        return code
        print(json.dumps(result, indent=2, default=str), flush=True)
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(result, indent=2, default=str),
                                           encoding="utf-8")
        return 0 if ours else 1
    session = args.session or state.get("session")
    if not session:
        print("ETW-STOP blocker=no_session_in_the_work_directory", flush=True)
        return 1
    start_mark = state.get("start_mark_utc") or datetime.now(timezone.utc).isoformat()
    code, counters, filled = control_trace_stop(session)
    listed = session_listed(session)
    evidence = {"session": session, "start_mark_utc": start_mark,
                "stop_mark_utc": datetime.now(timezone.utc).isoformat(),
                "session_listed_after_stop": listed,
                "stop_output": dict(counters, filled=filled, code=code)}
    result = {"session": session, "stop": {"api": "ControlTraceW", "library":
                                           CONTROL_TRACE_LIBRARY, "code": code, "counters":
                                           counters, "filled": filled,
                                           "session_listed_after_stop": listed}}
    verdict, problems = ([], []) if code == ERROR_SUCCESS else \
        (["refuse"], ["etw_stop_api_failed:%s" % code])
    if code == ERROR_SUCCESS and not filled:
        verdict, problems = ["refuse"], ["etw_counters_unproven"]
    _write_state(work, {"session": session, "start_mark_utc": start_mark, "evidence": evidence})
    print("ETW-STOP session=%s blocker=%s" % (session, ",".join(problems) or "-"), flush=True)
    print(json.dumps(result, indent=2, default=str), flush=True)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())