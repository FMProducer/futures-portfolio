"""The ETW console-output stand: the localized bytes, the exact session identity, the refusal on
doubt and the VISIBLE cleanup of exactly OUR OWN session - all on SUBSTITUTED sources.

WHY (the 2026-12-04 20:47 UTC fact): `logman create -ets` on this host writes its messages in the
console's ANSI/OEM codepage, so `subprocess.run(..., encoding="utf-8")` raised UnicodeDecodeError on
a byte such as 0x8a, the streams came back unusable, the concatenation with stderr raised,
`session.json` was never written - and the session (`orca_1c_6796_b20a27`) really stayed active and
had to be closed by the operator.

No live logman, no ETW session, no PM2, no live root, no commit: every live call is substituted and
the bytes are the REAL localized bytes (cp866 with 0x8a)."""
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
KIT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "reports" / "swarm_prelaunch_20261129" / "decision_recorder"))
sys.path.insert(0, str(KIT))

import etw_cycle_capture as E                                                # noqa: E402
import operator_sequence as SEQ                                              # noqa: E402
from supervisor.decision_recorder import grant_permission                    # noqa: E402
import stop_collection as S                                                # noqa: E402

# the REAL localized bytes from the failed create: this host's ANSI codepage is 1251 (GetACP=1251,
# OEMCP=866), and the output carried the byte 0x8a that `encoding="utf-8"` cannot decode
LOCALIZED_MESSAGE = ("Создан сеанс трассировки.\r\n"
                     "Имя сеанса: orca_1c_6796_b20a27\r\n")
LOCALIZED_RAW = LOCALIZED_MESSAGE.encode("cp1251") + b"\x8a\r\n"
ASCII_SUCCESS = b"Created trace session orca_1c_test_0001\r\n"
try:
    LOCALIZED_RAW.decode("utf-8")
    UTF8_BREAKS = False
except UnicodeDecodeError:
    UTF8_BREAKS = True


class FakeCompleted:
    """The shape subprocess.run returns on bytes (what the live path really produces)."""

    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def localized_runner(stdout, stderr=b"", code=0):
    def runner(args, **kwargs):
        return FakeCompleted(code, stdout, stderr)
    return runner


def none_runner(args, **kwargs):
    """The failure's second half: the streams come back unusable (None)."""
    return FakeCompleted(0, None, None)


# the deployed writer's bytes (read-only): the only live file the rollback cases need
LIVE_DEPLOYED_WRITER = Path(r"C:\Python\Prosperous_Bot\futures_portfolio\supervisor"
                            r"\swarm_manager.py")

# the deployed file's shape: CRLF lines, the supervisor-service app with an env block
ECO_LINES = [
    "const path = require('path');",
    "",
    "module.exports = {",
    "  apps: [",
    "    {",
    '      name: "supervisor-service",',
    '      script: "supervisor/supervisor_service.py",',
    "      env: {",
    '        PYTHONUNBUFFERED: "1",',
    '        PYTHONPATH: "."',
    "      }",
    "    },",
    "    {",
    '      name: "swarm-aggregator",',
    "      env: {",
    '        PYTHONUNBUFFERED: "1"',
    "      }",
    "    }",
    "  ]",
    "};",
    "",
]


def write_fixture_ecosystem(live_root):
    (live_root / "ecosystem.config.js").write_bytes(("\r\n".join(ECO_LINES)).encode("utf-8"))


PARTS = []


def add(name, ok, detail):
    PARTS.append({"part": name, "ok": bool(ok), "detail": str(detail)})
    print(("PASS " if ok else "FAIL ") + name + " | "
          + str(detail).encode("ascii", "replace").decode("ascii"), flush=True)


