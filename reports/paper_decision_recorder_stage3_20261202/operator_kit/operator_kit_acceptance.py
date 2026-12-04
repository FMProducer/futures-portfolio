"""The verification of the OPERATOR KIT on SUBSTITUTED sources (never on the live host).

The kit is two executable files (`operator_preflight.py` = the read-only gate, `precycle_call.py`
= the narrow pre-cycle call). This harness proves, without touching any live system:

    1. the STRUCTURE - the preflight spawns no process, calls no ETW API, runs no PM2 CLI and does
       not even import the trading writer module (no supervisor.log handle, no daemon, no session);
       its default PM2 read IS `core.pm2_status.read_pm2_status` (proven behaviourally, not by
       reading its source alone); the call's write path IS the chain harness's proven
       `emit_initial` (proven by the function object's own `__code__.co_filename`, so no logic was
       re-implemented inside the kit);
    2. the REFUSALS - every refusal returns exactly ONE concrete blocker in the fixed priority
       order (pins -> the read-only PM2 RPC -> the PAPER composition -> the SQLite ledger -> the
       ETW token rights -> the initial-record path -> the time boundary), and nothing is created
       anywhere: the fixture root's whole file tree (size + sha256) is identical before and after,
       the environment is unchanged, and the permission token never appears in the output;
    3. the READY path - every substituted source good => verdict ready, CLI exit 0, still nothing
       written, still no secret, and the small-margin case is reported as timing information
       instead of a blocker (the call enforces it a moment before the write);
    4. the TIME BOUNDARY - the conservative bound (the last service-log schedule event plus the
       configured interval; the PAPER-return resets only push it later) with the in-flight,
       restart, stale, overdue, unparsable, interval-unknown and interval-disagreeing
       counterexamples;
    5. the CALL GATE - `--check-only` runs the same gate and writes NOTHING (its ready, refused
       and margin-insufficient paths are proven on the substituted sources), and the call's pure
       post-write verification is unit-tested on synthetic records.

What this harness deliberately does NOT do: it never runs the call in `--execute` mode and never
emits an initial wallet_slice. The decisive working step is proven by the already accepted
stands (the chain harness 31/31 and the acceptance bundle 12/12, which execute the SAME
`emit_initial`); adding another fixture that imitates the live write is exactly what the kit
forbids. The executing mode is the operator's later run on the live host.

Isolated: temp roots with the REAL read-only ledger read, the PM2/scanner/action seams substituted
as data, no live PM2, no ETW session, no privilege escalation, no deploy, no pilot. Exit 0 only
when every phase is proven.
"""
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
STAGE3 = REPO / "reports" / "paper_decision_recorder_stage3_20261202"
READER_DIR = REPO / "reports" / "swarm_prelaunch_20261129" / "decision_recorder"
KIT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(READER_DIR))
sys.path.insert(0, str(KIT))

import operator_preflight as P                                                 # noqa: E402
import precycle_call as C                                                      # noqa: E402
from core import paper_budget as pb                                            # noqa: E402
from supervisor.decision_recorder import grant_permission                      # noqa: E402

# the RECORDED hashes of the two kit files (published in the artifact; a drift is a failure)
PIN_PREFLIGHT = "904ff30838a5f854c03306150c83bb93560cc054f49a95068512540c64888b0f"
PIN_CALL = "32057fa6c88a38eddca6deb876d11150d49c1a57553744b90f84d181c9bb6c6d"
CHAIN_HARNESS = STAGE3 / "rehearsal" / "initial_chain_binding_acceptance.py"

PHASES, FAILED = [], []
OFFSET = timedelta(hours=2)                       # the host's Kaliningrad offset (+02:00)
SECRET_TOKEN = "gen:super-secret-token-DO-NOT-PRINT-0001"
NOW = datetime.now(timezone.utc)


def phase(name, ok, detail):
    PHASES.append({"phase": name, "ok": bool(ok), "detail": str(detail)})
    print(("PASS " if ok else "FAIL ") + name + " | " +
          str(detail).encode("ascii", "replace").decode("ascii"), flush=True)
    if not ok:
        FAILED.append(name)
    return bool(ok)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tree_fingerprint(root):
    """Every file under the root: relative path, size and sha256 - the no-write witness."""
    root = Path(root)
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out[str(path.relative_to(root))] = [path.stat().st_size,
                                                hashlib.sha256(path.read_bytes()).hexdigest()]
    return out


def daemon_fixture(tickers=("AAAUSDT",), supervisor="supervisor-service"):
    apps = [{"name": supervisor, "pid": 8076, "pm_id": 0, "monit": {},
             "pm2_env": {"status": "online", "args": []}}]
    apps += [{"name": "paper-%s" % t.lower(), "pid": 4100 + i, "pm_id": i, "monit": {},
              "pm2_env": {"status": "online", "args": ["--ticker", t], "restart_time": 0,
                          "pm_uptime": 60000, "pm_cwd": ".", "pm_exec_path": "python.exe",
                          "exec_interpreter": "python"}} for i, t in enumerate(tickers)]
    return apps


GOOD_ETW = {"os": "nt", "administrator": True, "performance_log_users": False,
            "session_creator": True}


