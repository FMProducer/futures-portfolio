# The executable operator runbook for exactly ONE PAPER smoke

Branch `FMProducer/operator-preflight-kit` (nothing committed). This document is the ONE executable
sequence. Every path is exact, every expectation is a named verdict or an exit code, and ANY
non-zero exit stops the sequence and runs the MANDATORY rollback.

**What this document is not.** It was never executed on the live host from this terminal (offline
only: no PM2, no ETW, no working-root edit, no permission, no pilot, no commit; the live root was
only READ). The offline proofs are `operator_kit/operator_sequence_acceptance.py` - 28/28 phases -
and `operator_kit/etw_console_acceptance.py` - 25/25 - on a FIXTURE with substituted sources - which proves the ORDER and the refusals of these commands, NOT
their execution on the live swarm.

## 0. The variables (every path is explicit; nothing is inherited)

```powershell
$LIVE    = 'C:\Python\Prosperous_Bot\futures_portfolio'
$PY      = 'C:\Users\svsma\AppData\Local\Programs\Python\Python313\python.exe'
$KIT     = 'C:\Users\svsma\orca\workspaces\futures_portfolio\paper-decision-recorder-stage2\reports\paper_decision_recorder_stage3_20261202\operator_kit'
$WORK    = 'C:\orca\smoke_work'      # the token file, the manifest, the archive, the witness, ETW
$JOURNAL = "$WORK\journal"
$LOG     = "$LIVE\logs\err_supervisor_service.log"
New-Item -ItemType Directory -Force -Path $WORK, $JOURNAL | Out-Null
```

## The failure contract (MANDATORY on every non-zero exit)

```powershell
$script:Step = 0
$script:Barrier = $false      # set to $true ONLY AFTER `pm2 stop supervisor-service` succeeded:
                              # the service is restarted only then, never before anything changed
function Rollback {
    # The ETW obligation is the EXISTENCE of $WORK\session.json - written by `--start` in step 8,
    # BEFORE the reload in step 10. It is never a manual flag: an abort between the start and the
    # reload owns an ETW session just the same.
    if (Test-Path "$WORK\session.json") {
        & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE etw-stop --work-dir $WORK --journal-dir $JOURNAL
        if ($LASTEXITCODE -ne 0) {
            # the CAPTURE is not confirmed closed: `rollback` performs the INDEPENDENT revoke (the
            # shared-local signal, which closes the collection whatever the ETW session does) and
            # claims NOTHING restored. Resolve the session, then re-run the (idempotent) rollback.
            & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE rollback --journal-dir $JOURNAL `
                --work-dir $WORK --install-manifest "$LIVE\install_manifest.json"
            Write-Host "ETW CLOSURE NOT CONFIRMED - the independent revoke is done and reported; NOTHING is claimed as restored"
            return
        }
    }
    $rb = & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE rollback --journal-dir $JOURNAL `
              --work-dir $WORK --install-manifest "$LIVE\install_manifest.json" | Out-String
    if ($LASTEXITCODE -ne 0) {
        # the evidence is preserved FIRST: a standalone archive is still possible
        & $PY -B "$KIT\stop_collection.py" --journal-dir $JOURNAL --archive --work $WORK
        Write-Host "ROLLBACK FAILED - see the step's own exact reason above (nothing is claimed as restored)"
        return
    }
    # the ENV FILE restore, verified on its own: the bytes on disk equal the recorded BEFORE bytes
    Run 'env-restore (file)' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE env-restore }
    $envNow  = (Get-FileHash "$LIVE\ecosystem.config.js" -Algorithm SHA256).Hash.ToLower()
    $envBack = (Get-FileHash "$LIVE\ecosystem_before.js" -Algorithm SHA256).Hash.ToLower()
    if ($envNow -ne $envBack) {
        Write-Host "ENV FILE NOT RESTORED byte-identically ($envNow vs $envBack) - the host is NOT claimed as restored"
        return
    }
    # the SERVICE restore, verified on its own - only when the barrier stopped it, and only now
    if ($script:Barrier) {
        Run 'service restart' { pm2 startOrReload ecosystem.config.js --only supervisor-service --update-env }
        $st = & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE status --journal-dir $JOURNAL --service-log $LOG | Out-String
        if ($st -notmatch '"pm2":|"supervisor"') {
            Write-Host "SERVICE RESTORE NOT VERIFIED - see the status output above"
            return
        }
    }
    # The SMOKE verdict is reported from the rollback's own `verdict`: a CONFIRMED closure with
    # losses still restores the host, but the capture's data is degraded and NO successful smoke is
    # reported - a host restore is not a smoke success.
    if ($rb -match '"verdict": "refuse"') {
        Write-Host "HOST RESTORED, SMOKE REFUSED: the ETW closure was confirmed but the capture lost data ($($rb -replace '(?s)^.*"etw_data_refused": "([^"]*)".*$','$1')) - the smoke is a REFUSAL, not a success"
        return
    }
    Write-Host "HOST RESTORED AND VERIFIED: the writer at the BEFORE bytes, the recorder gone, the env file byte-identical"
}
function Run {
    param([string]$Name, [scriptblock]$Command, [int]$Expect = 0)
    $script:Step++
    Write-Host "STEP $script:Step $Name"
    & $Command
    if ($LASTEXITCODE -ne $Expect) {
        Write-Host "STEP $script:Step FAILED ($Name) exit=$LASTEXITCODE expected=$Expect - the MANDATORY rollback follows"
        Rollback
        throw "step $Name failed; the rollback reported the exact state - see its last line for what is (and is not) claimed"
    }
}
```