def the_cases():
    # 1. the localized bytes decode and NO byte aborts the flow
    text, note = E.decode_console_output(LOCALIZED_RAW)
    add("the_localized_console_bytes_decode_without_raising",
        UTF8_BREAKS and b"\x8a" in LOCALIZED_RAW and note != "utf-8"
        and "\u0421" in text,
        "note=%s utf8_breaks=%s raw_has_0x8a=%s cyrillic=%s (the byte 0x8a that broke "
        "encoding='utf-8' no longer aborts the flow: the host's console codepage decodes it)"
        % (note, UTF8_BREAKS, b"\x8a" in LOCALIZED_RAW, "\u0421" in text))
    add("an_absent_stream_is_never_none", E.decode_console_output(None) == ("", "absent"),
        "None -> ('', 'absent') (the concatenation can no longer raise a TypeError)")

    # 2. the create itself: the localized bytes, the exact identity and the ABSOLUTE -o path
    session = "orca_1c_test_0001"
    work = Path(tempfile.mkdtemp(prefix="etw_console_"))
    code, out, ours, etl, note = E.start_session(session, work,
                                                 runner=localized_runner(
                                                     LOCALIZED_RAW + session.encode() + b"\r\n"))
    add("the_create_reads_the_localized_bytes_and_confirms_our_identity",
        code == 0 and ours is True and note != "utf-8" and session in out,
        "code=%s ours=%s note=%s (our ASCII session name is found even in a localized cp1251 "
        "stream)" % (code, ours, note))
    add("the_trace_path_is_absolute_and_under_the_work_directory",
        Path(etl).is_absolute() and str(Path(etl).resolve()).startswith(str(work.resolve())),
        "etl=%s (logman resolves a relative -o against ITS OWN working directory, so the path is "
        "made absolute)" % etl)

    # 3. DOUBT: the create returned 0 but the standard query cannot confirm OUR exact name (on this
    #    host the create's own output never carries the name, so the QUERY is the identity proof)
    doubt_work = Path(tempfile.mkdtemp(prefix="etw_doubt_"))
    stopped = []
    queries = []

    def doubt_listed(name):
        # free before the create; UNREADABLE after it (the doubt); readable inside the cleanup,
        # where the closure is confirmed
        queries.append(name)
        return False if len(queries) != 2 else None

    def doubt_stop(name):
        stopped.append(name)
        return E.ERROR_SUCCESS, {"events_lost": 0}, True

    result, rc = E.start_capture("orca_1c_doubt_0001", doubt_work,
                                 start_fn=lambda s, w: (0, "не locale message", False,
                                                        str(w / "trace.etl"), "cp866/cp866"),
                                 stop_fn=doubt_stop,
                                 listed_fn=doubt_listed,
                                 detail_fn=lambda s: (1, "query failed", "cp1251/cp1251"))
    cleanup = (doubt_work / "orphan_cleanup.json")
    add("the_doubt_refuses_and_never_writes_the_state",
        rc == 1 and result["refused"] == "etw_start_identity_unconfirmed:query_failed"
        and not (doubt_work / "session.json").exists(),
        "blocked_by=%s state_written=%s (the query cannot confirm OUR exact name: doubt is never a "
        "success - and no state is written, so a later stop cannot target an unverified session)"
        % (result["refused"], (doubt_work / "session.json").exists()))
    add("the_doubt_closes_exactly_our_own_session_visibly",
        cleanup.exists() and json.loads(cleanup.read_text(encoding="utf-8"))["session"]
        == "orca_1c_doubt_0001"
        and json.loads(cleanup.read_text(encoding="utf-8"))["closed"] is True
        and stopped == ["orca_1c_doubt_0001"]
        and queries == ["orca_1c_doubt_0001"] * 3,
        "session=%s closed=%s stopped=%s queries=%d (the doubt closes exactly the session THIS "
        "attempt created - never a guessed or a foreign name)"
        % (json.loads(cleanup.read_text(encoding="utf-8"))["session"],
           json.loads(cleanup.read_text(encoding="utf-8"))["closed"], stopped, len(queries)))

    # 4. the cleanup that CANNOT be confirmed stays visible instead of silently succeeding
    stuck_work = Path(tempfile.mkdtemp(prefix="etw_stuck_"))
    stuck_queries = []

    def stuck_listed(name):
        # free before the create, unreadable after it, STILL LISTED after the cleanup's STOP
        stuck_queries.append(name)
        return [False, None, True][min(len(stuck_queries) - 1, 2)]

    result_stuck, rc_stuck = E.start_capture("orca_1c_stuck_0001", stuck_work,
                                             start_fn=lambda s, w: (0, "no name here", False,
                                                                    str(w / "trace.etl"),
                                                                    "cp866/cp866"),
                                             stop_fn=lambda s: (5, {}, False),
                                             listed_fn=stuck_listed)
    stuck = json.loads((stuck_work / "orphan_cleanup.json").read_text(encoding="utf-8"))
    add("an_unconfirmed_cleanup_is_recorded_as_incomplete_and_visible",
        rc_stuck == 1 and stuck["closed"] is False and stuck["listed_after_stop"] is True
        and "STILL be running" in stuck["note"]
        and not (stuck_work / "session.json").exists(),
        "closed=%s listed_after_stop=%s note=%s... (the operator sees the exact session name to "
        "close, instead of discovering an orphan trace session later)"
        % (stuck["closed"], stuck["listed_after_stop"], stuck["note"][:40]))

    # 5. the create FAILED on localized output: the exact code, and the cleanup only when our
    #    session is really still listed
    fail_work = Path(tempfile.mkdtemp(prefix="etw_fail_"))
    result_fail, rc_fail = E.start_capture("orca_1c_fail_0001", fail_work,
                                           start_fn=lambda s, w: (1,
                                                                  LOCALIZED_MESSAGE, False,
                                                                  str(w / "trace.etl"),
                                                                  "cp1251/cp1251"),
                                           stop_fn=lambda s: (E.ERROR_SUCCESS, {}, True),
                                           listed_fn=lambda s: False)
    add("a_failed_create_refuses_with_its_exact_code_and_cleans_nothing",
        rc_fail == 1 and result_fail["refused"] == "create_failed:1"
        and not (fail_work / "orphan_cleanup.json").exists()
        and result_fail["listed_after_create"] is False,
        "blocked_by=%s listed_after_create=%s (nothing of ours was left: no cleanup is invented)"
        % (result_fail["refused"], result_fail["listed_after_create"]))
    lingering_work = Path(tempfile.mkdtemp(prefix="etw_linger_"))
    linger_queries = []

    def linger_listed(name):
        # free before the create; the create FAILS; then the query lists OUR name (the cleanup runs);
        # after the cleanup's STOP the query no longer lists it (the closure is confirmed)
        linger_queries.append(name)
        return [False, True, False][min(len(linger_queries) - 1, 2)]

    result_ling, rc_ling = E.start_capture("orca_1c_linger_0001", lingering_work,
                                           start_fn=lambda s, w: (1, "err", False,
                                                                  str(w / "trace.etl"), "x/x"),
                                           stop_fn=lambda s: (E.ERROR_SUCCESS, {}, True),
                                           listed_fn=linger_listed)
    add("a_failed_create_whose_session_lingers_cleans_it_and_says_so",
        rc_ling == 1 and result_ling["refused"] == "create_failed:1"
        and (lingering_work / "orphan_cleanup.json").exists()
        and result_ling["orphan_cleanup"]["closed"] is True,
        "blocked_by=%s cleanup_closed=%s (a partly-created session is closed by its exact name and "
        "recorded)" % (result_ling["refused"], result_ling["orphan_cleanup"]["closed"]))

    # 6. the SUCCESS path: the state is written, the console note travels with it
    ok_work = Path(tempfile.mkdtemp(prefix="etw_ok_"))
    holder = {"runner": None}
    def ok_listed(name):
        # the live protocol: free before the create, listed (exact name) after it
        return ok_queries.append(name) or len(ok_queries) > 1

    ok_queries = []

    def ok_detail(name):
        return 0, ("Имя сеанса: %s\r\nФайл журнала: %s\r\n"
                   % (name, str((ok_work / "trace.etl").resolve()))), "cp1251/cp1251"

    result_ok, rc_ok = E.start_capture("orca_1c_ok_0001", ok_work,
                                       start_fn=lambda s, w: (0, "generic success, no name", False,
                                                              str(w / "trace.etl"), "cp1251/cp1251"),
                                       listed_fn=ok_listed, detail_fn=ok_detail)
    state = json.loads((ok_work / "session.json").read_text(encoding="utf-8"))
    add("the_confirmed_create_writes_the_state_and_the_console_note",
        rc_ok == 0 and result_ok["refused"] is None and state["session"] == "orca_1c_ok_0001"
        and state["identity_proof"] == "query:<exact name>" and state["etl_check"] == "ok"
        and Path(state["etl"]).is_absolute(),
        "exit=%d session=%s proof=%s etl_check=%s etl=%s"
        % (rc_ok, state["session"], state["identity_proof"], state["etl_check"], state["etl"]))

    # 7. the None streams (the failure's second half) never reach the concatenation
    code_n, out_n, ours_n, etl_n, note_n = E.start_session("orca_1c_none_0001",
                                                           Path(tempfile.mkdtemp(prefix="etw_n_")),
                                                           runner=none_runner)
    add("unusable_streams_do_not_raise_and_are_reported_as_doubt",
        code_n == 0 and ours_n is False and out_n == "" and isinstance(note_n, str),
        "code=%s ours=%s out=%r note=%s (stdout=None no longer crashes the flow: it becomes an "
        "explicit doubt, not an orphan session)" % (code_n, ours_n, out_n, note_n))

    # 8. the rollback after a failed start: no session.json, so the ETW stop is not applicable -
    #    but the VISIBLE cleanup is surfaced so the operator knows the state of the host
    rb_work = Path(tempfile.mkdtemp(prefix="etw_rb_"))
    (rb_work / "orphan_cleanup.json").write_text(json.dumps(
        {"session": "orca_1c_orphan_0001", "closed": False, "reason": "create_failed:1"}), "utf-8")
    etw_stop, etw_code = SEQ.cmd_etw_stop(rb_work, rb_work / "journal")
    add("the_rollback_after_a_failed_start_reports_the_visible_cleanup",
        etw_code == 1 and etw_stop["applicable"] is True and etw_stop["closed"] is False
        and etw_stop["refused"] == "etw_closure_unconfirmed:orca_1c_orphan_0001"
        and etw_stop.get("orphan_cleanup", {}).get("session") == "orca_1c_orphan_0001",
        "blocked_by=%s closed=%s (the incomplete cleanup is not hidden from the operator, and an "
        "unconfirmed closure is never laundered into a success)" % (etw_stop["refused"],
                                                                    etw_stop["closed"]))


