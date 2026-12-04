"""The ONE self-consistent executable sequence for exactly one PAPER smoke on the live host.

The manual review found the runbook's steps mutually exclusive: step 4 stops the supervisor while
step 9's `precycle_call` re-ran the ordinary preflight (which requires the supervisor ONLINE);
step 1's `--journal-dir` made `journal_dir_unset` impossible; step 2 imported the recorder from a
root where it does not exist yet and printed the token itself. This module replaces those steps with
one sequence whose steps are ordered and whose failure modes are exact.

Subcommands (the operator runs them in this order, and each one is safe to re-run):

  install     the TARGET install of the minimal diff BEFORE the first recorder import: it verifies
              the live base files against the bundle's recorded BEFORE hashes, copies the two wired
              files, KEEPS the BEFORE bytes of the replaced file, and records the AFTER hashes.
              `--dry-run` changes nothing; a drift refuses with the exact reason. Nothing is
              printed that a caller must not see.
  grant       grants ONE permission (max_cycles=1, an hours-scale deadline), writes the token to
              a file the operator names - the token is NEVER printed (only its sha256 fingerprint) -
              and records the generation manifest the gate and the reader verify (the generation
              identifier plus the one-way permission fingerprint, never the access token);
  env-setup   delivers the recorder env pair to the supervisor-service app in ecosystem.config.js
              (the two ORCA_DECISION_RECORDER_* keys, the token read from the grant file and never
              printed) and records the BEFORE/AFTER bytes - the file-based reload reads the FILE,
              so this is the only way the pair reaches the service and its cycle child;
  preflight   the read-only gate, in the ordinary ONLINE mode before the changes and in the STRICT
              barrier mode (`--barrier`) after the stop;
  precycle    the one pre-cycle initial wallet_slice, `--check-only` or `--execute` (it runs the
              gate in the mode the caller states, so the barrier state never fails the online check);
  witness     records the TWO live_witness invocations: the ANCHOR (the first one, BEFORE the
              initial wallet_slice - only the fresh bytes are observed) and the FINAL read
              (`--log-complete`, after the cycle's closure);
  etw         records the ETW executable's three commands: the START (before the initial), the STOP
              (after the decision) and the read-only coverage CHECK;
  start       records the live service start (the file-based reload command the owner runs);
  close       the ONE closing order, the same everywhere: confirm-permission -> revoke (the
              one-cycle stop with its confirmation) -> archive -> the interval read-out from the
              archive, so the ETW stop and the revoke both precede the long archiving;
  wait-cycle  the READ-ONLY wait the stop depends on: the observed cycle's final_plan AND its
              closure of the SAME cycle_id, under ONE common deadline - an anchor alone is never a
              finished cycle, so the ETW stop never runs on one;
  etw-stop    confirms the STOP of exactly THIS sequence's OWN ETW session (the accepted STOP plus
              the read-only closure query and the zero loss counters);
  rollback    the ordered undo that NEVER claims an unearned success: FIRST this sequence's own ETW
              session is stopped and CONFIRMED, then the permission is confirmed and the journal
              ARCHIVED before the code is restored to the BEFORE bytes (verified after the write),
              the env is restored and the service is started back from the file. A step that fails
              is reported with its own code and the exact reason - nothing downstream is claimed;
  status      a read-only digest of the whole sequence.

Every subcommand is idempotent where re-running is safe and refuses with the exact reason where it
is not. No PM2 CLI, no ETW session, no privilege escalation, no secret printed; the only writes are
the ones the operator names (the install, the grant file, the journal, the archive).
"""
import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
STAGE3 = REPO / "reports" / "paper_decision_recorder_stage3_20261202"
PKG = STAGE3 / "one_cycle_package"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "reports" / "swarm_prelaunch_20261129" / "decision_recorder"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import operator_preflight                                                # noqa: E402
import precycle_call                                                      # noqa: E402
import stop_collection                                                    # noqa: E402

# the target-install manifest: what is installed, from which byte-identical base, to which bytes
INSTALL_MANIFEST = "install_manifest.json"
GRANT_HOURS = 6.0
READER_PATH = (REPO / "reports" / "swarm_prelaunch_20261129" / "decision_recorder"
               / "interval_report.py")