## 1. the PRE-GRANT gate - the read-only gate before anything changes

The preflight cannot answer the initial-record path before the permission exists: the expected
refusal is exactly `journal_dir_unset` (fail-closed, named). Checks 1-5 (PIN, the PM2 read, the
composition, the SQLite ledger, the ETW session rights) are still proven here. NOTHING is skipped.

```powershell
Run 'PRE-GRANT gate' {
    & $PY -B "$KIT\operator_preflight.py" --repo $LIVE --service-log $LOG
} -Expect 1
# expect: PREFLIGHT verdict=refuse blocker=journal_dir_unset
# any OTHER blocker is the exact reason to fix before step 2
```

## 2. the TARGET install (the owner's step; the drift check is the verifiable refusal)

```powershell
Run 'install --dry-run' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE install --dry-run }
Run 'install'         { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE install }
# dry-run changes nothing; install refuses target_base_drift:<file> (never overwrites the owner's
# uncommitted edits), target_already_installed:<file>, target_absent:<file>, staged_source_drift
```

## 3. the GRANT (the token is NEVER printed; the manifest is written by the grant)

```powershell
Run 'grant' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE grant `
                  --journal-dir $JOURNAL --token-file "$WORK\generation.txt" }
# writes: recorder_permission.json (max_cycles=1, an hours-scale deadline), the token file, and
# generation.json (the generation identifier + the one-way permission fingerprint, never the token)
```

## 4. the ENV PAIR - the operator's session AND the service's FILE

```powershell
$env:ORCA_DECISION_RECORDER_DIR        = $JOURNAL
$env:ORCA_DECISION_RECORDER_PERMISSION = (Get-Content "$WORK\generation.txt" -Raw).Trim()
# the value is never echoed; the pair must be in THIS session because the gate and the call read it
Run 'env-setup (the service)' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE env-setup `
                                   --journal-dir $JOURNAL --token-file "$WORK\generation.txt" }
Run 'env-setup is valid JS'    { node --check "$LIVE\ecosystem.config.js" }
```

## 5. the FULL online gate - must be `ready` (the same gate, never weakened)

```powershell
Run 'FULL online gate' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE preflight `
                            --journal-dir $JOURNAL --service-log $LOG }
# expect exactly: SEQ preflight blocked_by=- and PREFLIGHT verdict=ready blocker=- (exit 0)
# NO --expect: the roster is read from the ledger and reconciled against the live PM2 args
```

## 6. the BARRIER - stop the supervisor (a stopped process spawns no cycle child)

```powershell
Run 'barrier'   { pm2 stop supervisor-service }
$script:Barrier = $true          # ONLY now: the service may be (and will be) started back
Run 'status'    { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE status `
                      --journal-dir $JOURNAL --service-log $LOG }
# status must report the supervisor stopped, slot_free verdict=ok (anchors: 0) and a clean barrier
```

## 7. the STRICT barrier gate

```powershell
Run 'barrier gate' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE preflight --barrier `
                         --journal-dir $JOURNAL --service-log $LOG }