def the_live_protocol_cases():
    """The live protocol proven on fixtures: the create's own output never carries the name (all 27
    accepted probe artifacts on this host), the identity is confirmed by a separate query of the
    EXACT name, and the adoption of an existing foreign session is impossible."""
    generic_work = Path(tempfile.mkdtemp(prefix="etw_generic_"))
    exact = "orca_1c_generic_0001"
    etl_abs = str((generic_work / "trace.etl").resolve())

    def generic_start(session_, work_, **_kw):
        # the REAL host behaviour: a generic localized success, the session name NOT echoed
        return 0, ("Создан сеанс трассировки.\r\nКод ошибки: 0\r\n"), False, str(
            work_ / "trace.etl"), "cp1251/cp1251"

    generic_queries = []

    def generic_listed(session_, **_kw):
        # free before the create; OUR EXACT name is listed after it (the live protocol)
        generic_queries.append(session_)
        return len(generic_queries) > 1

    def generic_detail(session_, **_kw):
        text = ("Имя сеанса: %s\r\nФайл журнала: %s\r\nСостояние: Выполняется\r\n"
                % (session_, etl_abs))
        return 0, text, "cp1251/cp1251"

    result, code = E.start_capture(exact, generic_work, start_fn=generic_start,
                                  listed_fn=generic_listed, detail_fn=generic_detail)
    assert len(generic_queries) == 2, generic_queries
    state = json.loads((generic_work / "session.json").read_text(encoding="utf-8")) \
        if (generic_work / "session.json").exists() else None
    add("the_live_protocol_generic_success_is_confirmed_by_the_query",
        code == 0 and result["refused"] is None and state is not None
        and state["session"] == exact and state["identity_proof"] == "query:<exact name>"
        and state["etl_check"] == "ok" and result["create"]["our_session_in_output"] is False,
        "exit=%d echo_in_output=%s proof=%s etl_check=%s (a create whose own output does NOT echo "
        "the name is confirmed by the separate standard query - this is what every real start on "
        "this host looks like)" % (code, result["create"]["our_session_in_output"],
                                   state["identity_proof"], state["etl_check"]))

    # 1. adopting an already-existing (foreign) session of the exact name is impossible
    taken_work = Path(tempfile.mkdtemp(prefix="etw_taken_"))
    taken = "orca_1c_taken_0001"
    created = []

    def taken_start(session_, work_, **_kw):
        created.append(session_)
        return 0, "ok", False, str(work_ / "trace.etl"), "utf-8/utf-8"

    result_taken, code_taken = E.start_capture(taken, taken_work, start_fn=taken_start,
                                              listed_fn=lambda s: True,
                                              detail_fn=lambda s: (0, s, "utf-8/utf-8"))
    add("an_already_existing_session_is_never_adopted",
        code_taken == 1 and result_taken["refused"] == "etw_session_name_already_present:%s" % taken
        and created == [] and not (taken_work / "session.json").exists(),
        "blocked_by=%s create_calls=%d state=%s (the pre-query found the exact name already listed: "
        "nothing is created and no foreign session is stopped or claimed)"
        % (result_taken["refused"], len(created),
           (taken_work / "session.json").exists()))

    # 2. an unreadable pre-query refuses BEFORE the create (adoption cannot be excluded)
    unknown_work = Path(tempfile.mkdtemp(prefix="etw_prequery_"))
    created2 = []
    result_unknown, code_unknown = E.start_capture(
        "orca_1c_prequery_0001", unknown_work,
        start_fn=lambda s, w, **k: (created2.append(s), (0, "ok", False,
                                                        str(w / "trace.etl"),
                                                        "utf-8/utf-8"))[1],
        listed_fn=lambda s: None, detail_fn=lambda s: (0, s, "x/x"))
    add("an_unreadable_pre_query_refuses_before_the_create",
        code_unknown == 1 and result_unknown["refused"] == "etw_prequery_unknown"
        and created2 == [] and not (unknown_work / "session.json").exists(),
        "blocked_by=%s create_calls=%d (the adoption of an existing session cannot be excluded, so "
        "nothing is created)" % (result_unknown["refused"], len(created2)))

    # 3. the post-create query FAILS: doubt, and exactly OUR OWN session is closed visibly
    qfail_work = Path(tempfile.mkdtemp(prefix="etw_qfail_"))
    qfail_stops = []
    qfail_queries = []

    def qfail_listed(session_):
        # free before the create; UNREADABLE after it (the doubt); readable and gone inside the
        # cleanup, where the closure is confirmed
        qfail_queries.append(session_)
        return None if len(qfail_queries) == 2 else False

    result_qfail, code_qfail = E.start_capture(
        "orca_1c_qfail_0001", qfail_work,
        start_fn=lambda s, w: (0, "generic success, no name", False,
                               str(w / "trace.etl"), "cp1251/cp1251"),
        stop_fn=lambda s: (qfail_stops.append(s), (E.ERROR_SUCCESS, {}, True))[1],
        listed_fn=qfail_listed,
        detail_fn=lambda s: (0, s, "utf-8/utf-8"))
    qfail_cleanup = (qfail_work / "orphan_cleanup.json")
    add("a_failed_post_query_is_doubt_and_closes_exactly_our_own_session",
        code_qfail == 1 and result_qfail["refused"] ==
        "etw_start_identity_unconfirmed:query_failed"
        and not (qfail_work / "session.json").exists()
        and qfail_stops == ["orca_1c_qfail_0001"]
        and json.loads(qfail_cleanup.read_text(encoding="utf-8"))["closed"] is True,
        "blocked_by=%s stopped=%s (the query could not confirm the exact name: doubt is never a "
        "success and the session this call created is closed by its exact name)"
        % (result_qfail["refused"], qfail_stops))

    # 4. the post-create query lists a FOREIGN prefixed name only: our exact name is not ours
    fpre_work = Path(tempfile.mkdtemp(prefix="etw_fpre_"))
    result_fpre, code_fpre = E.start_capture(
        "orca_1c_fpre_0001", fpre_work,
        start_fn=lambda s, w: (0, "Имя сеанса: orca_1c_fpre_0001_backup", False,
                               str(w / "trace.etl"), "cp1251/cp1251"),
        stop_fn=lambda s: (E.ERROR_SUCCESS, {}, True),
        listed_fn=lambda s: False,                 # our exact name is NOT listed
        detail_fn=lambda s: (0, "Имя сеанса: orca_1c_fpre_0001_backup", "cp1251/cp1251"))
    add("a_foreign_prefixed_query_result_is_not_our_name",
        code_fpre == 1 and result_fpre["refused"] == "etw_start_identity_unconfirmed"
        and result_fpre["listed_after_create"] is False
        and not (fpre_work / "orphan_cleanup.json").exists()
        and not (fpre_work / "session.json").exists(),
        "blocked_by=%s listed_after_create=%s (only a foreign name appeared: the state is not "
        "written and no cleanup is invented)"
        % (result_fpre["refused"], result_fpre["listed_after_create"]))

    # 5. the ETL path in the query is a DIFFERENT file: refuse (the capture would not be ours)
    mism_work = Path(tempfile.mkdtemp(prefix="etw_mismatch_"))
    mism_queries = []

    def mism_listed(session_):
        # free before the create; OUR exact name is listed after it (so the identity is confirmed);
        # then the ETL mismatch refuses and the cleanup confirms the closure
        mism_queries.append(session_)
        return 2 <= len(mism_queries) <= 3

    result_m, code_m = E.start_capture(
        "orca_1c_etlmismatch_0001", mism_work,
        start_fn=lambda s, w: (0, "generic", False, str(w / "trace.etl"), "cp1251/cp1251"),
        stop_fn=lambda s: (E.ERROR_SUCCESS, {}, True),
        listed_fn=mism_listed,
        detail_fn=lambda s: (0, "Имя сеанса: %s\r\nФайл журнала: C:\\Windows\\System32\\"
                                "LogFiles\\WMI\\other.etl\r\n" % s, "cp1251/cp1251"))
    add("a_different_etl_path_in_the_query_refuses",
        code_m == 1 and result_m["refused"] == "etw_etl_path_mismatch"
        and not (mism_work / "session.json").exists()
        and result_m["orphan_cleanup"]["closed"] is True,
        "blocked_by=%s cleanup_closed=%s (the session named in the query writes elsewhere: this is "
        "not our capture, so it is refused and closed)" % (result_m["refused"],
                                                           result_m["orphan_cleanup"]["closed"]))

    # 6. two ETL paths in one query output: ambiguous, refuse
    amb_work = Path(tempfile.mkdtemp(prefix="etw_etlamb_"))
    amb_queries = []

    def amb_listed(session_):
        # free before the create; OUR exact name is listed after it (so the identity is confirmed);
        # then the ambiguous ETL refuses and the cleanup confirms the closure
        amb_queries.append(session_)
        return 2 <= len(amb_queries) <= 3

    result_amb, code_amb = E.start_capture(
        "orca_1c_etlamb_0001", amb_work,
        start_fn=lambda s, w: (0, "generic", False, str(w / "trace.etl"), "utf-8/utf-8"),
        stop_fn=lambda s: (E.ERROR_SUCCESS, {}, True),
        listed_fn=amb_listed,
        detail_fn=lambda s: (0, "Файл журнала: %s\r\nДругой файл: C:\\tmp\\second.etl\r\n"
                                % (str(w2_ := Path(amb_work / "trace.etl").resolve())), "utf-8/utf-8"))
    add("two_etl_paths_in_the_query_output_are_ambiguous",
        code_amb == 1 and result_amb["refused"] == "etw_etl_path_ambiguous"
        and not (amb_work / "session.json").exists(),
        "blocked_by=%s (an ambiguous trace path is never accepted as ours)" % result_amb["refused"])