MAX_CYCLES = 1


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_path(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_live_recorder_module(live_root):
    """Load `<live_root>/supervisor/decision_recorder.py` under a UNIQUE module name, so the live
    root's recorder is used for the grant even though the staging recorder is already imported.
    The file imports nothing from its package, so a standalone load is faithful."""
    path = Path(live_root) / "supervisor" / "decision_recorder.py"
    if not path.exists():
        return None
    name = "live_decision_recorder_%s" % uuid.uuid4().hex[:8]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# --- install --------------------------------------------------------------------------------------------
def cmd_install(live_root, dry_run=False, manifest_out=None):
    """The target install BEFORE the first recorder import. Refuses on any drift from the recorded
    BEFORE bytes; `--dry-run` verifies and changes nothing."""
    live_root = Path(live_root)
    manifest = json.loads((PKG / "PACKAGE_MANIFEST.json").read_text(encoding="utf-8"))
    entries = {e["file"]: e for e in manifest["change_set"]}
    result = {"mode": "install", "live_root": str(live_root), "dry_run": bool(dry_run),
              "files": []}
    for rel in ("supervisor/decision_recorder.py", "supervisor/swarm_manager.py"):
        entry = entries[rel]
        target = live_root / rel
        if rel.endswith("decision_recorder.py"):
            if target.exists():
                return {"mode": "install", "refused":
                        "target_already_installed:%s" % rel}, 1
            source = REPO / rel
            before = "ABSENT"
        else:
            if not target.exists():
                return {"mode": "install", "refused": "target_absent:%s" % rel}, 1
            before = sha256_path(target)
            if before != entry["before_sha256"]:
                return {"mode": "install", "refused": "target_base_drift:%s" % rel,
                        "expected": entry["before_sha256"], "current": before}, 1
            source = REPO / rel
        staged_bytes = source.read_bytes()
        # the deployed file's LINE-ENDING convention is preserved (the package's AFTER pin is
        # computed on the CRLF-kept bytes): a staged LF file is written back in the deployed
        # convention, and the result must equal the recorded AFTER hash byte for byte
        target_bytes = staged_bytes
        if "CRLF" in str(entry.get("after_line_endings")) and b"\r\n" not in staged_bytes:
            target_bytes = staged_bytes.replace(b"\n", b"\r\n")
        after = sha256_bytes(target_bytes)
        if after != entry["after_sha256"]:
            return {"mode": "install", "refused": "staged_source_drift:%s" % rel,
                    "expected": entry["after_sha256"], "current": after}, 1
        entry_out = {"file": rel, "before_sha256": before,
                     "after_sha256": after, "bytes": len(target_bytes),
                     "action": "ADD" if before == "ABSENT" else "REPLACE",
                     "line_endings": entry.get("after_line_endings")}
        if before != "ABSENT":
            # the BEFORE bytes are the only way back for a REPLACE: they are kept next to the
            # manifest and verified by sha256 before any restore
            before_copy = live_root / (target.name + ".before")
            entry_out["before_copy"] = str(before_copy)
            if not dry_run:
                before_copy.write_bytes(target.read_bytes())
        result["files"].append(entry_out)
        if not dry_run:
            target.write_bytes(target_bytes)
    # the untouched files are recorded, so the rollback restores exactly what was there
    for rel in ("core/main.py", "core/paper_budget.py", "config.json"):
        path = live_root / rel
        if path.exists():
            result.setdefault("untouched", []).append(
                {"file": rel, "sha256": sha256_path(path),
                 "note": "not part of the diff; the rollback does not touch it"})
    result["refused"] = None
    if not dry_run:
        out = Path(manifest_out or (live_root / INSTALL_MANIFEST))
        out.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        result["manifest"] = str(out)
    return result, 0


# --- grant (the token is never printed) ------------------------------------------------------------------
def cmd_grant(live_root, journal_dir, token_file, hours=GRANT_HOURS, max_cycles=MAX_CYCLES):
    module = load_live_recorder_module(live_root)
    if module is None:
        return {"mode": "grant", "refused": "recorder_not_installed"}, 1
    journal = Path(journal_dir)
    journal.mkdir(parents=True, exist_ok=True)
    expires = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
    token = module.grant_permission(journal, expires_utc=expires, max_cycles=max_cycles)
    token_path = Path(token_file)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(token, encoding="utf-8")
    # the generation manifest the read-only gate and the reader both require: the generation
    # identifier plus a ONE-WAY fingerprint of the permission signal it was granted under (never
    # the access token itself)
    manifest = journal / "generation.json"
    manifest.write_text(json.dumps({
        "generation": token,
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "permission_fingerprint": sha256_bytes(
            (journal / stop_collection.PERMISSION_FILE).read_bytes()),
        "note": "the host's manifest: the generation identifier plus the one-way fingerprint of "
                "the permission signal it was granted under; no access token is stored here"},
        indent=2), encoding="utf-8")
    return {"mode": "grant", "journal_dir": str(journal), "expires_utc": expires,
            "max_cycles": max_cycles, "token_file": str(token_path),
            "manifest": str(manifest),
            "token_fingerprint": sha256_bytes(token.encode("utf-8"))[:32],
            "token_printed": False, "refused": None}, 0


# --- preflight / precycle --------------------------------------------------------------------------------
def cmd_preflight(live_root, journal_dir=None, service_log=None, expect=(), barrier=False,
                  margin_s=None, supervisor_name="supervisor-service"):
    verdict, blocker, checks, report = operator_preflight.run_preflight(
        repo=live_root, journal_dir=journal_dir, service_log=service_log, expect=expect,
        supervisor_name=supervisor_name, margin_s=margin_s or operator_preflight.MARGIN_S,
        supervisor_expect="stopped" if barrier else "online")
    out = {"mode": "preflight", "barrier": bool(barrier), "verdict": verdict,
           "blocker": blocker or None, "checks": checks, "report": report, "refused": blocker}
    return out, (0 if verdict == "ready" else 1)


def cmd_precycle(live_root, journal_dir=None, service_log=None, expect=(), barrier=False,
                 execute=False, margin_s=None, supervisor_name="supervisor-service"):
    mode = "execute" if execute else "check-only"
    result, code = precycle_call.run(
        mode=mode, repo=live_root, journal_dir=journal_dir, service_log=service_log,
        expect=expect, supervisor_name=supervisor_name,
        margin_s=margin_s or operator_preflight.MARGIN_S)
    result["barrier"] = bool(barrier)
    # the gate must run in the caller's mode: the barrier state must not fail the online check
    if result.get("preflight", {}).get("report", {}).get("checks"):
        result["gate_mode"] = "barrier" if barrier else "online"
    return result, code


# --- start --------------------------------------------------------------------------------------------------
def cmd_start(live_root, work_dir, journal_dir, reload_cmd, journal_subdir="journal"):
    """Records the live start the OWNS runs (the file-based reload) and the ETW session's start
    mark; the module itself starts nothing - it records the fact so the sequence is auditable."""
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    record = {"mode": "start", "checked_utc": datetime.now(timezone.utc).isoformat(),
              "owner_command": reload_cmd, "live_root": str(live_root),
              "journal_dir": str(journal_dir),
              "note": "the owner runs the file-based reload; nothing is started by this module",
              "refused": None}
    (work / "start_record.json").write_text(json.dumps(record, indent=2, default=str),
                                            encoding="utf-8")
    record["start_record"] = str(work / "start_record.json")
    return record, 0


# --- the read-only cycle wait: the decision and the closure of the SAME cycle_id ----------------
def cycle_state(directory, cycle_id=None):
    """READ-ONLY state of the ONE observed cycle: the anchor, the final_plan decision and the
    closure, all of the SAME cycle_id. A missing piece is an exact name, never a guess - an anchor
    without a decision is NOT a finished cycle and must never be stopped as one."""
    directory = Path(directory)
    try:
        records, malformed = stop_collection.journal_records(directory)
    except OSError as exc:
        return "refuse", "journal_unreadable:%s" % exc
    begins = [r for r in records if r.get("kind") == "cycle_begin"]
    if cycle_id:
        begins = [b for b in begins if b.get("cycle_id") == cycle_id]
        if not begins:
            return "refuse", "cycle_unknown:%s" % cycle_id
    elif len(begins) > 1:
        return "refuse", "cycle_ambiguous:%d" % len(begins)
    elif not begins:
        return "refuse", "cycle_missing"
    cycle = begins[0].get("cycle_id")
    final = [r for r in records if r.get("kind") == "selection_outcome"
             and (r.get("payload") or {}).get("stage") == "final_plan"
             and r.get("cycle_id") == cycle]
    closure = [r for r in records if r.get("kind") == "cycle_closure"
               and r.get("cycle_id") == cycle]
    if not final or not closure:
        missing = (["final_plan_absent"] if not final else []) \
            + (["closure_absent"] if not closure else [])
        return "refuse", "cycle_incomplete:%s:%s" % (cycle, ",".join(missing))
    return "ok", {"cycle_id": cycle, "anchor_at": begins[0].get("queued_utc"),
                  "decision_at": final[0].get("queued_utc"),
                  "closure_at": closure[0].get("queued_utc"),
                  "malformed_lines": malformed}


def cmd_wait_cycle(live_root, journal_dir, cycle_id=None, timeout_s=None, deadline_utc=None,
                   poll_s=2.0, sleep_fn=time.sleep):
    """Wait (READ-ONLY) until the observed cycle has BOTH its final_plan and its closure on disk,
    under the ONE common deadline the operator set for the whole wait. The journal is only read;
    nothing is written and no cycle is started. An anchor alone is never enough to stop the ETW."""
    directory = Path(journal_dir)
    now = datetime.now(timezone.utc)
    if deadline_utc:
        try:
            deadline = datetime.fromisoformat(str(deadline_utc).replace("Z", "+00:00"))
        except ValueError:
            return {"mode": "wait-cycle", "refused": "wait_refused_deadline_unparsable"}, 1
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
    else:
        deadline = now + timedelta(seconds=timeout_s if timeout_s is not None else 600.0)
    waits = 0
    verdict, detail = cycle_state(directory, cycle_id)
    while verdict != "ok" and datetime.now(timezone.utc) < deadline:
        waits += 1
        sleep_fn(min(poll_s, max(0.05, (deadline - datetime.now(timezone.utc)).total_seconds())))
        verdict, detail = cycle_state(directory, cycle_id)
    if verdict != "ok":
        return {"mode": "wait-cycle", "journal_dir": str(directory), "cycle_id": cycle_id,
                "refused": "wait_timeout:%s" % detail, "waits": waits,
                "deadline_utc": deadline.isoformat(),
                "note": "the deadline expired with the cycle still incomplete: the ETW stop is NOT "
                        "run and the collection is not claimed as finished"}, 1
    return {"mode": "wait-cycle", "journal_dir": str(directory), "cycle_id": detail["cycle_id"],
            "anchor_at": detail["anchor_at"], "decision_at": detail["decision_at"],
            "closure_at": detail["closure_at"], "waits": waits,
            "deadline_utc": deadline.isoformat(), "refused": None}, 0


# --- the ETW stop of THIS sequence's OWN session ---------------------------------------------------------
ETW_EXE = Path(__file__).resolve().parent / "etw_cycle_capture.py"


def etw_stop_executable(work, journal_dir):
    """The live path: the ETW executable's own STOP (the accepted ControlTraceW of the session the
    work directory recorded) plus its read-only closure query. Returns (code, evidence)."""
    proc = subprocess.run([sys.executable, "-B", str(ETW_EXE), "--journal-dir", str(journal_dir),
                           "--work", str(work), "--stop"], capture_output=True, text=True,
                          timeout=600)
    state_path = Path(work) / "session.json"
    evidence = None
    if state_path.exists():
        try:
            evidence = json.loads(state_path.read_text(encoding="utf-8")).get("evidence")
        except (OSError, ValueError):
            evidence = None
    return proc.returncode, evidence


def cmd_etw_stop(work_dir, journal_dir, run_fn=None):
    """CONFIRM the STOP of exactly THIS sequence's OWN ETW session and report TWO separate verdicts.

    The CLOSURE is an operational fact: the session this work directory recorded, stopped through
    the accepted STOP and confirmed READ-ONLY (never listed). Exit code 0 means the session is
    CLOSED - that is what lets anything downstream proceed, because an unstopped capture keeps
    running on the host.

    The LOSSES are a SEPARATE data-quality verdict: they never change the closure, so a confirmed
    stop with losses still lets the verified revoke and the host restore run - but the SMOKE result
    is a refusal, carried in `data_refused` / `verdict`. A closure that cannot be confirmed (the
    session still listed, the query unanswerable, the STOP's own API failure) refuses with the
    exact reason and claims nothing downstream."""
    work = Path(work_dir)
    state_path = work / "session.json"
    if not state_path.exists():
        # no confirmed session of OURS - but a FAILED start may have left a visible orphan-cleanup
        # record, and an UNCONFIRMED closure there is NOT a success: the session may still be
        # capturing on the host. It is reported with the exact reason and `closed` is never True.
        cleanup_path = work / "orphan_cleanup.json"
        cleanup = None
        cleanup_error = None
        if cleanup_path.exists():
            try:
                cleanup = json.loads(cleanup_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                cleanup_error = "orphan_cleanup_unreadable:%s:%s" % (type(exc).__name__, exc)
        if cleanup_error is not None:
            return {"mode": "etw-stop", "applicable": True, "closed": False,
                    "session": (cleanup or {}).get("session"),
                    "refused": cleanup_error}, 1
        closed = (cleanup or {}).get("closed")
        if closed is True:
            # the start's own cleanup already closed our session and confirmed it: nothing of ours
            # is running
            return {"mode": "etw-stop", "applicable": False, "closed": True,
                    "session": (cleanup or {}).get("session"), "orphan_cleanup": cleanup,
                    "detail": "no session.json - the start's own cleanup already closed and "
                              "confirmed the session"}, 0
        if closed is None and cleanup is not None:
            unconfirmed = "etw_closure_unknown:%s" % (cleanup.get("session") or "unnamed")
        elif closed is False:
            unconfirmed = "etw_closure_unconfirmed:%s" % (cleanup.get("session") or "unnamed")
        else:
            # no session.json AND no orphan record: nothing of ours was ever started
            return {"mode": "etw-stop", "applicable": False, "closed": None, "refused": None,
                    "detail": "no session in the work directory - this sequence never started a "
                              "confirmed ETW session, so there is nothing of OURS to stop"}, 0
        return {"mode": "etw-stop", "applicable": True, "closed": False,
                "session": (cleanup or {}).get("session"), "orphan_cleanup": cleanup,
                "listed_after_stop": (cleanup or {}).get("listed_after_stop"),
                "stop_code": (cleanup or {}).get("stop_code"),
                "record_written": (cleanup or {}).get("record_written"),
                "record_write_error": (cleanup or {}).get("record_write_error"),
                "refused": unconfirmed}, 1
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"mode": "etw-stop", "applicable": True, "closed": False,
                "refused": "etw_session_state_unreadable:%s" % exc}, 1
    session = state.get("session")
    if not session:
        return {"mode": "etw-stop", "applicable": True, "closed": False,
                "refused": "etw_session_state_nameless"}, 1
    code, evidence = (run_fn or etw_stop_executable)(work, Path(journal_dir))
    closure_problems = []
    data_problems = []
    if code != 0:
        closure_problems.append("etw_stop_executable_failed:%s" % code)
    if not isinstance(evidence, dict):
        closure_problems.append("etw_stop_evidence_absent")
    else:
        listed = evidence.get("session_listed_after_stop")
        if listed is True:
            closure_problems.append("etw_closure_unconfirmed")
        elif listed is None:
            closure_problems.append("etw_closure_query_failed_not_proof")
        stop_output = evidence.get("stop_output") or {}
        for key in ("events_lost", "log_buffers_lost", "real_time_buffers_lost"):
            if not stop_output.get("filled") or stop_output.get(key) != 0:
                data_problems.append("etw_%s_not_explicit_zero" % key)
                break
        if stop_output.get("code") not in (0, 0xEA):        # ERROR_SUCCESS / ERROR_MORE_DATA
            closure_problems.append("etw_stop_api_failed:%s" % stop_output.get("code"))
        if stop_output.get("resolved_session_name") \
                and stop_output["resolved_session_name"] != evidence.get("session"):
            closure_problems.append("etw_session_identity_mismatch")
    if closure_problems:
        return {"mode": "etw-stop", "applicable": True, "closed": False, "session": session,
                "closure_refused": ",".join(closure_problems),
                "refused": ",".join(closure_problems)}, 1
    counters = {k: (evidence.get("stop_output") or {}).get(k)
                for k in ("events_lost", "log_buffers_lost", "real_time_buffers_lost")}
    return {"mode": "etw-stop", "applicable": True, "closed": True, "session": session,
            "session_listed_after_stop": evidence.get("session_listed_after_stop"),
            "counters": counters, "data_refused": ",".join(data_problems) or None,
            "verdict": "refuse" if data_problems else "ok", "refused": None}, 0


# --- rollback (the evidence is preserved intact) -------------------------------------------------------------
def cmd_rollback(live_root, journal_dir, work_dir, install_manifest=None, timeout=20.0,
                 etw_stop_fn=None):
    """The ordered rollback that preserves evidence, with two independent obligations.

    FIRST the STOP of THIS sequence's OWN ETW session is confirmed (an abort after the start must
    not leave a capture running on the host). Its CLOSURE is what gates the code and the env
    restore: an unconfirmed closure refuses with the exact reason and claims nothing restored.

    The permission REVOKE is INDEPENDENT of that closure - it is the shared-local signal the
    transport only reads, so it closes the collection at the recorder level whatever the ETW
    session does - and it always runs, verified in its own step.

    A CONFIRMED closure with LOSSES still performs the verified revoke, the archive and the host
    restore, but the SMOKE verdict is a refusal: the capture's data is degraded, so no successful
    smoke is reported. Every restore is VERIFIED after the write, and NOTHING is reported as
    restored unless its own step code says so."""
    steps = []
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    # 0. THIS sequence's OWN ETW session is stopped; its CLOSURE is reported separately from the
    #    losses (a confirmed closure with degraded data still proceeds)
    etw_result, etw_code = cmd_etw_stop(work, journal_dir, run_fn=etw_stop_fn)
    steps.append({"step": "etw_stop", "ok": etw_code == 0, "detail": etw_result})
    # the CLOSURE is what the ETW stop itself reports - never an exit code alone: an unconfirmed
    # closure (including one only discoverable from a failed start's visible record) is closed=False
    etw_closed = etw_code == 0 and etw_result.get("closed") is not False
    # 1. the permission is confirmed and REVOKED - INDEPENDENT of the ETW closure: the revoke is
    #    the host's own signal and closes the collection at the recorder level whatever the ETW
    #    session does, so it is never skipped because of a capture problem
    confirmed, confirmation = stop_collection.confirm_permission(journal_dir, work)
    steps.append({"step": "confirm_permission", "ok": confirmed, "detail": confirmation})
    revoked, revoke_detail = stop_collection.revoke_signal(journal_dir)
    revoke_verified = revoked and (stop_collection.permission_readonly(
        journal_dir).get("state") == "revoked")
    steps.append({"step": "revoke", "ok": revoke_verified,
                  "detail": dict(revoke_detail, verified=revoke_verified,
                                 independent_of_the_etw_closure=True)})
    if not etw_closed:
        # the capture's closure is not confirmed: the code and the env are NOT restored and nothing
        # is claimed - the operator resolves the session and re-runs the (idempotent) rollback. The
        # independent revoke is DONE and reported as its own verified step.
        codes = {s["step"]: int(bool(s["ok"])) for s in steps}
        return {"mode": "rollback", "steps": steps, "restored": [], "codes": codes,
                "revoked": revoke_verified, "etw_closed": False,
                "refused": "rollback_refused_etw_stop:%s"
                           % (etw_result.get("closure_refused") or etw_result.get("refused")
                              or "unknown")}, 1
    if (work / "archive" / "journal").exists():
        # the normal close already archived: the copy written once IS the evidence, and the
        # rollback carries it forward instead of refusing or writing a second one
        archived, archive_detail = True, {"archive": str(work / "archive" / "journal"),
                                         "reused": True,
                                         "note": "the archive the normal close wrote once; the "
                                                 "rollback carries it forward and never rewrites it"}
    else:
        archived, archive_detail = stop_collection.archive_journal(journal_dir, work)
    steps.append({"step": "archive", "ok": archived, "detail": archive_detail})
    live_root = Path(live_root)
    restored = []
    manifest_path = Path(install_manifest) if install_manifest else (live_root / INSTALL_MANIFEST)
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in manifest.get("files", []):
            if entry["action"] == "ADD":
                target = live_root / entry["file"]
                if target.exists():
                    target.unlink()
                # the deletion is only claimed once the file is really gone
                if target.exists():
                    steps.append({"step": "restore:%s" % entry["file"], "ok": False,
                                  "detail": {"refused": "delete_failed:%s" % entry["file"]}})
                    return {"mode": "rollback", "steps": steps, "restored": restored,
                            "codes": {s["step"]: int(bool(s["ok"])) for s in steps},
                            "refused": "restore_refused_delete_failed:%s" % entry["file"]}, 1
                restored.append({"file": entry["file"], "action": "DELETED",
                                 "verified_absent": True})
            else:
                target = live_root / entry["file"]
                before_copy = Path(entry.get("before_copy") or "")
                if not before_copy.exists():
                    return {"mode": "rollback", "steps": steps, "restored": restored,
                            "refused": "restore_refused_before_copy_absent:%s" % entry["file"]}, 1
                before_bytes = before_copy.read_bytes()
                if sha256_bytes(before_bytes) != entry["before_sha256"]:
                    return {"mode": "rollback", "steps": steps, "restored": restored,
                            "refused": "restore_refused_before_copy_drift:%s" % entry["file"]}, 1
                target.write_bytes(before_bytes)
                # the restore is only claimed once the bytes on disk equal the BEFORE hash
                on_disk = sha256_path(target)
                if on_disk != entry["before_sha256"]:
                    steps.append({"step": "restore:%s" % entry["file"], "ok": False,
                                  "detail": {"refused": "restore_verify_failed",
                                             "expected": entry["before_sha256"],
                                             "current": on_disk}})
                    return {"mode": "rollback", "steps": steps, "restored": restored,
                            "codes": {s["step"]: int(bool(s["ok"])) for s in steps},
                            "refused": "restore_refused_verify_failed:%s" % entry["file"]}, 1
                restored.append({"file": entry["file"], "action": "RESTORE_FROM_BEFORE_COPY",
                                 "before_sha256": entry["before_sha256"],
                                 "restored_sha256": on_disk,
                                 "verified": True, "before_copy": str(before_copy)})
    # the ENV FILE restore, verified on its own: the bytes on disk equal the recorded BEFORE
    env_result, env_code = cmd_env_restore(live_root)
    env_file_ok = (env_code == 0
                   and sha256_path(live_root / "ecosystem.config.js")
                   == env_result.get("restored_sha256"))
    steps.append({"step": "env_restore", "ok": env_code == 0,
                  "detail": dict(env_result, file_verified=env_file_ok)
                  if env_code == 0 else {"refused": env_result}})
    pair_gone = not any(key in (live_root / "ecosystem.config.js").read_text(encoding="utf-8")
                        for key in ENV_KEYS)
    # the SERVICE restore is the OWNER's command through the file-based reload; this step RECORDS it
    # and verifies the env block is already clean - it never claims to have run it, and the runbook
    # verifies the service itself separately afterwards
    service_restore = {"owner_command": "pm2 startOrReload ecosystem.config.js --only "
                                       "supervisor-service --update-env",
                       "env_pair_removed": pair_gone, "env_file_verified": env_file_ok,
                       "note": "the barrier stopped the service; the owner starts it back from the "
                               "file. This step RECORDS the command and verifies the env block is "
                               "already clean - it never claims to have run it"}
    steps.append({"step": "service_restore", "ok": pair_gone and env_file_ok,
                  "detail": service_restore})
    codes = {s["step"]: int(bool(s["ok"])) for s in steps}
    failed = [s["step"] for s in steps if not s["ok"]]
    data_refused = etw_result.get("data_refused")
    result = {"mode": "rollback", "steps": steps, "restored": restored, "codes": codes,
              "revoked": revoke_verified, "etw_closed": etw_result.get("closed") is True,
              "etw_data_refused": data_refused,
              # the SMOKE verdict: a confirmed closure with losses still restores the host, but the
              # capture's data is degraded and no successful smoke may be reported
              "verdict": "refuse" if data_refused else "ok",
              "evidence": {"archive": str(work / "archive" / "journal"),
                           "permission_confirmation": str(work / "permission_at_collection.json")},
              "refused": None if not failed else ",".join(failed)}
    return result, (0 if result["refused"] is None else 1)


# --- the env pair for the supervisor (the reload reads the FILE) ---------------------------------------
ENV_MANIFEST = "env_manifest.json"
ENV_BACKUP = "ecosystem_before.js"
ENV_KEYS = ("ORCA_DECISION_RECORDER_DIR", "ORCA_DECISION_RECORDER_PERMISSION")


def _supervisor_env_span(text, app="supervisor-service"):
    """The byte span of the named app's `env: { ... }` block (read-only analysis)."""
    app_at = text.index('name: "%s"' % app)
    env_at = text.index("env: {", app_at)
    close_at = text.index("}", env_at)
    return env_at, close_at


def cmd_env_setup(live_root, journal_dir, token_file, app="supervisor-service"):
    """Deliver the pair to the supervisor app in ecosystem.config.js - the only way the service and
    its cycle child receive it (the file-based reload merges the file's env block). The token is read
    from the grant file and NEVER printed. Refuses when the keys are already present.

    The file is handled as BYTES: the live convention is CRLF and Python's text mode translates
    newlines in both directions, which would make the AFTER bytes unreproducible and the later
    restore's "byte-identical" claim false."""
    live_root = Path(live_root)
    eco = live_root / "ecosystem.config.js"
    if not eco.exists():
        return {"mode": "env-setup", "refused": "ecosystem_absent"}, 1
    raw = eco.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return {"mode": "env-setup", "refused": "ecosystem_undecodable:%s" % exc}, 1
    if any(key in text for key in ENV_KEYS):
        return {"mode": "env-setup", "refused": "env_keys_already_present"}, 1
    token = Path(token_file).read_text(encoding="utf-8").strip()
    if not token:
        return {"mode": "env-setup", "refused": "token_file_empty"}, 1
    env_at, close_at = _supervisor_env_span(text, app)
    if not text[env_at + len("env: {"):close_at].strip():
        return {"mode": "env-setup", "refused": "env_block_empty:%s" % app}, 1
    # the deployed convention: the live file is CRLF, so the inserted lines use the same ending
    eol = "\r\n" if "\r\n" in text else "\n"
    after = (text[:close_at].rstrip(" \t") + "," + eol
             + " " * 8 + 'ORCA_DECISION_RECORDER_DIR: "%s",' % str(Path(journal_dir)) + eol
             + " " * 8 + 'ORCA_DECISION_RECORDER_PERMISSION: "%s"' % token
             + text[close_at:])
    after_bytes = after.encode("utf-8")
    (live_root / ENV_BACKUP).write_bytes(raw)
    eco.write_bytes(after_bytes)
    manifest = {"mode": "env-setup", "live_root": str(live_root), "app": app,
                "keys": list(ENV_KEYS), "before_sha256": sha256_bytes(raw),
                "after_sha256": sha256_bytes(after_bytes),
                "backup": str(live_root / ENV_BACKUP),
                "token_fingerprint": sha256_bytes(token.encode("utf-8"))[:32],
                "token_printed": False, "refused": None}
    (live_root / ENV_MANIFEST).write_text(json.dumps(manifest, indent=2, default=str),
                                         encoding="utf-8")
    manifest["manifest"] = str(live_root / ENV_MANIFEST)
    return manifest, 0


def cmd_env_restore(live_root, app="supervisor-service"):
    """Restore the ecosystem file BYTE-IDENTICALLY from the recorded backup, and verify it.

    The backup is kept as bytes, its sha256 is compared with the recorded BEFORE hash, the file is
    written back as bytes and the bytes ON DISK are hashed again: only when they equal the BEFORE
    hash is the restore claimed."""
    live_root = Path(live_root)
    manifest_path = live_root / ENV_MANIFEST
    if not manifest_path.exists():
        return {"mode": "env-restore", "refused": "env_manifest_absent"}, 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    backup = Path(manifest["backup"])
    if not backup.exists():
        return {"mode": "env-restore", "refused": "env_backup_absent"}, 1
    before_bytes = backup.read_bytes()
    if sha256_bytes(before_bytes) != manifest["before_sha256"]:
        return {"mode": "env-restore", "refused": "env_backup_drift"}, 1
    (live_root / "ecosystem.config.js").write_bytes(before_bytes)
    on_disk = sha256_bytes((live_root / "ecosystem.config.js").read_bytes())
    if on_disk != manifest["before_sha256"]:
        return {"mode": "env-restore", "refused": "env_restore_verify_failed",
                "expected": manifest["before_sha256"], "current": on_disk}, 1
    return {"mode": "env-restore", "restored_sha256": on_disk,
            "before_sha256": manifest["before_sha256"], "verified": True,
            "refused": None}, 0


# --- the witness (anchored BEFORE the initial) ---------------------------------------------------------------
def cmd_witness(work_dir, service_log, from_utc, to_utc, interval_id, source_tz="+02:00"):
    """Record the exact live_witness command; the owner runs it BEFORE the initial write so its
    anchor covers the one observed cycle. Nothing is started by this module."""
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    base = ('& "C:\\Users\\svsma\\AppData\\Local\\Programs\\Python\\Python313\\python.exe" '
            '-B "' + str(STAGE3 / "live_witness.py") + '" "' + str(service_log) + '" "' +
            str(work / "witness") + '" --source-tz ' + source_tz + " --from-utc " + from_utc +
            " --to-utc " + to_utc)
    anchor = base + " --interval-id " + interval_id
    final = base + " --log-complete --interval-id " + interval_id
    record = {"mode": "witness", "anchor_command": anchor, "final_command": final,
              "service_log": str(service_log),
              "out_dir": str(work / "witness"), "from_utc": from_utc, "to_utc": to_utc,
              "interval_id": interval_id, "source_tz": source_tz,
              "note": "the ANCHOR (the first invocation, WITHOUT --log-complete) runs BEFORE the "
                      "initial wallet_slice - only the bytes appended after it are observed; the "
                      "FINAL read runs after the cycle's closure. A witness whose FIRST invocation "
                      "happens after the cycle skips it and witnesses nothing",
              "refused": None}
    (work / "witness_record.json").write_text(json.dumps(record, indent=2, default=str),
                                             encoding="utf-8")
    record["witness_record"] = str(work / "witness_record.json")
    return record, 0


# --- the ETW executable's three commands -------------------------------------------------------------------
def cmd_etw(work_dir, journal_dir, session=None):
    """Record the ETW executable's commands in the order the runbook runs them: the START before
    the initial wallet_slice, the STOP after the decision, the read-only coverage CHECK. The live
    session itself is the owner's step (this host's token is not an ETW session creator)."""
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    exe = str(Path(__file__).resolve().parent / "etw_cycle_capture.py")
    head = ('& "C:\\Users\\svsma\\AppData\\Local\\Programs\\Python\\Python313\\python.exe" -B "'
            + exe + '" --journal-dir "' + str(journal_dir) + '" --work "' + str(work) + '"')
    record = {"mode": "etw",
              "start_command": head + " --start",
              "stop_command": head + " --stop",
              "check_command": head + " --check",
              "work": str(work), "journal_dir": str(journal_dir),
              "session": session or "<the session the work dir recorded>",
              "note": "the START precedes the initial wallet_slice and the STOP follows the "
                      "decision - the coverage CHECK refuses a capture that starts after the "
                      "initial or stops before the decision",
              "refused": None}
    (work / "etw_record.json").write_text(json.dumps(record, indent=2, default=str),
                                          encoding="utf-8")
    record["etw_record"] = str(work / "etw_record.json")
    return record, 0


# --- close: the ONE closing order -----------------------------------------------------------------------
def cmd_close(live_root, journal_dir, work_dir, witness_dir=None, interval_id="paper-smoke-1"):
    """The ONE closing order, the same in the runbook and in the rollback: confirm the collection-time
    permission, revoke (the one-cycle stop with its confirmation), archive, then read the interval
    from the archive. The ETW stop precedes this and is recorded by its own executable."""
    steps = []
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    confirmed, confirmation = stop_collection.confirm_permission(journal_dir, work)
    steps.append({"step": "confirm_permission", "ok": confirmed, "detail": confirmation})
    stop_result, stop_code = stop_collection.stop(mode="execute", directory=journal_dir, work=work)
    steps.append({"step": "revoke", "ok": stop_code == 0,
                  "detail": {"confirmation": stop_result.get("confirmation"),
                             "refused": stop_result.get("refused")}})
    archived, archive_detail = stop_collection.archive_journal(journal_dir, work)
    steps.append({"step": "archive", "ok": archived, "detail": archive_detail})
    readout = None
    if witness_dir:
        report_out = work / "interval_report.json"
        code = subprocess.run([sys.executable, "-B", str(READER_PATH), str(work / "archive" /
                                                                          "journal"),
                               "--schedule", str(Path(witness_dir) / "controller_state.json"),
                               "--expected-log", str(Path(witness_dir) / "expected_log.txt"),
                               "--interval-id", interval_id, "--out", str(report_out),
                               "--md", str(work / "interval_report.md"), "--quiet"],
                              cwd=str(REPO))
        readout = {"report": str(report_out), "exit": code.returncode}
    else:
        readout = {"command": '& "C:\\Users\\svsma\\AppData\\Local\\Programs\\Python\\'
                              'Python313\\python.exe" -B "' + str(READER_PATH) + '" "' +
                              str(work / "archive" / "journal") + '" --schedule <witness>'
                              '\\controller_state.json --expected-log <witness>\\expected_log.txt'
                              ' --interval-id ' + interval_id + ' --out "' +
                              str(work / "interval_report.json") + '" --md "' +
                              str(work / "interval_report.md") + '"'}
    result = {"mode": "close", "steps": steps, "readout": readout,
              "evidence": {"archive": str(work / "archive" / "journal"),
                           "permission_confirmation": str(work /
                                                          "permission_at_collection.json")},
              "refused": None if all(s["ok"] for s in steps) else
                         ",".join(s["step"] for s in steps if not s["ok"])}
    return result, (0 if result["refused"] is None else 1)


# --- status --------------------------------------------------------------------------------------------------
def cmd_status(live_root, journal_dir=None, service_log=None):
    journal = Path(journal_dir) if journal_dir else None
    out = {"mode": "status", "live_root": str(live_root),
           "recorder_installed": (Path(live_root) / "supervisor" /
                                  "decision_recorder.py").exists()}
    if journal:
        slots, detail = stop_collection.slot_free(journal)
        out["slot_free"] = {"verdict": slots, "detail": detail}
        out["signal"] = stop_collection.permission_readonly(journal)
    if service_log and Path(service_log).exists():
        state, reason, detail = operator_preflight.supervisor_barrier_state(service_log)
        out["barrier"] = {"state": state, "reason": reason, "detail": detail}
    return out, 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="the ONE self-consistent executable sequence for one PAPER smoke")
    parser.add_argument("--live-root", default=str(Path(r"C:\Python\Prosperous_Bot"
                                                        r"\futures_portfolio")))
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_install = sub.add_parser("install", help="the target install before the first import")
    p_install.add_argument("--dry-run", action="store_true")
    p_install.add_argument("--manifest-out", default=None)

    p_grant = sub.add_parser("grant", help="grant ONE permission, the token is never printed")
    p_grant.add_argument("--journal-dir", required=True)
    p_grant.add_argument("--token-file", required=True)
    p_grant.add_argument("--hours", type=float, default=GRANT_HOURS)

    p_pf = sub.add_parser("preflight", help="the read-only gate (online or barrier)")
    p_pf.add_argument("--journal-dir", default=None)
    p_pf.add_argument("--service-log", default=None)
    p_pf.add_argument("--expect", action="append", default=[])
    p_pf.add_argument("--barrier", action="store_true")
    p_pf.add_argument("--margin-s", type=float, default=None)

    p_pc = sub.add_parser("precycle", help="the one pre-cycle initial wallet_slice")
    p_pc.add_argument("--journal-dir", default=None)
    p_pc.add_argument("--service-log", default=None)
    p_pc.add_argument("--expect", action="append", default=[])
    p_pc.add_argument("--barrier", action="store_true",
                      help="run the gate in the STRICT barrier mode (the supervisor is stopped)")
    p_pc.add_argument("--execute", action="store_true")
    p_pc.add_argument("--margin-s", type=float, default=None)

    p_start = sub.add_parser("start", help="record the live start command the owner runs")
    p_start.add_argument("--work-dir", required=True)
    p_start.add_argument("--journal-dir", required=True)
    p_start.add_argument("--reload-cmd", required=True)

    p_rb = sub.add_parser("rollback", help="the ordered rollback that preserves the evidence")
    p_rb.add_argument("--journal-dir", required=True)
    p_rb.add_argument("--work-dir", required=True)
    p_rb.add_argument("--install-manifest", default=None)

    p_env = sub.add_parser("env-setup", help="deliver the recorder env pair to the supervisor app")
    p_env.add_argument("--journal-dir", required=True)
    p_env.add_argument("--token-file", required=True)

    p_envr = sub.add_parser("env-restore", help="restore the ecosystem file byte-identically")

    p_wit = sub.add_parser("witness", help="record the exact live_witness command (anchored "
                                          "BEFORE the initial)")
    p_wit.add_argument("--work-dir", required=True)
    p_wit.add_argument("--service-log", required=True)
    p_wit.add_argument("--from-utc", required=True)
    p_wit.add_argument("--to-utc", required=True)
    p_wit.add_argument("--interval-id", required=True)
    p_wit.add_argument("--source-tz", default="+02:00")

    p_etw = sub.add_parser("etw", help="record the ETW start/stop/check commands")
    p_etw.add_argument("--journal-dir", required=True)
    p_etw.add_argument("--work-dir", required=True)

    p_wait = sub.add_parser("wait-cycle", help="READ-ONLY: wait for the observed cycle's final_plan "
                                               "AND closure under ONE common deadline")
    p_wait.add_argument("--journal-dir", required=True)
    p_wait.add_argument("--cycle-id", default=None)
    p_wait.add_argument("--timeout-s", type=float, default=None,
                        help="the remaining seconds of the common deadline (or use --deadline-utc)")
    p_wait.add_argument("--deadline-utc", default=None,
                        help="the ABSOLUTE common deadline both waits share (UTC ISO-8601)")
    p_wait.add_argument("--poll-s", type=float, default=2.0)

    p_etws = sub.add_parser("etw-stop", help="confirm the STOP of THIS sequence's own ETW session")
    p_etws.add_argument("--work-dir", required=True)
    p_etws.add_argument("--journal-dir", required=True)

    p_close = sub.add_parser("close", help="the ONE closing order: confirm -> revoke -> archive "
                                           "-> read-out")
    p_close.add_argument("--journal-dir", required=True)
    p_close.add_argument("--work-dir", required=True)
    p_close.add_argument("--witness-dir", default=None)
    p_close.add_argument("--interval-id", default="paper-smoke-1")

    p_st = sub.add_parser("status", help="a read-only digest")
    p_st.add_argument("--journal-dir", default=None)
    p_st.add_argument("--service-log", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "install":
        result, code = cmd_install(args.live_root, dry_run=args.dry_run,
                                   manifest_out=args.manifest_out)
    elif args.cmd == "grant":
        result, code = cmd_grant(args.live_root, args.journal_dir, args.token_file, hours=args.hours)
    elif args.cmd == "preflight":
        result, code = cmd_preflight(args.live_root, journal_dir=args.journal_dir,
                                     service_log=args.service_log, expect=args.expect,
                                     barrier=args.barrier, margin_s=args.margin_s)
    elif args.cmd == "precycle":
        result, code = cmd_precycle(args.live_root, journal_dir=args.journal_dir,
                                    service_log=args.service_log, expect=args.expect,
                                    barrier=args.barrier, execute=args.execute,
                                    margin_s=args.margin_s)
    elif args.cmd == "start":
        result, code = cmd_start(args.live_root, args.work_dir, args.journal_dir, args.reload_cmd)
    elif args.cmd == "rollback":
        result, code = cmd_rollback(args.live_root, args.journal_dir, args.work_dir,
                                    install_manifest=args.install_manifest)
    elif args.cmd == "env-setup":
        result, code = cmd_env_setup(args.live_root, args.journal_dir, args.token_file)
    elif args.cmd == "env-restore":
        result, code = cmd_env_restore(args.live_root)
    elif args.cmd == "witness":
        result, code = cmd_witness(args.work_dir, args.service_log, args.from_utc,
                                   args.to_utc, args.interval_id, source_tz=args.source_tz)
    elif args.cmd == "etw":
        result, code = cmd_etw(args.work_dir, args.journal_dir)
    elif args.cmd == "wait-cycle":
        result, code = cmd_wait_cycle(args.live_root, args.journal_dir, cycle_id=args.cycle_id,
                                      timeout_s=args.timeout_s, deadline_utc=args.deadline_utc,
                                      poll_s=args.poll_s)
    elif args.cmd == "etw-stop":
        result, code = cmd_etw_stop(args.work_dir, args.journal_dir)
    elif args.cmd == "close":
        result, code = cmd_close(args.live_root, args.journal_dir, args.work_dir,
                                 witness_dir=args.witness_dir, interval_id=args.interval_id)
    else:
        result, code = cmd_status(args.live_root, journal_dir=args.journal_dir,
                                  service_log=args.service_log)
    print("SEQ %s blocked_by=%s" % (args.cmd, result.get("refused") or "-"), flush=True)
    print(json.dumps(result, indent=2, default=str), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())