# expect exit 0; the refusals are the exact reason: supervisor_not_stopped:<status>,
# cycle_child_in_flight:<utc>, supervisor_singleton_violated:<n>, supervisor_service_offline:...
```

## 8. the ETW START and the witness ANCHOR - both BEFORE the initial

```powershell
Run 'ETW start' { & $PY -B "$KIT\etw_cycle_capture.py" --journal-dir $JOURNAL --work $WORK --start }
# expect ETW-START session=<name> blocker=- closed=- (exit 0). THE IDENTITY PROOF ON THIS HOST is a
# SEPARATE read-only query of the EXACT name (the independent audit of the 27 accepted probe
# artifacts shows every successful `logman create -ets` here returns code=0 with a localized output
# that does NOT carry the session name, while the list query DOES list it) - and the ETL path from
# that query is cross-checked against the one the create was given. The exact refusals are:
#   etw_session_name_already_present:<name>  the pre-query found the name already listed: nothing
#                                            is created and no foreign session is adopted;
#   etw_prequery_unknown                       the pre-query cannot be read, so adoption cannot be
#                                            excluded: nothing is created;
#   create_failed:<code>                      the create failed (+ the visible cleanup when the
#                                            query still lists OUR name);
#   etw_etl_path_mismatch / etw_etl_path_ambiguous   the query's trace path differs from ours or is
#                                            ambiguous: this is not our capture;
#   etw_start_identity_unconfirmed[:query_failed]   the query does not confirm OUR exact name: doubt
#                                            is never a success, our own session is closed by its
#                                            exact name and NOTHING is claimed as started;
#   etw_state_write_failed:<OSError>          the create succeeded and was confirmed but the state
#                                            could not be written: our own session is closed, the
#                                            reason travels, nothing is claimed as started.
# A session that starts after the initial is refused by the coverage check in step 12.

# the witness anchor with EXACT computed bounds (the live interval is 950 s; $To = now + 30 min):
$Now  = (Get-Date).ToUniversalTime()
$WFrom = $Now.AddMinutes(-1).ToString('yyyy-MM-ddTHH:mm:ssK')
$WTo   = $Now.AddMinutes(30).ToString('yyyy-MM-ddTHH:mm:ssK')
Run 'witness anchor' { & $PY -B "C:\Users\svsma\orca\workspaces\futures_portfolio\paper-decision-recorder-stage2\reports\paper_decision_recorder_stage3_20261202\live_witness.py" `
                           $LOG "$WORK\witness" --source-tz +02:00 --interval-id paper-smoke-1 `
                           --from-utc $WFrom --to-utc $WTo }
# expect slots=0 and skipped_preexisting_bytes > 0: only the bytes appended after this moment are
# observed. If the supervisor interval were longer than 30 min, raise $WTo before this step.
```

## 9. the barrier PRECYCLE - the ONE initial wallet_slice

```powershell
Run 'barrier precycle' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE precycle --barrier `
                            --journal-dir $JOURNAL --service-log $LOG --execute }
# expect exit 0 and exactly ONE initial process-scope wallet_slice; the refusals are the gate
# reason, the boundary reason, or anchor_already_present:<cycle_id> (a cycle already ran)
```

## 10. the START - the first (and last) writing cycle

```powershell
Run 'start (the owner reloads)' { pm2 startOrReload ecosystem.config.js --only supervisor-service --update-env }
Run 'start record' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE start --work $WORK `
                        --journal-dir $JOURNAL --reload-cmd 'pm2 startOrReload ecosystem.config.js --only supervisor-service --update-env' }
# the file-based reload re-reads the env block; max_cycles=1 makes this cycle the LAST one
```

## 11. the WAIT TICK - the anchor AND the finished cycle of the SAME cycle_id, ONE deadline

The anchor alone is never enough to stop the ETW: the decision (`final_plan`) and the closure
(`cycle_closure`) of the SAME cycle_id must also be on disk. Both polls share ONE deadline.

```powershell
$script:CycleId = $null
$Deadline = (Get-Date).ToUniversalTime().AddMinutes(20)
$DeadlineIso = $Deadline.ToString('yyyy-MM-ddTHH:mm:ssK')

# 11a. the anchor lands (read-only): the ONE observed cycle begins
while ((Get-Date).ToUniversalTime() -lt $Deadline) {
    $sf = & $PY -B "$KIT\stop_collection.py" --journal-dir $JOURNAL --slot-free 2>&1 | Out-String
    if ($sf -match '"detail": "anchor_already_present:([^"]+)"') { $script:CycleId = $Matches[1]; break }
    Start-Sleep -Seconds 5
}
if (-not $script:CycleId) {
    Write-Host 'WAIT TICK 11a timeout: no anchor landed - the MANDATORY rollback follows'
    Rollback; throw 'no observed cycle within the bound'
}
Write-Host "observed anchor: $script:CycleId"

# 11b. the SAME cycle's decision AND closure (read-only), under the SAME deadline.
# An anchor without them is NOT a finished cycle: the ETW stop is never run on one.
Run 'wait-cycle (final_plan + closure)' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE wait-cycle `
                                              --journal-dir $JOURNAL --cycle-id $script:CycleId `
                                              --deadline-utc $DeadlineIso }