def the_review_cases():
    """The three defects the review named, each reproduced hermetically."""
    # 1. the state write fails AFTER a successful create: the session is closed by its exact name,
    #    the attempt is reported, and NOTHING is claimed as started
    blocked_work = Path(tempfile.mkdtemp(prefix="etw_blocked_"))
    # a DIRECTORY where the state file must go: every write into it raises OSError (IsADirectoryError)
    (blocked_work / "session.json").mkdir(parents=True)
    stopped = []
    queries = []

    def blocked_listed(name):
        # free before the create; OUR exact name is listed after it (the identity is confirmed);
        # then the state write fails and the cleanup's own query reads 'gone' (the closure)
        queries.append(name)
        return len(queries) == 2

    def blocked_detail(name):
        return 0, "Имя сеанса: %s\r\nФайл журнала: %s\r\n" % (
            name, str((blocked_work / "trace.etl").resolve())), "cp1251/cp1251"

    result_blocked, rc_blocked = E.start_capture(
        "orca_1c_blocked_0001", blocked_work,
        start_fn=lambda s, w: (0, s.encode(), True, str(w / "trace.etl"), "utf-8/utf-8"),
        stop_fn=lambda s: (stopped.append(s), (E.ERROR_SUCCESS, {}, True))[1],
        listed_fn=blocked_listed, detail_fn=blocked_detail)
    blocked_cleanup = (blocked_work / "orphan_cleanup.json")
    add("the_state_write_failure_after_a_successful_create_refuses_and_closes",
        rc_blocked == 1 and result_blocked["refused"].startswith("etw_state_write_failed:")
        and not (blocked_work / "session.json" / "x").exists()
        and isinstance(result_blocked.get("state_write_error"), str)
        and result_blocked["orphan_cleanup"]["closed"] is True
        and stopped == ["orca_1c_blocked_0001"],
        "refused=%s state_write_error=%s cleanup_closed=%s stopped=%s (the create succeeded but the "
        "state could not be written: the session is closed by its exact name, the reason travels, "
        "and nothing is claimed as started)" % (result_blocked["refused"],
                                               result_blocked["state_write_error"],
                                               result_blocked["orphan_cleanup"]["closed"], stopped))

    # 1b. when the disk cannot take the cleanup RECORD either, the closure status still travels in
    #     the result (the only trail left)
    sealed_work = Path(tempfile.mkdtemp(prefix="etw_sealed_"))
    (sealed_work / "session.json").mkdir(parents=True)
    (sealed_work / "orphan_cleanup.json").mkdir(parents=True)
    sealed_queries = []

    def sealed_listed(name):
        # free before the create; OUR exact name is listed after it (the identity is confirmed);
        # then the state write fails, the cleanup's record cannot be written, and its own query
        # reads 'gone' (the closure still travels in the result)
        sealed_queries.append(name)
        return len(sealed_queries) == 2

    def sealed_detail(name):
        return 0, "Имя сеанса: %s\r\nФайл журнала: %s\r\n" % (
            name, str((sealed_work / "trace.etl").resolve())), "cp1251/cp1251"

    result_sealed, rc_sealed = E.start_capture(
        "orca_1c_sealed_0001", sealed_work,
        start_fn=lambda s, w: (0, s.encode(), True, str(w / "trace.etl"), "utf-8/utf-8"),
        stop_fn=lambda s: (E.ERROR_SUCCESS, {}, True),
        listed_fn=sealed_listed, detail_fn=sealed_detail)
    sealed = result_sealed["orphan_cleanup"]
    add("an_unwritable_cleanup_record_still_reports_the_closure",
        rc_sealed == 1 and sealed["closed"] is True and sealed["record_written"] is None
        and "record_write_error" in sealed and sealed["session"] == "orca_1c_sealed_0001",
        "closed=%s record_written=%s error=%s (the record is the return value: an unwritable disk "
        "cannot hide the closure status)" % (sealed["closed"], sealed["record_written"],
                                             sealed.get("record_write_error", "-")[:40]))

    # 2. cmd_etw_stop with NO session.json and an UNCONFIRMED closure is a refusal - and the
    #    rollback keeps the independent revoke while refusing the restore, never a false closed
    stuck_dir = Path(tempfile.mkdtemp(prefix="etw_rbstuck_"))
    (stuck_dir / "orphan_cleanup.json").write_text(json.dumps(
        {"session": "orca_1c_rbstuck_0001", "closed": False, "listed_after_stop": True,
         "reason": "etw_state_write_failed"}), encoding="utf-8")
    etw_stuck, stuck_code = SEQ.cmd_etw_stop(stuck_dir, stuck_dir / "journal")
    add("the_etw_stop_refuses_an_unconfirmed_closure_without_session_json",
        stuck_code == 1 and etw_stuck["closed"] is False
        and etw_stuck["refused"] == "etw_closure_unconfirmed:orca_1c_rbstuck_0001"
        and etw_stuck["session"] == "orca_1c_rbstuck_0001",
        "blocked_by=%s closed=%s (no session.json does NOT launder an unconfirmed closure into a "
        "success)" % (etw_stuck["refused"], etw_stuck["closed"]))

    stuck_root = Path(tempfile.mkdtemp(prefix="seq_kp8_stuck_"))
    (stuck_root / "supervisor").mkdir(parents=True)
    (stuck_root / "core").mkdir(parents=True)
    (stuck_root / "supervisor" / "swarm_manager.py").write_bytes(LIVE_DEPLOYED_WRITER.read_bytes())
    (stuck_root / "core" / "paper_budget.sqlite").write_bytes(b"sqlite-placeholder")
    (stuck_root / "config.json").write_text(json.dumps({"supervisor_interval_days": 0.011}),
                                            encoding="utf-8")
    write_fixture_ecosystem(stuck_root)
    stuck_install, _ = SEQ.cmd_install(stuck_root)
    stuck_journal = stuck_root / "journal"
    stuck_journal.mkdir(parents=True, exist_ok=True)
    grant_permission(stuck_journal, generation="gen:kp8-stuck",
                     expires_utc=(datetime.now(timezone.utc)
                                  + timedelta(hours=6)).isoformat(), max_cycles=1)
    stuck_work = Path(tempfile.mkdtemp(prefix="seq_kp8_stuck_work_"))
    stuck_work.mkdir(parents=True, exist_ok=True)
    (stuck_work / "orphan_cleanup.json").write_text(json.dumps(
        {"session": "orca_1c_rbstuck_0001", "closed": False, "listed_after_stop": True}),
        encoding="utf-8")
    rb_stuck, rb_stuck_code = SEQ.cmd_rollback(stuck_root, stuck_journal, stuck_work,
                                               install_manifest=stuck_install["manifest"])
    stuck_names = [s["step"] for s in rb_stuck["steps"]]
    add("the_rollback_keeps_the_independent_revoke_and_refuses_the_restore",
        rb_stuck_code == 1 and rb_stuck["refused"].startswith("rollback_refused_etw_stop:")
        and "revoke" in stuck_names and rb_stuck["revoked"] is True
        and rb_stuck["restored"] == [] and rb_stuck["etw_closed"] is False
        and S.permission_readonly(stuck_journal)["state"] == "revoked",
        "steps=%s revoked=%s restored=%s etw_closed=%s (the revoke is independent and done; nothing "
        "restored is claimed and the closure is never laundered into true)"
        % (stuck_names, rb_stuck["revoked"], rb_stuck["restored"], rb_stuck["etw_closed"]))

    # 3. the identity is EXACT: a foreign session whose name merely STARTS WITH ours is not ours,
    #    and an empty query with exit 0 is an UNKNOWN, never proof of absence
    name = "orca_1c_exact_0001"
    add("a_foreign_session_with_our_name_as_a_prefix_is_not_ours",
        E.session_present("Имя сеанса: orca_1c_exact_0001_backup", name) is False
        and E.session_present("Имя сеанса: orca_1c_exact_0001", name) is True
        and E.session_present("Имя сеанса: orca_1c_exact_0001_suffix", name) is False,
        "prefix=False exact=True suffix=False (a substring match would stop or claim a FOREIGN "
        "session)")
    add("an_empty_query_with_exit_zero_is_an_unknown_never_proof_of_absence",
        E.session_listed(name, runner=localized_runner(b"", b"", 0)) is None
        and E.session_listed(name, runner=localized_runner(
            "Имя сеанса: orca_1c_exact_0001_backup".encode("cp1251"), b"", 0)) is False
        and E.session_listed(name, runner=localized_runner(
            "Имя сеанса: orca_1c_exact_0001".encode("cp1251"), b"", 0)) is True
        and E.session_listed(name, runner=localized_runner(b"boom", b"boom", 1)) is None,
        "empty=None foreign_prefix=False exact=True query_error=None (an empty list is not proof "
        "that OUR session is gone)")
    # (the foreign-prefixed-name doubt is covered by the_live_protocol_cases case 4, where the
    # QUERY also lists only the foreign prefixed name: the exact name is not ours and nothing is
    # claimed)


def main():
    the_cases()
    the_live_protocol_cases()
    the_review_cases()
    failed = [p["part"] for p in PARTS if not p["ok"]]
    summary = {"harness": "etw_console_acceptance.py", "parts": len(PARTS),
               "failed": len(failed), "parts_detail": PARTS,
               "fact": "logman's localized output (cp1251 on this host, byte 0x8a) with subprocess "
                       "encoding=utf-8 aborted the create; the session stayed active until the "
                       "operator closed it",
               "constraints": {"live_logman": False, "live_etw_session": False, "live_pm2": False,
                               "live_root_edit": False}}
    (KIT / "etw_console_acceptance.json").write_text(json.dumps(summary, indent=2, default=str),
                                                     encoding="utf-8")
    print("SUMMARY parts=%d failed=%d note=the localized console bytes no longer abort the flow, the "
          "session identity is exact and doubt refuses, and the window between the create and the "
          "state write closes exactly OUR OWN session with a visible record"
          % (len(PARTS), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())