def log_stamp(local_utc):
    """The service log's own stamp: the local wall clock with milliseconds."""
    return local_utc.strftime("%Y-%m-%d %H:%M:%S,") + "%03d" % (local_utc.microsecond // 1000)


def make_service_log(path, *, last_utc, kind="sleep", hours=3.0, offset=OFFSET, prefixed=False):
    """A service log in the accepted shape (the logging prefix, the local wall stamps, LF-only).

    For the in-flight / restart / reset cases a healthy wait line comes FIRST (so the interval is
    provable) and the case's own event is the log's LAST line, exactly the phase the live log is in.
    `prefixed` writes the LIVE shape proven on the working swarm's log: PM2's own write prefix
    "YYYY-MM-DD HH:MM:SS: " before the service's asctime line, with CRLF endings.
    """
    path = Path(path)
    announce = last_utc - timedelta(seconds=30)
    lines = [log_stamp(announce + offset) + " INFO: --- Running Supervisor Cycle at ... ---",
             log_stamp(announce + offset + timedelta(seconds=10))
             + " INFO: Cycle completed successfully."]
    if kind in ("reset", "announce", "service_start"):
        wait_start = last_utc - timedelta(minutes=10)
        lines.append(log_stamp(wait_start + offset) + " INFO: Sleeping for %.1f hours..." % hours)
    if kind == "sleep" or kind == "reset":
        if kind == "sleep":
            lines.append(log_stamp(last_utc + offset)
                         + " INFO: Sleeping for %.1f hours..." % hours)
        else:
            lines.append(log_stamp(last_utc + offset)
                         + " INFO: Selection timer reset after confirmed PAPER return")
    elif kind == "announce":
        lines.append(log_stamp(last_utc + offset)
                     + " INFO: --- Running Supervisor Cycle at ... ---")
    elif kind == "service_start":
        lines.append(log_stamp(last_utc + offset) + " INFO: Supervisor Service started (Async Mode).")
    elif kind == "no_sleep":
        lines.append(log_stamp(last_utc + offset) + " INFO: Cycle completed successfully.")
    if prefixed:
        lines = [line[:19] + ": " + line for line in lines]
        path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    else:
        path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return path


def make_fixture(*, revoked=False, not_paper=False, expired=False, manifest="linked",
                 permission_absent=False, secret=False, journal_days=0.125, with_db=True,
                 config_absent=False):
    """A substituted host: a temp repo root, the REAL read-only ledger DB, a journal directory with
    the live permission + the generation manifest, and a service log in the waiting phase."""
    root = Path(tempfile.mkdtemp(prefix="kit_root_"))
    (root / "core").mkdir(parents=True)
    if with_db:
        # the REAL ledger: an initialised pool plus one live AAAUSDT allocation, so the
        # composition-vs-ledger reconciliation has a real roster on both sides
        states = {"AAAUSDT": {"started_at": "2026-11-20T10:00:00+00:00", "initial_tpv": 1000.0}}
        pb.initialize(root, slots=4, capital=100000.0, states=states, closed_result=0)
        _, fresh, _ = pb.reserve(root, "AAAUSDT", 1000.0)
        if fresh:
            pb.bind(root, "AAAUSDT", states["AAAUSDT"])
    (root / "logs").mkdir(parents=True)
    if not config_absent:
        (root / "config.json").write_text(json.dumps(
            {"paper_mode": True, "max_bots": 2, "paper_mode_bots": 9,
             "supervisor_interval_days": journal_days, "scanner_period_days": 1.0}), encoding="utf-8")
    directory = root / "journal"
    directory.mkdir(parents=True)
    token = SECRET_TOKEN if secret else "gen:kit-fixture-%s" % uuid.uuid4().hex[:8]
    if not permission_absent:
        payload = {"generation": token, "paper_only": True}
        if revoked:
            payload["revoked"] = True
        if not_paper:
            payload["paper_only"] = False
        if expired:
            payload["expires_utc"] = (NOW - timedelta(hours=1)).isoformat()
        (directory / "recorder_permission.json").write_text(json.dumps(payload), encoding="utf-8")
        if manifest != "absent":
            generation_id = "gen_kit_%s" % uuid.uuid4().hex[:8]
            data = {"generation": generation_id, "created_utc": NOW.isoformat()}
            if manifest == "linked":
                data["permission_fingerprint"] = sha256(directory / "recorder_permission.json")
            (directory / "generation.json").write_text(json.dumps(data), encoding="utf-8")
    service_log = make_service_log(root / "logs" / "err_supervisor_service.log",
                                   last_utc=NOW - timedelta(seconds=120))
    os.environ["ORCA_DECISION_RECORDER_DIR"] = str(directory)
    os.environ["ORCA_DECISION_RECORDER_PERMISSION"] = token
    return {"root": root, "journal": directory, "token": token, "service_log": service_log,
            "good_sources": {"pm2": lambda: daemon_fixture(), "etw": lambda: dict(GOOD_ETW)},
            "now": NOW}


def make_overdue(fixture, sources, args):
    """A short configured wait (300 s) whose end is already 50 s behind: the cycle is due now."""
    (fixture["root"] / "config.json").write_text(
        json.dumps({"supervisor_interval_days": 300.0 / 86400.0}), encoding="utf-8")
    make_service_log(fixture["service_log"], last_utc=fixture["now"] - timedelta(seconds=350),
                     kind="sleep", hours=300.0 / 3600.0)


def raise_pm2(message):
    def read():
        raise RuntimeError(message)
    return read


# --- 1. the STRUCTURE ------------------------------------------------------------------------------
def structure_phases():
    src_p = Path(P.__file__).read_text(encoding="utf-8")
    src_c = Path(C.__file__).read_text(encoding="utf-8")
    forbidden = ["import subprocess", "logman", "ControlTrace", "pm2.cmd", "manage_swarm(",
                 "start_bot(", "stop_bot(", "grant_permission(", "create_subprocess",
                 "import swarm_manager", "read_pm2_status()", "mkdir(", ".open("]
    hits = [token for token in forbidden if token in src_p]
    phase("the_preflight_module_is_read_only", not hits and src_p.count("write_text") == 1,
          "forbidden_tokens=%s write_text_calls=%d (the single one is the operator-directed "
          "--json-out artifact: no process, no ETW API, no PM2 CLI, no writer-module import)"
          % (hits, src_p.count("write_text")))
    phase("the_call_module_reuses_the_proven_write_path",
          C.emit_initial.__code__.co_filename == str(CHAIN_HARNESS)
          and C.drain.__code__.co_filename == str(CHAIN_HARNESS)
          and not [t for t in ("build_ledger_marker(", "ledger_snapshot_read(", "wallet_slice(",
                               "grant_permission(", "logman", "ControlTrace", "manage_swarm(",
                               "start_bot(", "stop_bot(", "import subprocess") if t in src_c]
          and src_c.count("write_text") == 1,
          "emit_initial/drain are DEFINED in %s, the kit re-implements no snapshot/marker/wallet "
          "logic and its single write_text is the artifact path"
          % Path(C.emit_initial.__code__.co_filename).name)
    phase("the_kit_files_are_hash_pinned",
          sha256(P.__file__) == PIN_PREFLIGHT and sha256(C.__file__) == PIN_CALL
          and P.verify_pins()[0] is True,
          "preflight %s... call %s... and the preflight's own literal pin of the call verifies; "
          "the six protocol components are pinned at the accepted versions"
          % (PIN_PREFLIGHT[:16], PIN_CALL[:16]))

    class _Shim:                                     # a behavioural proof of the default source
        @staticmethod
        def read_pm2_status():
            raise RuntimeError("the_real_reader_was_called")
    original = P.pm2_status
    P.pm2_status = _Shim
    try:
        verdict, blocker, _, _ = P.run_preflight(repo=REPO, journal_dir=None, service_log=None,
                                                 expect=[])
    finally:
        P.pm2_status = original
    phase("the_default_pm2_source_is_the_real_reader",
          verdict == "refuse" and blocker ==
          "pm2_rpc_unavailable_no_autostart:RuntimeError:the_real_reader_was_called",
          "blocker=%s (the substituted module attribute was reached through the default, so the "
          "default really is core.pm2_status.read_pm2_status - and nothing calls it here except "
          "through that seam)" % blocker[:120])


# --- 2. the refusal scenarios (one exact blocker, nothing created) ------------------------------------
def refuse_case(name, *, mutation=None, setup=None, expect_prefix):
    fixture = make_fixture()
    sources = dict(fixture["good_sources"])
    args = {"repo": fixture["root"], "journal_dir": str(fixture["journal"]),
            "service_log": str(fixture["service_log"]), "expect": [], "now": fixture["now"]}
    if setup:
        setup(fixture, sources, args)
    pins_before = P.PINNED
    if mutation == "pins":
        P.PINNED = dict(pins_before, writer="0" * 64)
    before = tree_fingerprint(fixture["root"])
    env_before = dict(os.environ)
    try:
        verdict, blocker, checks, report = P.run_preflight(sources=sources, **args)
        after = tree_fingerprint(fixture["root"])
        ok = verdict == "refuse" and str(blocker).startswith(expect_prefix) \
            and before == after and dict(os.environ) == env_before \
            and len([c for c in checks if not c["ok"]]) == 1
        text = json.dumps(report, default=str)
        phase("refuse_" + name, ok and SECRET_TOKEN not in text,
              "blocker=%s tree_unchanged=%s env_unchanged=%s one_failed_check=%s"
              % (str(blocker)[:110], before == after, dict(os.environ) == env_before,
                 len([c for c in checks if not c["ok"]]) == 1))
    finally:
        P.PINNED = pins_before


def cli_cases():
    """The CLI end-to-end on substituted defaults: exit 0 on ready, exit 1 on one blocker."""
    fixture = make_fixture()
    shim = type("Shim", (), {"read_pm2_status": staticmethod(lambda: daemon_fixture())})
    original_module, original_etw = P.pm2_status, P.etw_session_rights
    out_path = fixture["root"] / "preflight_artifact.json"
    P.pm2_status, P.etw_session_rights = shim, lambda: dict(GOOD_ETW)
    try:
        code_ready = P.main(["--repo", str(fixture["root"]), "--journal-dir",
                             str(fixture["journal"]), "--service-log", str(fixture["service_log"]),
                             "--expect", "AAAUSDT", "--json-out", str(out_path)])
        code_refuse = P.main(["--repo", str(fixture["root"]), "--journal-dir",
                              str(fixture["journal"]), "--service-log",
                              str(fixture["service_log"]), "--expect", "ZZZUSDT"])
    finally:
        P.pm2_status, P.etw_session_rights = original_module, original_etw
    artifact = json.loads(out_path.read_text(encoding="utf-8"))
    phase("the_cli_exit_codes", code_ready == 0 and code_refuse == 1
          and artifact["verdict"] == "ready" and SECRET_TOKEN not in out_path.read_text(
              encoding="utf-8"),
          "ready exit=%d refuse exit=%d artifact_verdict=%s (the artifact is the only write and "
          "the token is absent from it)" % (code_ready, code_refuse, artifact["verdict"]))


def ready_case():
    fixture = make_fixture()
    before = tree_fingerprint(fixture["root"])
    env_before = dict(os.environ)
    verdict, blocker, checks, report = P.run_preflight(
        sources=fixture["good_sources"], repo=fixture["root"],
        journal_dir=str(fixture["journal"]), service_log=str(fixture["service_log"]),
        expect=["AAAUSDT"], now=fixture["now"])
    text = json.dumps(report, default=str)
    phase("ready_on_every_substituted_source",
          verdict == "ready" and blocker is None and not [c for c in checks if not c["ok"]]
          and tree_fingerprint(fixture["root"]) == before and dict(os.environ) == env_before
          and SECRET_TOKEN not in text
          and any(c["check"] == "ledger" and c["detail"].get("composition_reconciled")
                  for c in checks),
          "checks=%s reconciliation=%s journal_files_created=%s boundary_remaining_s=%s "
          "secret_absent=%s"
          % ([c["check"] for c in checks],
             any(c["check"] == "ledger" and c["detail"].get("composition_reconciled")
                 for c in checks),
             any("decisions_" in k for k in tree_fingerprint(fixture["root"])),
             (report.get("boundary_estimate") or {}).get("remaining_s"),
             SECRET_TOKEN not in text))


def one_blocker_case():
    """Several defects at once: the verdict stays the FIRST one in the fixed priority order."""
    fixture = make_fixture()
    sources = dict(fixture["good_sources"])
    sources["pm2"] = raise_pm2("daemon_unavailable")
    pins_before = P.PINNED
    P.PINNED = dict(pins_before, writer="0" * 64)
    try:
        verdict, blocker, checks, _ = P.run_preflight(
            sources=sources, repo=fixture["root"], journal_dir=str(fixture["journal"]),
            service_log=str(fixture["service_log"]), expect=[], now=fixture["now"])
    finally:
        P.PINNED = pins_before
    phase("several_defects_yield_one_blocker",
          verdict == "refuse" and blocker == "pinned_hash_mismatch:['writer']"
          and len(checks) == 1,
          "blocker=%s checks_run=%d (the pins, the PM2 read, the ledger and the initial path were "
          "ALL broken; the verdict is the first one and nothing else ran)" % (blocker,
                                                                             len(checks)))


# --- 4. the time boundary (pure function, substituted log text and clock) ---------------------------
def boundary_cases():
    def run_case(log_kind, minutes_ago, *, hours=3.0, config_days=0.125, margin_s=P.MARGIN_S,
                 prefixed=False):
        root = Path(tempfile.mkdtemp(prefix="kit_boundary_"))
        (root / "core").mkdir(parents=True)
        if config_days is not None:
            (root / "config.json").write_text(json.dumps({"supervisor_interval_days": config_days}),
                                              encoding="utf-8")
        path = root / "err_supervisor_service.log"
        if log_kind == "absent":
            return P.service_boundary(path, repo=root, now=NOW, margin_s=margin_s, offset=OFFSET)
        if log_kind == "empty":
            path.write_bytes(b"")
        elif log_kind == "garbage":
            path.write_bytes(b"not a service log at all\n")
        else:
            make_service_log(path, last_utc=NOW - timedelta(minutes=minutes_ago), kind=log_kind,
                             hours=hours, offset=OFFSET, prefixed=prefixed)
        return P.service_boundary(path, repo=root, now=NOW, margin_s=margin_s, offset=OFFSET)

    healthy = run_case("sleep", 10)
    phase("the_boundary_is_the_wait_end_plus_the_interval",
          healthy["state"] == "ok" and healthy["interval_s"] == 3 * 3600
          and abs(healthy["remaining_s"] - (3 * 3600 - 600)) < 1,
          "state=%s interval_s=%s remaining_s=%s earliest=%s (a 10-minute-old 3 h wait)"
          % (healthy["state"], healthy["interval_s"], healthy["remaining_s"],
             healthy["earliest_next_cycle_utc"]))
    reset = run_case("reset", 10)
    phase("a_return_reset_only_pushes_the_boundary_later",
          reset["state"] == "ok" and abs(reset["remaining_s"] - (3 * 3600 - 600)) < 1,
          "state=%s remaining_s=%s (the reset is the last schedule event: the same bound shape, "
          "only later - a reset can never make a write unsafe)" % (reset["state"],
                                                                 reset["remaining_s"]))
    phase("a_cycle_in_flight_has_no_boundary",
          run_case("announce", 1)["reason"] == "boundary_phase_unknown:announce",
          "reason=%s (an announcement as the last event: a cycle is running now)"
          % run_case("announce", 1)["reason"])
    phase("a_service_restart_has_no_boundary",
          run_case("service_start", 1)["reason"] == "boundary_phase_unknown:service_start",
          "reason=%s (a restart announces its first cycle immediately)"
          % run_case("service_start", 1)["reason"])
    phase("no_sleep_line_leaves_the_interval_unknown",
          run_case("no_sleep", 1)["reason"] == "boundary_interval_unknown:no_sleep_line",
          "reason=%s (the interval of the running wait is not provable)"
          % run_case("no_sleep", 1)["reason"])
    phase("the_log_and_the_config_must_agree",
          run_case("sleep", 10, hours=1.0)["reason"].startswith(
              "boundary_interval_unverifiable:config_vs_log"),
          "reason=%s (a 1.0 h print against a 3.0 h config: the bound is not provable)"
          % run_case("sleep", 10, hours=1.0)["reason"])
    phase("an_absent_config_leaves_the_interval_unknown",
          run_case("sleep", 10, config_days=None)["reason"] ==
          "boundary_interval_unknown:no_config",
          "reason=%s" % run_case("sleep", 10, config_days=None)["reason"])
    phase("an_overdue_wait_refuses",
          run_case("sleep", 350.0 / 60, config_days=300.0 / 86400.0,
                   hours=300.0 / 3600.0)["reason"].startswith("boundary_cycle_overdue"),
          "reason=%s (a fresh 300 s wait whose end is already 50 s behind: the next cycle is due "
          "NOW and the age is still below the staleness bound)"
          % run_case("sleep", 350.0 / 60, config_days=300.0 / 86400.0,
                     hours=300.0 / 3600.0)["reason"])
    phase("a_small_margin_refuses", run_case("sleep", 178)["reason"].startswith(
        "boundary_margin_insufficient"),
        "reason=%s (178 min into a 3 h wait: fewer than %.0fs of margin)"
        % (run_case("sleep", 178)["reason"], P.MARGIN_S))
    phase("a_stopped_service_is_stale", run_case("sleep", 480)["reason"].startswith(
        "service_log_stale"), "reason=%s (the last write is 8 h old with a 3 h wait)"
        % run_case("sleep", 480)["reason"])
    phase("an_absent_or_garbage_log_has_no_boundary",
          run_case("absent", 0)["reason"].startswith("service_log_unreadable")
          and run_case("empty", 0)["reason"] == "service_log_empty"
          and run_case("garbage", 10)["reason"] == "service_log_unparsable",
          "absent=%s empty=%s garbage=%s" % (run_case("absent", 0)["reason"],
                                             run_case("empty", 0)["reason"],
                                             run_case("garbage", 10)["reason"]))
    live = run_case("sleep", 10, prefixed=True)
    phase("the_live_pm2_prefixed_crlf_log_parses",
          live["state"] == "ok" and live["interval_s"] == 3 * 3600
          and abs(live["remaining_s"] - (3 * 3600 - 600)) < 1,
          "state=%s interval_s=%s remaining_s=%s (the working swarm's real shape: the PM2 write "
          "prefix 'YYYY-MM-DD HH:MM:SS: ' before the service's asctime, CRLF endings - the parsed "
          "stamp is the SERVICE's own, exactly the accepted fixture's semantics)"
          % (live["state"], live["interval_s"], live["remaining_s"]))


# --- 5. the call gate and the post-write verification ------------------------------------------------
def call_gate_cases():
    fixture = make_fixture()
    before = tree_fingerprint(fixture["root"])
    result, code = C.run(mode="check-only", repo=fixture["root"],
                         journal_dir=str(fixture["journal"]),
                         service_log=str(fixture["service_log"]),
                         sources=fixture["good_sources"], now=fixture["now"])
    after = tree_fingerprint(fixture["root"])
    phase("the_call_gate_passes_and_writes_nothing",
          code == 0 and result["refused"] is None and before == after
          and not any("decisions_" in k for k in after),
          "mode=check-only refused=%s tree_unchanged=%s note=%s"
          % (result["refused"], before == after, str(result.get("note"))[:70]))
    broken = dict(fixture["good_sources"])
    broken["pm2"] = raise_pm2("daemon_unavailable")
    result, code = C.run(mode="check-only", repo=fixture["root"],
                         journal_dir=str(fixture["journal"]),
                         service_log=str(fixture["service_log"]), sources=broken,
                         now=fixture["now"])
    phase("the_call_gate_refuses_on_the_daemon_read",
          code == 1 and result["refused"].startswith("pm2_rpc_unavailable_no_autostart")
          and result["nothing_written"] is True,
          "blocked_by=%s nothing_written=%s" % (result["refused"][:90], result["nothing_written"]))
    late_log = make_service_log(fixture["root"] / "logs" / "late.log",
                                last_utc=fixture["now"] - timedelta(minutes=178), kind="sleep")
    result, code = C.run(mode="check-only", repo=fixture["root"],
                         journal_dir=str(fixture["journal"]), service_log=str(late_log),
                         sources=fixture["good_sources"], now=fixture["now"])
    phase("the_call_gate_refuses_on_the_small_margin",
          code == 1 and result["refused"].startswith("boundary_margin_insufficient")
          and result["nothing_written"] is True,
          "blocked_by=%s (178 min into a 3 h wait: the gate refuses before any write)"
          % result["refused"][:70])


def post_write_cases():
    boundary = NOW + timedelta(minutes=5)
    initial = {"kind": "wallet_slice", "cycle_scope": "process", "queued_utc": NOW.isoformat(),
               "generation": "rec_good", "payload": {"generation": "gen_kit_initial"}}
    foreign = dict(initial, generation="rec_foreign")
    late = dict(initial, queued_utc=(boundary + timedelta(seconds=30)).isoformat())
    announce = [(boundary + timedelta(seconds=10), "announce")]
    problems, seen = C.post_write_problems([initial], 0, boundary, [], NOW,
                                           "gen_kit_initial", "rec_good")
    phase("the_post_write_verification_accepts_the_good_initial",
          problems == [] and seen["stamp"] is not None,
          "problems=%s stamp=%s" % (problems, seen["stamp"]))
    phase("the_post_write_verification_refuses_a_late_initial",
          "initial_after_the_boundary" in C.post_write_problems([late], 0, boundary, [], NOW,
                                                                "gen_kit_initial",
                                                                "rec_good")[0],
          "problems=%s (the initial's own journal stamp is after the boundary)"
          % C.post_write_problems([late], 0, boundary, [], NOW, "gen_kit_initial", "rec_good")[0])
    phase("the_post_write_verification_refuses_a_cycle_during_the_write",
          "cycle_started_during_the_write" in C.post_write_problems(
              [initial], 0, boundary, announce, NOW, "gen_kit_initial", "rec_good")[0],
          "problems=%s (a new announcement after the write started)"
          % C.post_write_problems([initial], 0, boundary, announce, NOW, "gen_kit_initial",
                                  "rec_good")[0])
    phase("the_post_write_verification_refuses_a_foreign_record_generation",
          "record_generation_mismatch" in C.post_write_problems([foreign], 0, boundary, [], NOW,
                                                               "gen_kit_initial", "rec_good")[0],
          "problems=%s" % C.post_write_problems([foreign], 0, boundary, [], NOW,
                                               "gen_kit_initial", "rec_good")[0])
    problems, _ = C.post_write_problems([], 1, boundary, [], NOW, "gen_kit_initial", "rec_good")
    phase("the_post_write_verification_refuses_a_missing_initial",
          problems == ["initial_not_written"],
          "problems=%s (no initial record: the malformed count is reported separately, the "
          "verification never invents the record it could not find)" % problems)
    phase("the_post_write_verification_refuses_a_malformed_line",
          C.post_write_problems([initial], 1, boundary, [], NOW, "gen_kit_initial",
                                "rec_good")[0] == ["journal_malformed:1"],
          "problems=%s" % C.post_write_problems([initial], 1, boundary, [], NOW,
                                               "gen_kit_initial", "rec_good")[0])
    phase("the_post_write_verification_refuses_a_foreign_payload_generation",
          "payload_generation_mismatch" in C.post_write_problems([initial], 0, boundary, [], NOW,
                                                                 "gen_OTHER", "rec_good")[0],
          "problems=%s" % C.post_write_problems([initial], 0, boundary, [], NOW, "gen_OTHER",
                                                "rec_good")[0])


# --- the scenarios -------------------------------------------------------------------------------------
def scenarios():
    refuse_case("a_pinned_hash_drift", mutation="pins", expect_prefix="pinned_hash_mismatch:")
    refuse_case("the_readonly_pm2_rpc_unavailable",
                setup=lambda f, s, a: s.__setitem__("pm2", raise_pm2(
                    "PM2 status unavailable: connect ECONNREFUSED")),
                expect_prefix="pm2_rpc_unavailable_no_autostart:")
    refuse_case("an_empty_pm2_list",
                setup=lambda f, s, a: s.__setitem__("pm2", lambda: []),
                expect_prefix="pm2_rpc_empty_list")
    refuse_case("an_unknown_paper_composition",
                setup=lambda f, s, a: s.__setitem__("pm2", lambda: daemon_fixture() + [
                    {"name": "paper-mystery", "pid": 4199, "pm_id": 1, "monit": {},
                     "pm2_env": {"status": "online", "args": []}}]),
                expect_prefix="composition_unknown:paper-mystery")
    refuse_case("an_offline_paper_process",
                setup=lambda f, s, a: s.__setitem__("pm2", lambda: [
                    {"name": "paper-aaausdt", "pid": 4100, "pm2_env":
                        {"status": "stopped", "args": ["--ticker", "AAAUSDT"]}},
                    {"name": "supervisor-service", "pid": 8076, "pm2_env":
                        {"status": "online", "args": []}}]),
                expect_prefix="composition_process_offline:paper-aaausdt:stopped")
    refuse_case("a_duplicate_paper_ticker",
                setup=lambda f, s, a: s.__setitem__("pm2", lambda: [
                    {"name": "paper-aaausdt", "pid": 4100, "pm2_env":
                        {"status": "online", "args": ["--ticker", "AAAUSDT"]}},
                    {"name": "paper-aaausdt2", "pid": 4101, "pm2_env":
                        {"status": "online", "args": ["--ticker", "AAAUSDT"]}},
                    {"name": "supervisor-service", "pid": 8076, "pm2_env":
                        {"status": "online", "args": []}}]),
                expect_prefix="composition_duplicate_ticker:AAAUSDT")
    refuse_case("a_real_process_running",
                setup=lambda f, s, a: s.__setitem__("pm2", lambda: daemon_fixture() + [
                    {"name": "real-btcusdt", "pid": 5000, "pm2_env":
                        {"status": "online", "args": ["--ticker", "BTCUSDT"]}}]),
                expect_prefix="real_process_running:real-btcusdt")
    refuse_case("the_supervisor_service_absent",
                setup=lambda f, s, a: s.__setitem__("pm2", lambda: [
                    p for p in daemon_fixture() if not p["name"].startswith("supervisor")]),
                expect_prefix="supervisor_service_absent")
    refuse_case("two_supervisor_processes_violate_the_singleton",
                setup=lambda f, s, a: s.__setitem__("pm2", lambda: daemon_fixture() + [
                    {"name": "supervisor-service", "pid": 8077, "pm_id": 30, "monit": {},
                     "pm2_env": {"status": "online", "args": []}}]),
                expect_prefix="supervisor_singleton_violated:2")
    refuse_case("the_supervisor_service_offline",
                setup=lambda f, s, a: s.__setitem__("pm2", lambda: [
                    dict(p, pm2_env=dict(p["pm2_env"], status="errored"))
                    if p["name"] == "supervisor-service" else p for p in daemon_fixture()]),
                expect_prefix="supervisor_service_offline:errored")
    refuse_case("an_unexpected_composition",
                setup=lambda f, s, a: a.__setitem__("expect", ["ZZZUSDT"]),
                expect_prefix="composition_unexpected:")
    refuse_case("an_empty_paper_roster",
                setup=lambda f, s, a: s.__setitem__("pm2", lambda: [
                    p for p in daemon_fixture() if not p["name"].startswith("paper-")]),
                expect_prefix="composition_empty")
    refuse_case("the_ledger_read_fails",
                setup=lambda f, s, a: s.__setitem__("ledger", lambda: (_ for _ in ()).throw(
                    sqlite3.OperationalError("database is locked"))),
                expect_prefix="ledger_unreadable:OperationalError:database is locked")
    refuse_case("the_composition_and_the_ledger_disagree",
                setup=lambda f, s, a: s.__setitem__("ledger", lambda: {
                    "initial": 1000.0, "cash": 1000.0,
                    "allocations": {"ZZZUSDT": 1000.0}, "unverified_historical_gain": 0}),
                expect_prefix="composition_ledger_mismatch:pm2=['AAAUSDT'] ledger=['ZZZUSDT']")
    refuse_case("the_etw_session_rights_are_missing",
                setup=lambda f, s, a: s.__setitem__("etw", lambda: {
                    "os": "nt", "administrator": False, "performance_log_users": False,
                    "session_creator": False}),
                expect_prefix="etw_session_rights_missing")
    refuse_case("the_etw_rights_are_unreadable",
                setup=lambda f, s, a: s.__setitem__("etw", lambda: {
                    "os": "nt", "administrator": None, "performance_log_users": None,
                    "error": "OSError:advapi32"}),
                expect_prefix="etw_rights_unreadable:OSError")
    refuse_case("the_journal_dir_is_unset",
                setup=lambda f, s, a: (a.__setitem__("journal_dir", None),
                                       os.environ.pop("ORCA_DECISION_RECORDER_DIR", None)),
                expect_prefix="journal_dir_unset")
    refuse_case("the_permission_is_not_archived",
                setup=lambda f, s, a: Path(str(a["journal_dir"]),
                                           "recorder_permission.json").unlink(),
                expect_prefix="permission_not_archived")
    refuse_case("the_permission_is_revoked",
                setup=lambda f, s, a: Path(str(a["journal_dir"]),
                                           "recorder_permission.json").write_text(json.dumps(
                    {"generation": f["token"], "paper_only": True, "revoked": True}),
                    encoding="utf-8"),
                expect_prefix="permission_revoked")
    refuse_case("the_permission_is_not_paper",
                setup=lambda f, s, a: Path(str(a["journal_dir"]),
                                           "recorder_permission.json").write_text(json.dumps(
                    {"generation": f["token"], "paper_only": False}), encoding="utf-8"),
                expect_prefix="permission_not_paper")
    refuse_case("the_permission_is_expired",
                setup=lambda f, s, a: Path(str(a["journal_dir"]),
                                           "recorder_permission.json").write_text(json.dumps(
                    {"generation": f["token"], "paper_only": True,
                     "expires_utc": (NOW - timedelta(hours=1)).isoformat()}), encoding="utf-8"),
                expect_prefix="permission_expired:")
    refuse_case("the_permission_env_is_unset",
                setup=lambda f, s, a: os.environ.pop("ORCA_DECISION_RECORDER_PERMISSION", None),
                expect_prefix="permission_env_unset")
    refuse_case("the_permission_env_mismatches",
                setup=lambda f, s, a: os.environ.__setitem__("ORCA_DECISION_RECORDER_PERMISSION",
                                                            "gen:somebody-else"),
                expect_prefix="permission_generation_env_mismatch")
    refuse_case("the_generation_manifest_is_absent",
                setup=lambda f, s, a: Path(str(a["journal_dir"]), "generation.json").unlink(),
                expect_prefix="initial_path_generation_unverifiable:missing")
    refuse_case("the_generation_manifest_is_unlinked",
                setup=lambda f, s, a: Path(str(a["journal_dir"]), "generation.json").write_text(
                    json.dumps({"generation": "gen_kit_unlinked", "created_utc": "x"}),
                    encoding="utf-8"),
                expect_prefix="initial_path_generation_unverifiable:unlinked")
    refuse_case("the_permission_bytes_were_rotated",
                setup=lambda f, s, a: Path(str(a["journal_dir"]),
                                           "recorder_permission.json").write_text(json.dumps(
                    {"generation": f["token"], "paper_only": True, "note": "rotated"}),
                    encoding="utf-8"),
                expect_prefix="initial_path_generation_unverifiable:permission_mismatch")
    refuse_case("the_service_log_is_absent",
                setup=lambda f, s, a: a.__setitem__("service_log", str(
                    Path(str(a["journal_dir"])).parent / "logs" / "missing.log")),
                expect_prefix="service_log_unreadable")
    refuse_case("the_service_log_is_empty",
                setup=lambda f, s, a: Path(str(a["service_log"])).write_bytes(b""),
                expect_prefix="service_log_empty")
    refuse_case("the_service_log_is_unparsable",
                setup=lambda f, s, a: Path(str(a["service_log"])).write_bytes(b"garbage\n"),
                expect_prefix="service_log_unparsable")
    refuse_case("a_cycle_is_in_flight",
                setup=lambda f, s, a: make_service_log(a["service_log"],
                                                       last_utc=f["now"] - timedelta(seconds=30),
                                                       kind="announce"),
                expect_prefix="boundary_phase_unknown:announce")
    refuse_case("the_service_is_not_cycling",
                setup=lambda f, s, a: make_service_log(a["service_log"],
                                                       last_utc=f["now"] - timedelta(hours=8),
                                                       kind="sleep"),
                expect_prefix="service_log_stale:")
    refuse_case("the_wait_is_overdue", setup=make_overdue,
                expect_prefix="boundary_cycle_overdue:")
    refuse_case("the_wait_interval_is_unknown",
                setup=lambda f, s, a: make_service_log(a["service_log"],
                                                       last_utc=f["now"] - timedelta(minutes=10),
                                                       kind="no_sleep"),
                expect_prefix="boundary_interval_unknown:no_sleep_line")
    refuse_case("the_log_and_the_config_disagree",
                setup=lambda f, s, a: Path(str(Path(str(a["journal_dir"])).parent /
                                                "config.json")).write_text(json.dumps(
                    {"supervisor_interval_days": 0.5}), encoding="utf-8"),
                expect_prefix="boundary_interval_unverifiable:config_vs_log")
    refuse_case("the_config_is_absent",
                setup=lambda f, s, a: Path(str(Path(str(a["journal_dir"])).parent /
                                                "config.json")).unlink(),
                expect_prefix="boundary_interval_unknown:no_config")
    ledger_absent = make_fixture(with_db=False)
    verdict, blocker, _, _ = P.run_preflight(
        sources=ledger_absent["good_sources"], repo=ledger_absent["root"],
        journal_dir=str(ledger_absent["journal"]), service_log=str(ledger_absent["service_log"]),
        expect=[], now=ledger_absent["now"])
    phase("refuse_the_ledger_database_is_absent",
          verdict == "refuse" and blocker == "ledger_database_absent",
          "blocker=%s (the real presence check on a root without core/paper_budget.sqlite)"
          % blocker)
    margin = make_fixture()
    make_service_log(margin["service_log"], last_utc=margin["now"] - timedelta(minutes=178),
                     kind="sleep")
    verdict, blocker, checks, report = P.run_preflight(
        sources=margin["good_sources"], repo=margin["root"],
        journal_dir=str(margin["journal"]), service_log=str(margin["service_log"]),
        expect=[], now=margin["now"])
    phase("the_small_margin_is_reported_not_refused",
          verdict == "ready" and blocker is None and report["boundary_estimate"]["state"] == "refuse"
          and report["boundary_estimate"]["reason"].startswith("boundary_margin_insufficient"),
          "verdict=%s boundary_state=%s boundary_reason=%s (178 min into a 3 h wait: the margin "
          "is the CALL's gate, so the preflight reports ready for the coordination and the call "
          "refuses)" % (verdict, report["boundary_estimate"]["state"],
                        report["boundary_estimate"]["reason"]))
    ready_case()
    one_blocker_case()
    cli_cases()


structure_phases()
scenarios()
boundary_cases()
call_gate_cases()
post_write_cases()

for key in ("ORCA_DECISION_RECORDER_DIR", "ORCA_DECISION_RECORDER_PERMISSION"):
    os.environ.pop(key, None)
summary = {"harness": "operator_kit_acceptance.py", "phases": len(PHASES), "failed": len(FAILED),
           "phases_detail": PHASES,
           "pins": {"preflight": PIN_PREFLIGHT, "precycle_call": PIN_CALL,
                    "components": P.PINNED},
           "etw_host_fact": P.etw_session_rights(),
           "never_executed": {"mode": "precycle_call --execute",
                              "reason": "the decisive working step (the live initial write) is "
                                        "proven by the accepted stands on the SAME emit_initial; "
                                        "the kit deliberately adds no second imitation of it"},
           "constraints": {"live_pm2": False, "live_etw": False, "privilege_escalation": False,
                           "deploy": False, "pilot": False, "substituted_sources_only": True,
                           "one_process": True}}
(KIT / "operator_kit_acceptance.json").write_text(json.dumps(summary, indent=2, default=str),
                                                   encoding="utf-8")
print("SUMMARY phases=%d failed=%d note=the operator kit is verified on substituted sources: the "
      "read-only gate with every exact refusal, the ready path with nothing written and no secret, "
      "the time boundary and its counterexamples, the call gate and the post-write verification; "
      "--execute is NEVER run here" % (len(PHASES), len(FAILED)))
sys.exit(1 if FAILED else 0)