# expect exit 0 with cycle_id/anchor_at/decision_at/closure_at; on timeout it refuses
# wait_timeout:cycle_incomplete:<cycle_id>:<missing> and the MANDATORY rollback follows
# a SECOND anchor is not waited for: max_cycles=1 forbids it; a second attempt writes nothing
```

## 12. the ETW STOP, the coverage check and the witness final read

```powershell
Run 'ETW stop' { & $PY -B "$KIT\etw_cycle_capture.py" --journal-dir $JOURNAL --work $WORK --stop }
# expect ETW-STOP session=<name> blocker=- (exit 0): ControlTraceW of THIS sequence's OWN session,
# the closure confirmed read-only (never listed) and the loss counters explicitly zero
$st = Get-Content "$WORK\session.json" -Raw | ConvertFrom-Json
$st.evidence | ConvertTo-Json -Depth 10 | Set-Content "$WORK\evidence.json"
Run 'ETW coverage check' { & $PY -B "$KIT\etw_cycle_capture.py" --journal-dir $JOURNAL `
                              --evidence "$WORK\evidence.json" --check }
Run 'witness final read' { & $PY -B "C:\Users\svsma\orca\workspaces\futures_portfolio\paper-decision-recorder-stage2\reports\paper_decision_recorder_stage3_20261202\live_witness.py" `
                               $LOG "$WORK\witness" --source-tz +02:00 --interval-id paper-smoke-1 `
                               --from-utc $WFrom --to-utc $WTo --log-complete }
# expect THE SAME slot as in step 11 and witnessed=1 (the receipt binds the real cycle_id)
```

## 13. the CLOSE - confirm -> revoke -> archive -> read-out (ONE order everywhere)

```powershell
Run 'close' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE close --journal-dir $JOURNAL `
                  --work-dir $WORK --witness-dir "$WORK\witness" --interval-id paper-smoke-1 }
# the steps in order: confirm_permission (the collection-time signal is captured ONCE) -> revoke
# (the one-cycle stop with its confirmed closure) -> archive (the read-out reads the ARCHIVE,
# never the live journal); writes interval_report.json/.md into $WORK
```

## 14. the ROLLBACK, the env restore and the service restart

```powershell
Run 'rollback' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE rollback --journal-dir $JOURNAL `
                     --work-dir $WORK --install-manifest "$LIVE\install_manifest.json" }
Run 'env-restore' { & $PY -B "$KIT\operator_sequence.py" --live-root $LIVE env-restore }
Run 'service restart' { pm2 startOrReload ecosystem.config.js --only supervisor-service --update-env }
# the rollback carries the archive forward (never rewrites it), restores swarm_manager.py from the
# kept BEFORE bytes with the sha256 verified, deletes decision_recorder.py, and env-restore returns
# ecosystem.config.js byte-identically
```

## The two orderings the review named, and how this runbook answers them

| The review's point | This runbook |
|---|---|
| step 1 requires a full preflight BEFORE the permission exists, yet that needs `initial_path_state` | step 1 is the PRE-GRANT gate whose exact, named, fail-closed refusal is `journal_dir_unset` (checks 1-5 still run); the FULL gate `ready` is step 5, after the grant and the env pair; the gate is NEVER weakened, only run twice |
| `sequence etw` was described as only recording commands, and the witness bounds were undefined literal placeholders | steps 8 and 12 call the ETW executable's REAL `--start`/`--stop`/`--check`, and the witness bounds are computed in the runbook (`now-1 min` .. `now+30 min`, the live interval being 950 s) |

| step 11 stopped the ETW on an ANCHOR alone, although `final_plan`/`closure` may still be absent | step 11b is the read-only `wait-cycle`: the anchor (11a) AND the decision AND the closure of the SAME `cycle_id`, under ONE common deadline; a timeout refuses `wait_timeout:cycle_incomplete:<cycle_id>:<missing>` and the stop is NOT run |
| the Rollback never stopped ITS OWN ETW session and promised `restored` regardless of the codes | the failure contract stops THIS sequence's own session first (`etw-stop`); a stop that cannot be confirmed makes the rollback refuse with the exact reason and claim nothing. Every restore is VERIFIED after the write, `service_restore` only records the owner's command, and every step's code travels in `codes` |

| `cmd_etw_stop` folded the zero-loss check into its success, so a confirmed closure with losses was treated as a failed stop and the rollback stopped there | the CLOSURE (the session is really stopped and confirmed not listed) is reported separately from the DATA QUALITY (the loss counters). Exit 0 means CLOSED; `data_refused`/`verdict` carry the losses |
| a confirmed closure with losses left the working service in a changed state | with a confirmed closure the rollback performs the VERIFIED revoke and the full host restore; the SMOKE verdict is a refusal (`"verdict": "refuse"`), never a success |
| the revoke was skipped when the ETW stop could not be confirmed | the permission REVOKE is INDEPENDENT of the closure (it is the shared-local signal the transport only reads), so it always runs, verified in its own step, and is reported even when nothing restored is claimed |
| the Rollback promised `restored` and the host restoration whatever the codes said, and `Run` then claimed `host was restored` unconditionally | the failure contract reads the rollback's own result: an unconfirmed closure claims NOTHING restored; the env FILE is verified byte-identically on its own; the SERVICE is restarted only when the barrier stopped it and verified through the read-only status; a confirmed closure with losses reports `HOST RESTORED, SMOKE REFUSED` |
| the ETW stop's obligation was tied to the reload having run | the obligation is the EXISTENCE of `$WORK\session.json` - written by `--start` in step 8, before the reload in step 10 |
| `cmd_env_restore` claimed "byte-identical" while a text-mode round-trip translated CRLF on Windows | the env setup and the restore are BYTE operations: the backup, the manifest hashes, the write and the on-disk verification all use bytes, and the restore verifies the bytes on disk against the recorded BEFORE hash |

| the localized `logman` output broke the flow (a byte such as 0x8a with `encoding="utf-8"`), the streams came back unusable, the concatenation raised and `session.json` was never written - while the session really stayed active | the logman output is read on BYTES and decoded defensively through the host's console codepage, the streams are never None so the concatenation cannot raise, the session identity is EXACT (the state is written only when the create's own output carries OUR name), DOUBT refuses with `etw_start_identity_unconfirmed`, and the window between the create and the state write closes exactly OUR OWN session with a VISIBLE record (`orphan_cleanup.json`) |
| the `-o` trace path was relative | it is resolved ABSOLUTE before the create, because logman resolves a relative one against ITS OWN working directory |
| the rollback after a failed start could not see that a session had been left | `cmd_etw_stop` surfaces the visible `orphan_cleanup.json` when there is no `session.json`, so nothing of ours is claimed stopped and the incomplete cleanup is not hidden |

| `start_capture` called `_write_state` with no OSError handling: a create that SUCCEEDED but could not be recorded left the session running with no state to stop it by | the state write is guarded: a failure refuses `etw_state_write_failed:<OSError>`, closes exactly OUR OWN session, and reports the whole attempt (the cleanup record, or the result/exit code when the record itself cannot be written) - never a success |
| `cmd_etw_stop` returned exit 0 with no `session.json` even when the visible `orphan_cleanup.closed` was False or the file was unreadable | an unconfirmed closure is a refusal with the exact reason (`etw_closure_unconfirmed:<session>`, `etw_closure_unknown:<session>`, `orphan_cleanup_unreadable:<exc>`), `closed` is never True, the rollback keeps the independent revoke and refuses the restore - `etw_closed` comes from the ETW stop's own detail, never from an exit code |
| the identity used a substring match, so a FOREIGN session whose name started with ours looked like ours, and an empty query with exit 0 looked like proof of absence | session names are matched as WHOLE TOKENS (`session_present`), and an empty query with exit 0 is an UNKNOWN (never proof of absence) |

| the identity was required in the CREATE's own output, but every successful `logman create -ets` on this host returns code=0 with a localized output that does NOT carry the session name (27 accepted probe artifacts) - so every real start would refuse | the identity is confirmed by a SEPARATE standard query of the EXACT name after the create (`logman query "<name>" -ets`), with the ETL path from that query cross-checked against the path the create was given; the create's echo is only an additional confirmation when it happens to carry the name |
| a session that already existed with the exact name could be adopted | the pre-query excludes adoption: an already-listed name (`etw_session_name_already_present`) or an unreadable pre-query (`etw_prequery_unknown`) refuses BEFORE anything is created |

## Offline status

Nothing in this runbook was executed on the live host from this terminal: no live PM2 stop/start, no
ETW session (this token is not an ETW session creator: Administrator=False), no install, no grant,
no revoke, no working-root edit, no permission, no pilot, no commit. The 0/+32 gate and the 14-day
pilot stay CLOSED. The fixture proofs are `operator_sequence_acceptance.py` - 28/28 - and
`etw_console_acceptance.py` - 25/25 - which are NOT an execution of these commands on the live
swarm.