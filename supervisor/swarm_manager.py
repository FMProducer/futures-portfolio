import asyncio
import json
import logging
import os
import time
import math
import random
import re
import sys
import shutil
import copy
import hashlib
from typing import Dict, List, Set, Any
from decimal import Decimal, InvalidOperation
from pathlib import Path

# The supervisor service executes this file directly. Its operator imports
# must resolve to this same manager, including all module-global guards.
if __name__ == "__main__":
    project_root = str(Path(__file__).resolve().parent.parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    import supervisor
    canonical_name = "supervisor.swarm_manager"
    current_module = sys.modules[__name__]
    if sys.modules.get(canonical_name, current_module) is not current_module:
        raise RuntimeError("Duplicate supervisor manager module")
    sys.modules[canonical_name] = current_module
    supervisor.swarm_manager = current_module
    __package__ = "supervisor"


# Загрузка окружения
from core.bank_pilot_roles import paper_child_environment, require_clean_startup_environment
if __name__ == "__main__":
    require_clean_startup_environment()

from scanner.rank_tickers import main as run_scanner
from core.storage import safe_load_json, safe_save_json, safe_load_json_sync, safe_save_json_sync, update_json
from core.connector import BinanceConnector
from core.pm2_status import read_pm2_status
from core import siphoning
from core.executor import validate_paper_positions, require_bounded_real_execution

# Настройка логирования
BASE_PATH = Path(__file__).resolve().parent.parent
CORE_PATH = BASE_PATH / "core"  # State-файлы хранятся в core/
log_dir = BASE_PATH / "logs"
log_dir.mkdir(parents=True, exist_ok=True)

def setup_logger():
    l = logging.getLogger("Supervisor")
    l.setLevel(logging.INFO)
    # Clear existing handlers if any
    if l.handlers:
        l.handlers.clear()
    
    formatter = logging.Formatter("%(asctime)s %(levelname)s: %(message)s")
    
    # File Handler
    fh = logging.FileHandler(log_dir / "supervisor.log", encoding="utf-8")
    fh.setFormatter(formatter)
    l.addHandler(fh)
    
    # Stream Handler
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(formatter)
    l.addHandler(sh)
    
    # Prevent propagation to root logger
    l.propagate = False
    return l

logger = setup_logger()

CONFIG_PATH = str(BASE_PATH / "config.json")

# Restart guard: track last start time per ticker to prevent rapid restarts
_RESTART_COOLDOWN_SEC = 30
_last_start_time: dict[str, float] = {}

REAL_HEARTBEAT_MAX_AGE_SEC = 120
REAL_PROCESS_START_TOLERANCE_MS = 300000
_UNSET = object()


def real_stop_marker_path(core_path, ticker):
    return Path(core_path) / f"operator_stop_{ticker}.json"


def read_real_stop_marker(core_path, ticker):
    path = real_stop_marker_path(core_path, ticker)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"ticker": ticker, "status": "unknown"}
    except (OSError, ValueError):
        return {"ticker": ticker, "status": "unknown", "reason": "unreadable stop marker"}


def real_heartbeat_age(core_path, ticker):
    from datetime import datetime
    log_path = Path(core_path) / "logs" / f"real_{ticker}.log"
    if not log_path.is_file():
        return None
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if "Heartbeat" not in line and "heartbeat" not in line:
            continue
        try:
            stamp = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").timestamp()
        except (ValueError, IndexError):
            continue
        return time.time() - stamp
    return None


async def confirm_real_owner(ticker, owner=None, config=None):
    """Confirm active owner identity, start time and heartbeat freshness, or raise unknown."""
    from core.real_allocation import active_owner
    from core.funding import live_snapshot_pair_error
    if owner is None:
        owner = active_owner(BASE_PATH)
    if not owner or owner.get("ticker") != ticker:
        raise ValueError("REAL owner identity missing or mismatched")
    state_path = CORE_PATH / f"real_state_{ticker}.json"
    wallet_path = CORE_PATH / f"shadow_state_{ticker}.json"
    error = live_snapshot_pair_error(str(state_path), str(wallet_path), ticker)
    if error:
        raise ValueError(f"REAL owner snapshots unconfirmed: {error}")
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        wallet = json.loads(wallet_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"REAL owner snapshots unreadable: {error}")
    allocation = (state.get("live_funding") or {}).get("allocation")
    if allocation != owner or state.get("base_ticker") != ticker or wallet.get("base_ticker") != ticker:
        raise ValueError("REAL owner identity does not match snapshots")
    started_at, snapshot_ms = state.get("started_at"), owner.get("snapshot_ms")
    if (isinstance(started_at, bool) or not isinstance(started_at, (int, float))
            or not math.isfinite(started_at) or started_at <= 0
            or type(snapshot_ms) is not int or snapshot_ms <= 0):
        raise ValueError("REAL owner start time missing")
    if abs(started_at * 1000 - snapshot_ms) > 2000:
        raise ValueError("REAL owner start time does not match receipt")
    try:
        processes = await get_pm2_processes()
    except Exception as error:
        raise ValueError(f"REAL process status unknown: {error}")
    if not isinstance(processes, list):
        raise ValueError("REAL process status unknown")
    proc_name = f"real-{ticker.replace('USDT', '').lower()}"
    matches = [p for p in processes if isinstance(p, dict) and p.get("name") == proc_name]
    if len(matches) != 1:
        raise ValueError(f"REAL process identity unconfirmed: expected one {proc_name}, got {len(matches)}")
    process = matches[0]
    pm2_env = process.get("pm2_env") if isinstance(process.get("pm2_env"), dict) else {}
    pid = process.get("pid")
    if (pm2_env.get("status") != "online" or isinstance(pid, bool)
            or not isinstance(pid, int) or pid <= 0):
        raise ValueError("REAL process PID stale or offline")
    args = pm2_env.get("args")
    if (not isinstance(args, list) or "--real" not in args
            or not any(a == "--ticker" and i + 1 < len(args) and args[i + 1] == ticker
                       for i, a in enumerate(args))):
        raise ValueError("REAL process identity arguments unconfirmed")
    process_start = pm2_env.get("pm_uptime")
    if (isinstance(process_start, bool) or not isinstance(process_start, (int, float))
            or not math.isfinite(process_start) or process_start <= 0):
        raise ValueError("REAL process start time missing")
    if abs(float(process_start) - snapshot_ms) > REAL_PROCESS_START_TOLERANCE_MS:
        raise ValueError("REAL process start time does not match owner")
    heartbeat_age = real_heartbeat_age(CORE_PATH, ticker)
    if (heartbeat_age is None or not math.isfinite(heartbeat_age)
            or heartbeat_age < 0 or heartbeat_age >= REAL_HEARTBEAT_MAX_AGE_SEC):
        raise ValueError("REAL owner heartbeat freshness unconfirmed")
    return {"owner_id": owner.get("id"), "process_name": proc_name, "pid": pid,
            "pm_uptime": process_start, "snapshot_ms": snapshot_ms,
            "started_at": started_at, "heartbeat_age_sec": round(heartbeat_age, 3)}


# PM2 command completion only means a launch may have escaped the caller.
# ACK is a bounded, independently observed receipt and live lineage, not a restart permission.
MANUAL_ACK_TIMEOUT_SEC = 20.0
MANUAL_ACK_POLL_SEC = 0.10
MANUAL_ACK_CLOCK_TOLERANCE_MS = 1000

def _ack_digest(raw):
    return hashlib.sha256(raw).hexdigest()

def _ack_path(ticker, status):
    if ticker != "TRUSTUSDT" or status not in ("confirmed", "unknown"):
        raise ValueError("Invalid manual worker ACK scope")
    return CORE_PATH / f"manual_market_worker_ack_{status}_{ticker}.json"

def _ack_files(ticker, owner, attempt):
    from core import manual_market, real_allocation
    if real_allocation.active_owner(BASE_PATH) != owner:
        raise ValueError("ACK owner changed")
    current = manual_market.read_attempt(BASE_PATH, ticker)
    if (not isinstance(current,dict) or current.get("status") != "complete"
            or any(current.get(k) != attempt.get(k) for k in ("owner_id","attempt_id","approval_sha256","account_key","ticker"))):
        raise ValueError("ACK attempt changed/unconfirmed")
    start_raw = manual_market.worker_start_path(BASE_PATH).read_bytes()
    consume_raw = manual_market.worker_consume_path(BASE_PATH).read_bytes()
    ready_raw = manual_market.worker_ready_path(BASE_PATH).read_bytes()
    claim_raw = manual_market.approval_claim_path(BASE_PATH).read_bytes()
    start, consume, ready = map(json.loads,(start_raw,consume_raw,ready_raw))
    checked = manual_market.verify_manual_worker_ready(BASE_PATH, owner)
    if checked != ready:
        raise ValueError("ACK READY changed during read")
    if (start.get("root") != str(BASE_PATH.resolve()) or start.get("ticker") != ticker
            or start.get("owner_id") != owner.get("id") or start.get("account_key") != owner.get("account_key")
            or start.get("attempt_id") != attempt.get("attempt_id")
            or start.get("approval_sha256") != attempt.get("approval_sha256")
            or start.get("approval_sha256") != _ack_digest(claim_raw)
            or start.get("source_sha256") != manual_market.approval_source_pins()
            or start.get("config_sha256") != manual_market.config_digest(CONFIG_PATH)
            or not isinstance(start.get("token_sha256"), str)
            or re.fullmatch(r"[a-f0-9]{64}", start["token_sha256"]) is None
            or consume.get("start_sha256") != _ack_digest(start_raw)
            or ready.get("consume_sha256") != _ack_digest(consume_raw)
            or any(consume.get(k) != v for k,v in start.items())
            or ready.get("pid") != consume.get("pid")
            or ready.get("owner_id") != owner.get("id")
            or ready.get("account_key") != owner.get("account_key")):
        raise ValueError("ACK receipt chain/binding mismatch")
    values=(start.get("started_ms"),consume.get("consumed_ms"),ready.get("ready_ms"),start.get("expires_ms"))
    if (any(type(x) is not int or x <= 0 for x in values)
            or not values[0] <= values[1] < values[3]
            or not values[1] <= values[2] <= time.time_ns()//1_000_000):
        raise ValueError("ACK receipt timestamps invalid")
    return {"start":start,"consume":consume,"ready":ready,"hashes":{
        "approval_sha256":_ack_digest(claim_raw),"start_sha256":_ack_digest(start_raw),
        "consume_sha256":_ack_digest(consume_raw),"ready_sha256":_ack_digest(ready_raw)}}

def _normalized_path(value, base=None):
    if not isinstance(value,str) or not value:
        raise ValueError("ACK process path missing")
    p=Path(value)
    if base is not None and not p.is_absolute():p=Path(base)/p
    return os.path.normcase(str(p.resolve()))

def _ack_args(args, ticker, token_sha):
    # The literal operator-issued script arguments; no implicit REAL or extra modes.
    if (not isinstance(args,list) or len(args)!=7
            or args[:6] != ["--config","config.json","--ticker",ticker,"--real","--manual-worker-token"]
            or not isinstance(args[6],str)
            or _ack_digest(args[6].encode("ascii")) != token_sha):
        raise ValueError("ACK worker argv/nonce mismatch")
    return _ack_digest(json.dumps(args,separators=(",",":"),ensure_ascii=False).encode("utf-8"))

def _ack_row(rows, ticker, token_sha):
    if not isinstance(rows,list):
        raise ValueError("ACK PM2 roster unknown")
    real_rows=[]
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get("name"),str):
            raise ValueError("ACK PM2 roster invalid")
        env=row.get("pm2_env")
        args=(env or {}).get("args",[]) if isinstance(env,dict) else []
        if row["name"].startswith("real-") or "--real" in args:
            real_rows.append(row)
    if len(real_rows)!=1 or real_rows[0]["name"]!="real-"+ticker[:-4].lower():
        raise ValueError("ACK PM2 foreign/multiple/absent REAL row")
    row=real_rows[0]; env=row.get("pm2_env")
    if (not isinstance(env,dict) or env.get("status")!="online"
            or type(row.get("pid")) is not int or row["pid"]<=0
            or type(row.get("pm_id")) is not int
            or type(env.get("pm_uptime")) is not int or env["pm_uptime"]<=0):
        raise ValueError("ACK PM2 identity/status unknown")
    script=_normalized_path(env.get("pm_exec_path"), BASE_PATH)
    interpreter=_normalized_path(env.get("exec_interpreter"), BASE_PATH)
    if (script!=_normalized_path(str(BASE_PATH/"core/main.py"))
            or interpreter!=_normalized_path(sys.executable)):
        raise ValueError("ACK PM2 script/interpreter mismatch")
    return {"pid":row["pid"],"pm_id":row["pm_id"],"pm_uptime":env["pm_uptime"],
            "name":row["name"],"script":script,"interpreter":interpreter,
            "argv_sha256":_ack_args(env.get("args"),ticker,token_sha)}

def observe_manual_worker_lineage(wrapper_pid, child_pid):
    """Narrow read-only OS observation of the exact claimed wrapper and worker.
    If psutil/permissions/identity are unavailable, ACK is unknown, never guessed.
    """
    import psutil
    def snapshot(pid):
        p=psutil.Process(pid)
        if not p.is_running() or p.status() in (psutil.STATUS_ZOMBIE,psutil.STATUS_DEAD):
            raise ValueError("ACK OS process not alive")
        return {"pid":p.pid,"parent_pid":p.ppid(),"created_ms":round(p.create_time()*1000),
                "exe":p.exe(),"cwd":p.cwd(),"argv":p.cmdline()}
    wrapper=snapshot(wrapper_pid)
    worker=snapshot(child_pid)
    # Exact direct descendant (or direct interpreter, no wrapper indirection).
    children=psutil.Process(wrapper_pid).children(recursive=False)
    # Windows venv launcher may own the OS Console Host as well as Python.
    # Treat only the exact System32 console host as auxiliary, never a second worker.
    relevant=[]; consoles=[]
    expected_console=_normalized_path(str(Path(os.environ.get("SystemRoot",r"C:\\Windows"))/"System32/conhost.exe"))
    for proc in children:
        if os.name=="nt" and proc.name().lower()=="conhost.exe" and _normalized_path(proc.exe())==expected_console:
            consoles.append({"pid":proc.pid,"parent_pid":proc.ppid(),
                             "created_ms":round(proc.create_time()*1000),"exe":expected_console})
        else:relevant.append(proc.pid)
    if wrapper_pid!=child_pid:
        if worker["parent_pid"]!=wrapper_pid or relevant != [child_pid]:
            raise ValueError("ACK wrapper-child lineage mismatch")
    elif relevant:
        raise ValueError("ACK direct interpreter has ambiguous child lineage")
    if (len(consoles)>1 or any(x["parent_pid"]!=wrapper_pid for x in consoles)
            or snapshot(wrapper_pid)!=wrapper or snapshot(child_pid)!=worker):
        raise ValueError("ACK process identity changed during observation")
    return {"wrapper":wrapper,"worker":worker,"aux_console":consoles}

def _ack_lineage(observation,row,receipts,ticker):
    if not isinstance(observation,dict) or set(observation)!={"wrapper","worker","aux_console"}:
        raise ValueError("ACK OS lineage absent")
    wrapper,child=observation["wrapper"],observation["worker"]
    if (wrapper.get("pid")!=row["pid"] or child.get("pid")!=receipts["ready"]["pid"]
            or (wrapper["pid"]!=child["pid"] and child.get("parent_pid")!=wrapper["pid"])):
        raise ValueError("ACK wrong wrapper/worker PID lineage")
    born,worker_born=wrapper.get("created_ms"),child.get("created_ms")
    start=receipts["start"]["started_ms"]; consumed=receipts["consume"]["consumed_ms"]
    tol=MANUAL_ACK_CLOCK_TOLERANCE_MS
    if (type(born) is not int or type(worker_born) is not int
            or abs(born-row["pm_uptime"])>tol
            or born+tol<start or worker_born+tol<born
            or worker_born>consumed+tol or born>consumed+tol):
        raise ValueError("ACK stale/recycled creation time")
    root=_normalized_path(str(BASE_PATH)); script=_normalized_path(str(BASE_PATH/"core/main.py"))
    expected_interpreter=_normalized_path(sys.executable)
    base_interpreter=_normalized_path(getattr(sys,"_base_executable",sys.executable))
    sanitized={}
    for role,info,exes in (("wrapper",wrapper,{expected_interpreter}),
                            ("worker",child,{expected_interpreter,base_interpreter})):
        cwd=_normalized_path(info.get("cwd"))
        argv=info.get("argv")
        if (cwd!=root or _normalized_path(info.get("exe")) not in exes
                or not isinstance(argv,list) or len(argv)<3
                or _normalized_path(argv[1],cwd)!=script):
            raise ValueError("ACK OS cwd/script/executable mismatch")
        # argv[0] may be the venv redirector or base interpreter on Windows.
        if _normalized_path(argv[0],cwd) not in {expected_interpreter,base_interpreter}:
            raise ValueError("ACK OS interpreter argv mismatch")
        args_digest=_ack_args(argv[2:],ticker,receipts["start"]["token_sha256"])
        if args_digest!=row["argv_sha256"]:
            raise ValueError("ACK OS/PM2 argv mismatch")
        sanitized[role]={"pid":info["pid"],"parent_pid":info["parent_pid"],
            "created_ms":info["created_ms"],"exe":_normalized_path(info["exe"]),
            "cwd":cwd,"script":script,"argv_sha256":args_digest}
    sanitized["aux_console"]=observation["aux_console"]
    return sanitized

async def _observe_manual_worker_ack(ticker,owner,attempt,config):
    proof=_ack_files(ticker,owner,attempt)
    confirmed=await confirm_real_owner(ticker,owner,config=config)
    row=_ack_row(await get_pm2_processes(),ticker,proof["start"]["token_sha256"])
    if confirmed["pid"]!=row["pid"] or confirmed["pm_uptime"]!=row["pm_uptime"]:
        raise ValueError("ACK PM2 row changed")
    lineage=_ack_lineage(await asyncio.to_thread(observe_manual_worker_lineage,row["pid"],proof["ready"]["pid"]),row,proof,ticker)
    proof2=_ack_files(ticker,owner,attempt)
    row2=_ack_row(await get_pm2_processes(),ticker,proof["start"]["token_sha256"])
    lineage2=_ack_lineage(await asyncio.to_thread(observe_manual_worker_lineage,row["pid"],proof["ready"]["pid"]),row2,proof2,ticker)
    if proof2!=proof or row2!=row or lineage2!=lineage:
        raise ValueError("ACK lineage/receipt changed during observation")
    age=real_heartbeat_age(CORE_PATH,ticker)
    if (age is None or age<0 or age>=REAL_HEARTBEAT_MAX_AGE_SEC
            or time.time_ns()//1_000_000-age*1000+MANUAL_ACK_CLOCK_TOLERANCE_MS<proof["ready"]["ready_ms"]):
        raise ValueError("ACK heartbeat precedes READY or is stale")
    return {"owner_id":owner["id"],"account_key":owner["account_key"],"ticker":ticker,
        "attempt_id":attempt["attempt_id"],"receipt_hashes":proof["hashes"],"token_sha256":proof["start"]["token_sha256"],
        "issued_ms":proof["start"]["started_ms"],"consumed_ms":proof["consume"]["consumed_ms"],
        "ready_ms":proof["ready"]["ready_ms"],"pm2":row,"lineage":lineage,"confirmation":confirmed,
        "worker_ready":proof["ready"],"observed_ms":time.time_ns()//1_000_000}

async def wait_manual_worker_ack(ticker,owner,attempt,config):
    deadline=time.monotonic()+MANUAL_ACK_TIMEOUT_SEC
    last="ACK absent"
    while time.monotonic()<deadline:
        remaining=deadline-time.monotonic()
        try:
            proof=await asyncio.wait_for(_observe_manual_worker_ack(ticker,owner,attempt,config),timeout=remaining)
            if time.monotonic()>=deadline:
                raise TimeoutError("ACK arrived after deadline")
            return proof,deadline
        except TimeoutError:
            if last=="ACK absent":last="ACK observation timed out"
            break
        except (OSError,ValueError,TypeError,KeyError,RuntimeError) as error:
            # No external exception text with a raw command/nonce is persisted.
            message=str(error)
            last=message if message.startswith("ACK ") else type(error).__name__
        await asyncio.sleep(min(MANUAL_ACK_POLL_SEC,max(0,deadline-time.monotonic())))
    raise ValueError("ACK deadline expired; "+last)

def persist_manual_worker_ack(ticker,proof,deadline):
    from core import manual_market
    if time.monotonic()>=deadline or _ack_path(ticker,"unknown").exists():
        raise ValueError("ACK deadline expired or already unknown")
    manual_market._exclusive_json(_ack_path(ticker,"confirmed"),{**proof,"status":"confirmed"},
                                  "ACK already recorded; no automatic retry")

def persist_manual_worker_unknown(ticker,owner,attempt,error):
    """Do not write state, wallet or allocation using pre-launch snapshots.
    The existing active owner/one-shot claim remains the reconciliation barrier.
    """
    from core import manual_market
    message=str(error)
    reason=message if message.startswith("ACK ") else type(error).__name__
    refs={}
    for name,p in (("approval",manual_market.approval_claim_path(BASE_PATH)),
                   ("start",manual_market.worker_start_path(BASE_PATH)),
                   ("consume",manual_market.worker_consume_path(BASE_PATH)),
                   ("ready",manual_market.worker_ready_path(BASE_PATH)),
                   ("state",CORE_PATH/f"real_state_{ticker}.json"),
                   ("wallet",CORE_PATH/f"shadow_state_{ticker}.json")):
        try:refs[name]=_ack_digest(p.read_bytes())
        except OSError:refs[name]=None
    manual_market._exclusive_json(_ack_path(ticker,"unknown"),
        {"status":"unknown","reason":reason,"owner_id":owner["id"],"account_key":owner["account_key"],
         "ticker":ticker,"attempt_id":attempt["attempt_id"],"approval_sha256":attempt["approval_sha256"],
         "observed_hashes":refs,"recorded_ms":time.time_ns()//1_000_000,
         "no_retry":True,"requires_manual_reconciliation":True},
        "ACK unknown already recorded; no retry")


def _merge_three_way(old, mine, latest, field="config"):
    if mine is not _UNSET and latest is not _UNSET and mine == latest:
        return copy.deepcopy(mine)
    if old is _UNSET and latest is _UNSET and field in ("paper_stop_blacklist","real_stop_blacklist"):
        return copy.deepcopy(mine)
    if mine is _UNSET:
        return _UNSET if latest == old else copy.deepcopy(latest)
    if latest is not _UNSET and old is not _UNSET and latest == old:
        return copy.deepcopy(mine)
    if mine == old:
        return copy.deepcopy(latest) if latest is not _UNSET else _UNSET
    if (isinstance(mine, dict) and isinstance(latest, dict)
            and (old is _UNSET or isinstance(old, dict))):
        old_dict = old if isinstance(old, dict) else {}
        result = {}
        for key in set(old_dict) | set(mine) | set(latest):
            value = _merge_three_way(old_dict.get(key, _UNSET), mine.get(key, _UNSET),
                                     latest.get(key, _UNSET), f"{field}.{key}")
            if value is not _UNSET:
                result[key] = value
        return result
    raise ValueError(f"Config write conflict for field: {field}")


def _merge_swarm_config(latest, initial_config, config):
    if not isinstance(latest, dict) or not latest:
        raise ValueError("Config missing or invalid during swarm config save")
    initial = initial_config if isinstance(initial_config, dict) else {}
    merged = copy.deepcopy(latest)
    for key, ours in config.items():
        if key == "live_swarm":
            continue
        value = _merge_three_way(initial.get(key, _UNSET), ours, latest.get(key, _UNSET), key)
        if value is _UNSET:
            merged.pop(key, None)
        else:
            merged[key] = value

    def _as_set(value):
        return set(value) if isinstance(value, (list, set, tuple)) else set()

    old_live = _as_set(initial.get("live_swarm"))
    new_live = _as_set(latest.get("live_swarm"))
    our_live = _as_set(config.get("live_swarm"))
    external_add = new_live - old_live
    external_remove = old_live - new_live
    our_add = our_live - old_live
    if external_add and our_add and external_add != our_add:
        raise ValueError("Config write conflict for field: live_swarm")
    if external_remove & our_add:
        raise ValueError("Config write conflict for field: live_swarm")
    merged_live = (our_live | external_add) - external_remove
    from core.real_allocation import active_owner
    owner = active_owner(BASE_PATH)
    if owner and owner.get("ticker"):
        ticker = owner.get("ticker")
        marker = read_real_stop_marker(CORE_PATH, ticker)
        if marker is None or marker.get("status") in ("pending", "unknown", "retired"):
            if ticker in (old_live | new_live | our_live):
                state_path = CORE_PATH / f"real_state_{ticker}.json"
                try:
                    state = json.loads(state_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    state = {}
                terminal = bool(state.get("trailing_stop_triggered")
                                and (state.get("live_close") or {}).get("status") == "complete")
                if not terminal:
                    merged_live.add(ticker)
    merged["live_swarm"] = sorted(merged_live)
    return merged


async def _save_swarm_config(config_path, initial_config, config):
    """Locked read-merge-write; independent concurrent edits survive, conflicts refuse."""
    def updater(latest):
        merged = _merge_swarm_config(latest, initial_config, config)
        latest.clear()
        latest.update(merged)
        return copy.deepcopy(merged)
    return await update_json(config_path, updater)

async def get_running_bots_info() -> Dict[str, dict]:
    bots = {}
    for app in await get_pm2_processes():
        name = app['name']
        if name.startswith(('paper-', 'real-')):
            args = app.get('pm2_env', {}).get('args', [])
            ticker = next((args[i+1] for i, a in enumerate(args) if a == '--ticker'), None)
            is_paper = name.startswith('paper-')
            if ticker:
                bots[f"{'p' if is_paper else 'r'}_{ticker}"] = {"name": name, "paper": is_paper}
    return bots


async def get_pm2_processes() -> List[Dict[str, Any]]:
    return await asyncio.to_thread(read_pm2_status)



def _manual_pilot_status():
    """Temporary comparison protection derived only from durable TRUST claim/owner."""
    from contextlib import closing
    import sqlite3
    from core import manual_market, real_allocation
    ticker=manual_market.MANUAL_TICKER
    try:
        ledger=CORE_PATH/"real_budget.sqlite"
        owners=[]
        if ledger.is_file():
            with closing(sqlite3.connect(ledger.resolve().as_uri()+"?mode=ro",uri=True)) as db:
                owners=db.execute("SELECT id,proof FROM allocations WHERE active=1").fetchall()
        claim=manual_market.approval_claim_path(BASE_PATH)
        attempt=manual_market.read_attempt(BASE_PATH,ticker)
        if len(owners)>1:
            return True,None,"multiple active REAL owners"
        if owners:
            ident,raw=owners[0];owner=json.loads(raw)
            if (not isinstance(owner,dict) or owner.get("ticker")!=ticker or owner.get("id")!=ident
                    or not isinstance(attempt,dict) or attempt.get("owner_id")!=ident
                    or attempt.get("ticker")!=ticker or not claim.is_file()):
                return True,None,"active REAL owner/attempt unresolved"
            manual_market._verify_claim(BASE_PATH,attempt.get("approval_sha256"))
            config=json.loads(Path(CONFIG_PATH).read_bytes())
            if config.get("live_swarm")!=[ticker]:
                return True,None,"active REAL registration unresolved"
            return True,owner,"manual owner active; discretionary rotation held"
        if not claim.exists() and attempt is None:
            return False,None,"no manual pilot"
        marker=read_real_stop_marker(CORE_PATH,ticker)
        if isinstance(attempt,dict) and isinstance(marker,dict) and marker.get("status")=="closed" and marker.get("owner_id")==attempt.get("owner_id"):
            from . import operator_real
            operator_real._closed_receipt_check(ticker,marker["owner_id"])
            config=json.loads(Path(CONFIG_PATH).read_bytes())
            if ticker not in (config.get("live_swarm") or []):
                return False,None,"verified retirement"
        return True,None,"consumed/unresolved manual approval or owner; no replay"
    except Exception as error:
        return True,None,"manual pilot evidence unknown: "+type(error).__name__


async def _pilot_paper_safety_accounting():
    """Keep actual terminal accounting independent of discretionary rotation."""
    from core.paper_budget import reconcile_terminal_allocations
    returned,blocked=reconcile_terminal_allocations(BASE_PATH)
    for ticker in returned:
        logger.info("PAPER terminal capital returned during manual pilot: %s",ticker)
    for ticker,reason in blocked.items():
        logger.error("PAPER terminal allocation retained: %s %s",ticker,reason)
    signals=BASE_PATH/"signals"
    # SAFE credit is idempotent and only from a proved terminal PAPER archive.
    # This legitimate config mutation can make existing REAL rebalance admission HOLD;
    # do not weaken that protection merely to continue the test.
    for flag in signals.glob("siphon_paper_*.flag"):
        ticker=flag.stem.removeprefix("siphon_paper_")
        if not re.fullmatch(r"[A-Z0-9]+USDT",ticker):continue
        try:
            sp=CORE_PATH/f"paper_state_{ticker}.json";wp=CORE_PATH/f"paper_shadow_{ticker}.json"
            sr,wr=sp.read_bytes(),wp.read_bytes();state,wallet=json.loads(sr),json.loads(wr)
            archive=BASE_PATH/"history"/f"paper_close_{ticker}_{state['started_at']}.json"
            a=json.loads(archive.read_bytes());event=a.get("close_event")
            suffix=f"{state['started_at']}:{state.get('rebalance_cycles',0)}"
            receipts=[(k,v) for k,v in wallet.get("share_fill_receipts",{}).items() if v.get("event_id")==event]
            if (state.get("base_ticker")!=ticker or wallet.get("base_ticker")!=ticker
                    or state.get("stop_reason")!="siphon" or not state.get("paper_close_complete")
                    or not state.get("trailing_stop_triggered")
                    or any(state.get(k) for k in ("rebalance_inflight","initial_build_pending","startup_blocked","cash_invariant_violation"))
                    or (state.get("funding_halt") or {}).get("active")
                    or a.get("state")!=state or a.get("paper_state")!=wallet
                    or event not in (f"stop:{suffix}",f"trailing:{suffix}")
                    or set(wallet.get("positions",{}))!={ticker+"_LONG",ticker+"_SHORT"}
                    or any(Decimal(str(q))!=0 for q in wallet["positions"].values())
                    or not receipts or any(v.get("type") not in ("LONG","SHORT")
                         or k!=f"paper-close:{event}:{v['type']}"
                         or v.get("symbol")!=ticker+"_"+v["type"]
                         or str(v.get("reduce_only")).lower()!="true" for k,v in receipts)):
                raise ValueError("PAPER terminal SAFE evidence incomplete")
            def credit(latest):
                if sp.read_bytes()!=sr or wp.read_bytes()!=wr:
                    raise ValueError("PAPER terminal SAFE evidence changed")
                return siphoning.credit_reserve(latest,"paper",ticker,state)
            if await update_json(CONFIG_PATH,credit):
                logger.warning("PAPER SAFE credit preserved during manual pilot; REAL config admission may HOLD: %s",ticker)
            reconcile_terminal_allocations(BASE_PATH)
            # Keep genuine terminal signal for ordinary post-pilot cooldown bookkeeping.
        except Exception as error:
            logger.warning("PAPER SAFE signal retained for reconciliation: %s %s",ticker,type(error).__name__)


async def _manual_pilot_cycle(owner,reason):
    """No discretionary PAPER process effect or automatic REAL during the bounded manual test."""
    logger.warning("MANUAL PILOT HOLD: %s; existing PAPER workers continue, no forced restart",reason)
    await _pilot_paper_safety_accounting()
    if owner is None:
        logger.warning("REAL owner unknown; no automatic recovery. Exact manual STOP remains separate.")
        return
    ticker=owner["ticker"]
    from . import operator_real
    try:
        binding=await operator_real.manual_paper_binding(ticker)
        envelope=json.loads((CORE_PATH/"manual_market_approval_TRUSTUSDT.json").read_bytes())
        log_label="same admitted PAPER identity" if envelope["document"]["paper_binding"]==binding else "identity changed: GAP/HOLD"
        logger.info("MANUAL comparison %s: %s",ticker,log_label)
    except Exception:
        logger.warning("MANUAL comparison %s: PAPER presence GAP/HOLD; no forced reopen",ticker)
    # Reality of a closed PAPER leg is not a prerequisite for protective REAL stop.
    flag=BASE_PATH/"signals"/f"stop_real_{ticker}.flag"
    state=await safe_load_json(str(CORE_PATH/f"real_state_{ticker}.json"),{})
    if flag.exists() or state.get("trailing_stop_triggered") is True:
        if await _attempt_existing_real_owner_stop(owner,"manual pilot protective STOP",{}):
            flag.unlink(missing_ok=True)


async def reconcile_swarm_state(target_tickers: List[str], mode: str) -> None:
    from filelock import FileLock, Timeout
    if mode != "paper":
        logger.warning("Automatic REAL reaper refused during manual-only candidate")
        return
    try:
        with FileLock(str(CORE_PATH/"manual_market_operator.lock"),timeout=0), FileLock(str(CORE_PATH/"manual_market_launch.lock"),timeout=0):
            if _manual_pilot_status()[0]:
                logger.warning("MANUAL PILOT HOLD: discretionary PAPER reaper refused")
                return
            await _reconcile_swarm_state_unlocked(target_tickers,mode)
    except Timeout:
        logger.warning("Manual operator busy; PAPER reaper deferred")


async def _reconcile_swarm_state_unlocked(target_tickers: List[str], mode: str) -> None:
    """
    Reaper Guard: Математическая сверка декларативного стейта (config)
    и фактического стейта (PM2) с изоляцией Paper/Real сред.
    Вычисляет orphaned-процессы за O(1) и ликвидирует их.
    """
    # Формируем целевое множество имен процессов (напр. 'paper-aliceusdt')
    target_set: Set[str] = {f"{mode}-{ticker.replace('USDT', '').lower()}" for ticker in target_tickers}

    pm2_procs = await get_pm2_processes()

    # Формируем фактическое множество процессов для заданного режима
    running_set: Set[str] = {
        proc["name"] for proc in pm2_procs
        if proc.get("name", "").startswith(f"{mode}-")
        and proc.get("pm2_env", {}).get("status") in ["online", "stopping", "stopped"]
    }

    # Вычисляем дельту (процессы в PM2, которых нет в конфиге)
    orphans_to_kill: Set[str] = running_set - target_set

    if orphans_to_kill:
        logger.warning(f"🚨 [REAPER GUARD] Обнаружен рассинхрон. Orphaned процессы в режиме {mode}: {orphans_to_kill}")

        async def kill_orphan(orphan_name: str) -> None:
            if mode == 'real':
                await stop_bot(orphan_name.removeprefix('real-').upper()+'USDT', is_paper=False)
                return
            if mode == "paper" and (CORE_PATH / "paper_budget.sqlite").exists():
                await stop_bot(orphan_name.removeprefix("paper-").upper() + "USDT", is_paper=True)
                return
            try:
                proc = await asyncio.create_subprocess_shell(
                    f"pm2 delete {orphan_name}",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL, env=paper_child_environment()
                )
                await proc.wait()
                logger.info(f"💀 [HEAL] Процесс {orphan_name} успешно уничтожен.")
            except Exception as e:
                logger.error(f"Ошибка ликвидации процесса {orphan_name}: {e}")

        await asyncio.gather(*(kill_orphan(orphan) for orphan in orphans_to_kill))

        # Обновляем дамп PM2 после зачистки, чтобы предотвратить воскрешение при ребуте
        try:
            proc = await asyncio.create_subprocess_shell(
                "pm2 save",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL, env=paper_child_environment()
            )
            await proc.wait()
        except Exception:
            pass
    else:
        logger.debug(f"✅ Swarm стейт ({mode}) синхронизирован. Орфанов нет.")

async def bind_real_stop_target(ticker, *, expected_owner_id=None, connector=None, config=None):
    """Prove the current REAL owner/account/process match before any stop/close effect."""
    from core.real_allocation import active_owner, account_key
    owner = active_owner(BASE_PATH)
    if not isinstance(owner, dict) or owner.get("ticker") != ticker or not owner.get("id"):
        raise ValueError(f"REAL stop binding refused: active owner missing or mismatched: {ticker}")
    if expected_owner_id is not None and owner.get("id") != expected_owner_id:
        raise ValueError("REAL stop binding refused: expected owner id changed")
    await confirm_real_owner(ticker, owner, config=config)
    if config is None:
        if not os.path.isfile(CONFIG_PATH):
            raise ValueError("REAL stop binding refused: config unavailable")
        config = safe_load_json_sync(CONFIG_PATH, {})
    if not isinstance(config, dict) or not config:
        raise ValueError("REAL stop binding refused: config invalid")
    try:
        config_sha256 = hashlib.sha256(Path(CONFIG_PATH).read_bytes()).hexdigest()
    except OSError as error:
        raise ValueError(f"REAL stop binding refused: config file unavailable: {error}") from error
    if connector is None:
        from core import manual_market
        connector = manual_market.dedicated_real_connector(config, "STOP", owner["account_key"])
    verify = getattr(connector, "verify_connection", None)
    if not callable(verify):
        raise ValueError("REAL stop binding refused: connector verification unavailable")
    try:
        await verify()
    except Exception as error:
        raise ValueError(f"REAL stop binding refused: connector verification failed: {error}") from error
    try:
        key = account_key(connector)
    except Exception as error:
        raise ValueError(f"REAL stop binding refused: account identity failed: {error}") from error
    if key != owner.get("account_key"):
        raise ValueError("REAL stop binding refused: connector account does not match owner")
    owner_after = active_owner(BASE_PATH)
    if owner_after != owner:
        raise ValueError("REAL stop binding refused: active owner changed during verification")
    return {"owner": owner, "connector": connector, "config": config,
            "config_sha256": config_sha256}


async def stop_bot(ticker: str, is_paper: bool = False, *,
                   expected_owner_id=None, connector=None, config=None):
    prefix = "paper" if is_paper else "real"
    proc_name = f"{prefix}-{ticker.replace('USDT', '').lower()}"
    if not is_paper:
        marker = read_real_stop_marker(CORE_PATH, ticker)
        if marker is not None:
            if (expected_owner_id is None or marker.get("owner_id") != expected_owner_id
                    or marker.get("status") not in ("pending", "retired")):
                raise ValueError("REAL stop binding refused: stop marker mismatch or repeat")
        binding = await bind_real_stop_target(
            ticker, expected_owner_id=expected_owner_id, connector=connector, config=config)
        expected_owner_id = binding["owner"]["id"]
    try:
        code = await (await asyncio.create_subprocess_shell(
            f"pm2 delete {proc_name}",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, env=paper_child_environment()
        )).wait()
        if not is_paper:
            if code != 0:
                raise RuntimeError(f'REAL process stop failed; close not started: {ticker}')
            try:
                remaining = await get_pm2_processes()
            except Exception as error:
                raise RuntimeError(
                    f'REAL process stop unconfirmed; close not started: {ticker}: {error}') from error
            if (not isinstance(remaining, list) or any(
                    isinstance(process, dict) and process.get("name") == proc_name
                    for process in remaining)):
                raise RuntimeError(f'REAL process stop unconfirmed; close not started: {ticker}')
            from core.real_allocation import active_owner
            if active_owner(BASE_PATH) is None or active_owner(BASE_PATH).get("id") != expected_owner_id:
                raise RuntimeError(f'REAL process stop owner changed; close not started: {ticker}')
            env = paper_child_environment()
            env['PYTHONPATH'] = str(BASE_PATH)
            digest = binding.get("config_sha256") if isinstance(binding, dict) else None
            if not digest:
                raise RuntimeError(f'REAL close binding missing config digest; close not started: {ticker}')
            try:
                current_digest = hashlib.sha256(Path(CONFIG_PATH).read_bytes()).hexdigest()
            except OSError as error:
                raise RuntimeError(
                    f'REAL close config unavailable; close not started: {ticker}: {error}') from error
            if current_digest != digest:
                raise RuntimeError(f'REAL close config changed after preflight; close not started: {ticker}')
            close = await asyncio.create_subprocess_exec(
                sys.executable, str(CORE_PATH/'main.py'), '--config', str(CONFIG_PATH),
                '--ticker', ticker, '--stop', '--real',
                '--expected-owner-id', str(expected_owner_id),
                '--expected-account-key', str(binding["owner"].get("account_key")),
                '--expected-config-sha256', digest,
                cwd=str(BASE_PATH), env=env)
            if await close.wait() != 0:
                raise RuntimeError(f'REAL close failed; allocation retained: {ticker}')
        if is_paper and (CORE_PATH / "paper_budget.sqlite").exists():
            if code != 0:
                raise RuntimeError(f"PAPER process stop failed: {ticker}")
            env = paper_child_environment()
            env["PYTHONPATH"] = str(BASE_PATH)
            close = await asyncio.create_subprocess_exec(
                sys.executable, str(CORE_PATH / "main.py"), "--config", str(CONFIG_PATH),
                "--ticker", ticker, "--stop", "--paper", cwd=str(BASE_PATH), env=env)
            if await close.wait() != 0:
                raise RuntimeError(f"PAPER close failed; capital remains reserved: {ticker}")
            from core.paper_budget import release
            release(BASE_PATH, ticker,
                    await safe_load_json(str(CORE_PATH / f"paper_state_{ticker}.json"), {}),
                    await safe_load_json(str(CORE_PATH / f"paper_shadow_{ticker}.json"), {}), rotation=True)
    except FileNotFoundError:
        logger.error(f"PM2 binary not found — cannot delete {proc_name}")
        if not is_paper or (CORE_PATH/'paper_budget.sqlite').exists():
            raise
    except OSError as e:
        logger.error(f"OS error deleting {proc_name}: {e}")
        if not is_paper or (CORE_PATH/'paper_budget.sqlite').exists():
            raise
    except Exception as e:
        logger.error(f"Failed to delete {proc_name}: {e}")
        if not is_paper or (CORE_PATH / "paper_budget.sqlite").exists():
            raise

async def enforce_swarm_consistency(connector: BinanceConnector, config: dict) -> Set[str]:
    """
    Checks for unauthorized positions on the exchange.
    If a position exists but the PM2 process is missing, attempts to HEAL (relaunch)
    the bot instead of closing its positions, provided a valid state file exists.
    """
    logger.info("🛡️ Enforcing Swarm Consistency: Checking for unauthorized positions.")
    
    live_swarm_tickers = set(config.get("live_swarm", []))
    real_whitelist = set(config.get("real_whitelist", []))
    allowed_tickers = live_swarm_tickers.union(real_whitelist)

    active_positions = await connector.get_positions() # Get all open positions from exchange
    if not active_positions:
        return set()

    # Федчим состояние процессов прямо сейчас для выявления упавших юнитов
    running_bots = await get_running_bots_info()
    running_real = {k.replace("r_", "") for k in running_bots.keys() if k.startswith("r_")}

    to_close_tickers = set()
    to_heal_tickers = set()

    for pos_key in active_positions.keys():
        ticker = pos_key.split('_')[0]

        # Ситуация нормальная: позиция разрешена и процесс работает
        if ticker in allowed_tickers and ticker in running_real:
            continue

        # Аномалия: Позиция активна, но процесс в PM2 отсутствует
        state_path = CORE_PATH / f"real_state_{ticker}.json"
        if state_path.exists():
            try:
                with open(state_path, "r", encoding="utf-8") as f:
                    state_data = json.load(f)

                if state_data.get("startup_blocked") or state_data.get("status") in ("portfolio_default", "modeled_liquidation", "reconciliation_required"):
                    logger.warning(f"HEAL REJECTED: {ticker} requires manual reconciliation; state and positions retained")
                    continue

                # Инвариант легитимности: у бота есть история или открытый виртуальный объем
                if state_data.get("rebalance_cycles", 0) > 0 or abs(state_data.get("virt_qty", 0.0)) > 0:
                    # Защита от воскрешения ботов, остановленных по Trailing Stop
                    if state_data.get("trailing_stop_triggered", False):
                        logger.warning(f"⚠️ HEAL REJECTED: {ticker} was stopped by Trailing Stop. Scheduling position liquidation.")
                        to_close_tickers.add(ticker)

                        continue

                    logger.warning(f"🚨 HEAL TRIGGERED: Active position for {ticker} detected on exchange, but PM2 process is dead. Real state file is valid. Initiating recovery...")
                    to_heal_tickers.add(ticker)
                    continue
            except Exception as e:
                logger.error(f"Failed to verify state data integrity for {ticker}: {e}")

        # Если вайтлисты пусты или это действительно чужая позиция (нет стейт файла)
        if not allowed_tickers:
            logger.warning(f"⚠️ Unauthorized stray position for {ticker} (allowed pools are empty). Scheduled for liquidation.")
            to_close_tickers.add(ticker)
        elif ticker not in allowed_tickers:
            logger.warning(f"⚠️ Unauthorized position found for {ticker} (not in live_swarm or real_whitelist). Scheduled for liquidation.")
            to_close_tickers.add(ticker)

    # Выполняем регенерацию процессов
    for ticker in to_heal_tickers:
        logger.info(f"⚡ Relaunching crashed REAL process for {ticker} from saved state.")
        if "live_swarm" not in config:
            config["live_swarm"] = set()
        config["live_swarm"].add(ticker)

        # Перезапускаем. Так как real_state_{ticker}.json существует, start_bot НЕ сотрет его данные
        await start_bot(ticker, is_paper=False, config=config)
        logger.info(f"✅ Relaunch command sent for {ticker}.")

    for ticker in sorted(to_close_tickers):
        logger.info(f"Closing all positions for unauthorized ticker: {ticker}")
        await stop_bot(ticker, is_paper=False)
        logger.info(f"Positions for {ticker} closed successfully.")

    return to_heal_tickers

async def enforce_invariant_gate(connector: BinanceConnector, config: dict):
    """
    Гарантия непрерывности данных: никогда не удаляем тикер из live_swarm, если по нему открыта позиция на бирже.
    Использует Decimal для строгих финансовых расчетов и Dust Guard фильтрацию.
    """
    try:
        raw_positions = await connector.get_positions()
        if not raw_positions:
            return

        dust_threshold_usdt = config.get("min_notional_usdt", 5.5)
        live_swarm = set(config.get("live_swarm", []))

        # Структурируем позиции (учитывая Hedge Mode: LONG и SHORT)
        for pos_key, pos_data in raw_positions.items():
            qty = Decimal(str(pos_data.get("qty", "0.0"))).copy_abs()
            if qty == Decimal("0"):
                continue

            price = Decimal(str(pos_data.get("mark_price", pos_data.get("entry_price", "0.0"))))
            notional_value = qty * price

            # Фильтр Dust Guard по USDT номиналу
            if notional_value >= Decimal(str(dust_threshold_usdt)):
                ticker = pos_key.split("_")[0]
                if ticker not in live_swarm:
                    live_swarm.add(ticker)
                    logger.warning(f"🛡️ Invariant Protection Gate: Forced retention of {ticker} in live_swarm due to active exposure (${notional_value:.2f} USDT).")

        config["live_swarm"] = sorted(list(live_swarm))
    except Exception as e:
        logger.error(f"Failed to verify exchange exposure tracking in Invariant Gate: {e}")

async def reset_bot_state_files(ticker: str, is_paper: bool, config: dict, capital_override=None) -> None:
    """
    Сбрасывает файлы состояния к чистым начальным значениям, используя
    динамическое ребазирование капитала для предотвращения инфляции баланса.
    """
    portfolio_cfg = config.get("portfolios", [{}])[0]

    if is_paper:
        config_capital = portfolio_cfg.get("paper_initial_capital", portfolio_cfg.get("initial_capital", 115.0))
        base_state_file = f"paper_state_{ticker}.json"
        shadow_state_file = f"paper_shadow_{ticker}.json"
    else:
        config_capital = portfolio_cfg.get("initial_capital", 80.0)
        base_state_file = f"real_state_{ticker}.json"
        shadow_state_file = f"shadow_state_{ticker}.json"
    if portfolio_cfg.get("cash_reserve_usdt", 0):
        from core.capital import capital_with_reserve
        config_capital, _ = capital_with_reserve(portfolio_cfg, config_capital)

    base_state_path = CORE_PATH / base_state_file
    shadow_state_path = CORE_PATH / shadow_state_file
    history_dir = BASE_PATH / "history"
    history_dir.mkdir(exist_ok=True)

    old_state = await safe_load_json(str(base_state_path), {})
    if time.time() < float(old_state.get("restart_not_before", 0)):
        raise ValueError(f"State reset blocked by cooldown: {ticker}")
    if old_state.get("startup_blocked") or old_state.get("status") in ("portfolio_default", "modeled_liquidation", "reconciliation_required"):
        raise ValueError(f"State reset requires manual reconciliation: {ticker}")

    old_wallet = await safe_load_json(str(shadow_state_path), {})
    if old_state and (not isinstance(old_wallet, dict) or not {'balance', 'positions'}.issubset(old_wallet)):
        raise ValueError(f"State reset requires a confirmed wallet: {ticker}")
    if old_state and any(float(q) != 0 for q in old_wallet.get("positions", {}).values()):
        raise ValueError(f"State reset requires a confirmed flat wallet: {ticker}")

    # Динамическое ребазирование: сохраняем накопленный или урезанный стопом капитал
    final_capital = float(old_wallet.get("balance", config_capital)) if old_state else config_capital
    if capital_override is not None:
        final_capital = capital_override
    final_capital, config_capital = float(final_capital), float(config_capital)
    if not all(math.isfinite(value) and value > 0 for value in (final_capital, config_capital)):
        raise ValueError(f"Invalid starting capital: {ticker}")
    if final_capital < 5:
        raise ValueError(f"Starting capital below BACKTEST restart minimum: {ticker}")
    if capital_override is not None and old_wallet and final_capital > float(old_wallet["balance"]) + 1e-8:
        from core.paper_budget import pending_restart_capital
        if not (is_paper and old_state.get("paper_close_complete") and (CORE_PATH / "paper_budget.sqlite").is_file()
                and pending_restart_capital(BASE_PATH, ticker, old_state, old_wallet)
                == Decimal(str(final_capital)).quantize(Decimal("0.00000001"))):
            raise ValueError(f"Starting capital exceeds confirmed wallet: {ticker}")

    if old_state and (old_state.get("trailing_stop_triggered") or old_state.get("trailing_stop_violation_start", 0.0) > 0.0):
        logger.warning(f"📉 Обнаружен Trailing Stop для {ticker}. Капитал ребазирован: {config_capital} -> {final_capital}")

    # Архивируем старые файлы: одно поколение на пару, атомарный claim поколения,
    # staging per writer, публикация без перезаписи (link); stamp общий, чтобы
    # пара не разошлась на границе секунды и не смешала сессии разных писателей
    pair = [path for path in (base_state_path, shadow_state_path) if path.exists()]
    if pair:
        stamp, generation, attempts = int(time.time()), 1, 0
        while True:
            if generation > 128:
                raise IOError(f"archive generation space exhausted: {ticker} {stamp}")
            token, targets, linked = os.urandom(6).hex(), [], []
            claim = history_dir / f".claim_{ticker}_{stamp}_{generation}.claim"
            owned = False  # свой claim снимаем в finally; чужой не трогаем
            try:
                for path in pair:
                    final = history_dir / (
                        f"archive_{ticker}_{stamp}_{path.name}" if generation == 1 else
                        f"archive_{ticker}_{stamp}_{path.stem}_{generation}{path.suffix}")
                    tmp_path = history_dir / f".tmp_{os.getpid()}_{token}_{final.name}.partial"
                    targets.append((path, final, tmp_path))  # уборка staging на любой путь
                    shutil.copy(path, tmp_path)
                    if tmp_path.stat().st_size != path.stat().st_size:
                        raise IOError(f"incomplete archive copy: {path.name}")
                # Атомарный claim поколения до любого link: имя поколения выбирается
                # без гонки, и краш с claim'ом не даст дописать чужую половину пары.
                try:
                    fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    generation += 1  # поколение занято живым писателем или его крашем
                    continue
                except OSError as exc:
                    raise OSError(
                        f"archive generation claim unsupported on {history_dir}: {exc}"
                    ) from exc
                with os.fdopen(fd, "wb") as handle:
                    handle.write(f"{os.getpid()} {token}".encode())
                owned = True
                if len(pair) == 1:
                    # Легаси-orphan без claim'а (или артефакт откатa): не достраиваем
                    # чужое поколение - комплементарное имя уже могло появиться.
                    sibling = shadow_state_path if path is base_state_path \
                        else base_state_path
                    sibling_final = history_dir / (
                        f"archive_{ticker}_{stamp}_{sibling.name}" if generation == 1 else
                        f"archive_{ticker}_{stamp}_{sibling.stem}_{generation}{sibling.suffix}")
                    if sibling_final.exists():
                        generation += 1
                        continue
                # Пара проверяется целиком против живых файлов: если другой писатель
                # перезаписал состояние между копиями, поколение не публикуем.
                if any(tmp_path.read_bytes() != path.read_bytes()
                       for path, _, tmp_path in targets):
                    attempts += 1
                    if attempts > 3:
                        raise IOError(f"live pair kept changing during archive: {ticker}")
                    continue
                for path, final, tmp_path in targets:
                    try:
                        # link публикует только целый файл и не перезаписывает имя
                        os.link(tmp_path, final)
                    except FileExistsError:
                        raise  # поколение занято архивом писателя без claim'а
                    except (OSError, NotImplementedError) as exc:
                        raise OSError(
                            f"no-clobber archive publication unsupported on {history_dir}: {exc}"
                        ) from exc
                    linked.append((path, final))
                for path, final in linked:
                    logger.info(f"💾 Archived {'paper ' if is_paper else ''}state for {ticker}: {path.name} -> {final.name}")
                break
            except FileExistsError:
                # Откат своей половины пары: поколение публикуется одним набором link
                for _, final in linked:
                    try:
                        os.remove(final)
                    except OSError:
                        pass
                generation += 1
            except Exception as e:
                for _, final in linked:
                    try:
                        os.remove(final)
                    except OSError:
                        pass
                logger.error(f"Failed to archive {path}: {e}")
                raise
            finally:
                if owned:
                    try:
                        os.remove(claim)  # свой claim снимаем; чужой остаётся
                    except Exception:
                        pass  # уборка claim'а не должна маскировать ошибку архива
                for _, _, tmp_path in targets:
                    try:
                        if tmp_path.exists():
                            os.remove(tmp_path)
                    except Exception:
                        pass

    new_state = {
        "virt_qty": 0.0,
        "base_ticker": ticker,
        "siphoning_reserve": 0.0,
        "balance": final_capital,
        "initial_tpv": final_capital,
        "reference_tpv": final_capital,
        "tpv_ath": final_capital,
        "trailing_stop_violation_start": 0.0,
        "trailing_stop_paper_timeout_end": 0.0,
        "trailing_stop_triggered": False,
        "rebalance_cycles": 0,
        "last_rebalance_price": 0.0,
        "started_at": time.time(),
        "virt_debt": 0.0,
        "last_tpv": final_capital,
        "last_profit": 0.0,
        "total_pnl_pct": 0.0,
        "last_update": time.time()
    }
    
    new_shadow_state = {
        "balance": final_capital,
        "positions": {f"{ticker}_LONG": 0.0, f"{ticker}_SHORT": 0.0},
        "last_price": 0.0,
        "base_ticker": ticker,
        "long_entry_price": 0.0,
        "short_entry_price": 0.0,
        "long_liquidation_price": 0.0,
        "short_liquidation_price": 0.0
    }

    for key in ("strategy_origin_ms", "strategy_bar_ms", "velocity_cooldown_bars"):
        if key in old_state:
            new_state[key] = old_state[key]
    if not is_paper and old_state.get("live_funding") is not None:
        for key in ("live_funding", "funding_model", "funding_journal", "funding_halt", "funding_paid", "funding_strategy_accounting", "funding_journal_archived", "funding_archive_sequence"):
            if key in old_state:
                new_state[key] = old_state[key]
        if "live_funding_snapshot" in old_wallet:
            new_shadow_state["live_funding_snapshot"] = old_wallet["live_funding_snapshot"]
        if new_state.get('live_funding', {}).get('allocation'):
            from copy import deepcopy
            new_state['live_funding'] = deepcopy(new_state['live_funding'])
            new_state['live_funding']['reserve_offset'] = str(
                Decimal(str(new_state['live_funding'].get('reserve_offset', 0)))
                + Decimal(str(old_state.get('siphoning_reserve', 0))))

    from core.funding import load_funding_state, save_funding_boundary
    journal, halt = load_funding_state(new_state, config_path=str(BASE_PATH/'config.json'))
    save_funding_boundary(str(base_state_path), str(shadow_state_path), new_state, new_shadow_state, journal, halt)
    logger.info(f"✨ Reset {'paper' if is_paper else 'real'} state files for {ticker} to clean initial values (capital: {final_capital}).")

def worker_source_args(is_paper, config, runtime_root, ticker):
    source = ((config or {}).get("paper_worker_source_roots") or {}).get(ticker) if is_paper else None
    if source is None:
        return "core/main.py", ""
    import re
    path = Path(source)
    entry = path.resolve(strict=True) / "core" / "main.py"
    if (not path.is_absolute() or not entry.is_file()
            or any(not re.fullmatch(r"[A-Za-z0-9_./: -]+", p.as_posix()) for p in (entry, runtime_root))):
        raise ValueError("Invalid isolated PAPER worker source or runtime path")
    return f'"{entry.as_posix()}"', f' --paper-runtime-root "{runtime_root.as_posix()}"'


async def start_bot(ticker: str, is_paper: bool = True, config: dict = None,
                    manual_admission: dict = None):
    if not is_paper:
        from core import manual_market
        from . import operator_real
        guard_config=config or {}
        if ticker!=manual_market.MANUAL_TICKER or manual_admission is None or ticker in guard_config.get("real_stop_blacklist",[]):
            raise ValueError("Automatic/foreign REAL or mode-specific STOP launch refused")
        from core.real_allocation import active_owner
        active = active_owner(BASE_PATH)
        if not active or not active.get("account_key"):
            raise ValueError("Manual worker requires active owner/account")
        guard_connector=manual_market.dedicated_real_connector(guard_config, "MANAGER", active["account_key"])
        manual_market.verify_worker_admission(BASE_PATH,CONFIG_PATH,ticker,guard_connector,manual_admission)
    entrypoint, runtime_arg = worker_source_args(is_paper, config, BASE_PATH, ticker)
    if runtime_arg and f"p_{ticker}" in await get_running_bots_info():
        return
    if not is_paper:
        marker = read_real_stop_marker(CORE_PATH, ticker)
        if marker is not None:
            raise ValueError(
                f"REAL launch refused: stop registration blocks restart: {ticker} "
                f"({marker.get('status', 'unknown')})")
        from core.real_allocation import active_owner
        owner = active_owner(BASE_PATH)
        proc_name = f"real-{ticker.replace('USDT', '').lower()}"
        try:
            raw_processes = await get_pm2_processes()
        except Exception as error:
            raise ValueError(f"REAL launch refused: process status unknown: {error}")
        if not isinstance(raw_processes, list):
            raise ValueError("REAL launch refused: process status unknown")
        matching = [p for p in raw_processes
                    if isinstance(p, dict) and p.get("name") == proc_name]
        if owner is not None:
            if owner.get("ticker") != ticker:
                raise ValueError(f"REAL launch refused: active owner already exists: {owner.get('ticker')}")
            if matching:
                await confirm_real_owner(ticker, owner, config)
                logger.info("REAL owner already confirmed; duplicate launch skipped: %s", ticker)
                return
            registered = (config or {}).get("live_swarm") or []
            if ticker not in registered:
                raise ValueError(f"REAL launch refused: active owner already exists: {ticker}")
        elif matching:
            raise ValueError(
                f"REAL launch refused: existing {proc_name} process has no confirmed owner; "
                "reconciliation required")
    if not is_paper:
        from core.funding import recover_funding_boundary, RECOVERY_FAILED
        recovered, _, _ = recover_funding_boundary(str(CORE_PATH/f'real_state_{ticker}.json'),
                                                   str(CORE_PATH/f'shadow_state_{ticker}.json'))
        if recovered == RECOVERY_FAILED:
            raise ValueError('REAL launch requires funding WAL reconciliation')
    if is_paper and config and (CORE_PATH / 'paper_budget.sqlite').exists():
        from core.paper_budget import ticker_history
        paper_history = ticker_history(BASE_PATH, ticker)
        loss_at = paper_history['loss_at']
        if loss_at and loss_at + config.get('toxic_cooldown_days', 0.1) * 86400 > time.time():
            logger.warning(f"PAPER loss cooldown blocks launch: {ticker}")
            return
    prefix = "paper" if is_paper else "real"
    existing = await safe_load_json(str(CORE_PATH / f"{prefix}_state_{ticker}.json"), {})
    if runtime_arg:
        wallet = await safe_load_json(str(CORE_PATH / f"paper_shadow_{ticker}.json"), {})
        if (not existing.get("started_at") or not (CORE_PATH / "paper_budget.sqlite").is_file()
                or paper_history["active_session"] != str(existing["started_at"])
                or existing.get("base_ticker") != ticker or wallet.get("base_ticker") != ticker
                or not isinstance(wallet.get("positions"), dict) or existing.get("startup_blocked")
                or existing.get("rebalance_inflight") or (existing.get("funding_halt") or {}).get("active")
                or existing.get("trailing_stop_triggered") or existing.get("paper_close_complete")):
            raise ValueError(f"Isolated PAPER resume requires an active reconciled session: {ticker}")
    if not is_paper:
        from core.funding import live_snapshot_pair_error
        error = live_snapshot_pair_error(str(CORE_PATH / f'real_state_{ticker}.json'),
                                         str(CORE_PATH / f'shadow_state_{ticker}.json'), ticker)
        if error:
            raise ValueError(f'REAL launch requires a reconciled snapshot: {error}')
    if existing.get("startup_blocked") or existing.get("status") in ("portfolio_default", "modeled_liquidation", "reconciliation_required"):
        raise ValueError(f"Bot launch requires manual reconciliation: {ticker}")
    if config and existing.get("stop_reason") == "siphon":
        credit_id = f"{prefix}:{ticker}:{existing.get('started_at')}:{existing.get('rebalance_cycles')}"
        if (credit_id not in config.get("siphoning_credits", {})
                and not (is_paper and credit_id in config.get("paper_safe_credits", {}))):
            signals_dir = BASE_PATH / "signals"
            signals_dir.mkdir(exist_ok=True)
            (signals_dir / f"siphon_{prefix}_{ticker}.flag").touch()
            logger.info(f"SAFE credit pending; preserving closed session before clean restart: {ticker}")
            return
    if time.time() < float(existing.get("restart_not_before", 0)):
        logger.info(f"SAFE cooldown active; clean restart deferred: {ticker}")
        return

    restart_capital = None
    proc_name = f"{prefix}-{ticker.replace('USDT', '').lower()}"
    mode_flag = "--paper" if is_paper else "--real"
    if config and (existing.get("trailing_stop_triggered") or existing.get("paper_close_complete")):
        shadow = "paper_shadow" if is_paper else "shadow_state"
        wallet = await safe_load_json(str(CORE_PATH / f"{shadow}_{ticker}.json"), {})
        if (not wallet or "positions" not in wallet
                or (is_paper and any(float(qty) != 0 for qty in wallet["positions"].values()))
                or existing.get("rebalance_inflight") or existing.get("live_close", {}).get("status") == "pending"
                or (existing.get("funding_halt") or {}).get("active")):
            raise ValueError(f"{'PAPER' if is_paper else 'REAL'} terminal close is unverified: {ticker}")
        if is_paper:
            if not existing.get("paper_close_complete"):
                raise ValueError(f"PAPER terminal close is unverified: {ticker}")
            if not (CORE_PATH / "paper_budget.sqlite").exists():
                raise ValueError(f"PAPER restart requires capital pool reconciliation: {ticker}")
            if f"p_{ticker}" in await get_running_bots_info():
                return
            from core.paper_budget import pending_restart_capital, release
            if pending_restart_capital(BASE_PATH, ticker, existing, wallet) is None:
                release(BASE_PATH, ticker, existing, wallet)
            restart_capital = float(wallet["balance"])
        else:
            raise ValueError("Manual-only REAL terminal restart refused; reconcile separately")
    if not runtime_arg and is_paper and config and (CORE_PATH / "paper_budget.sqlite").exists():
        from core.paper_budget import reserve, bind
        portfolio = config.get("portfolios", [{}])[0]
        required_capital = portfolio.get("paper_initial_capital", 1000)
        if portfolio.get("cash_reserve_usdt", 0):
            from core.capital import capital_with_reserve
            required_capital, _ = capital_with_reserve(portfolio, required_capital)
        if restart_capital is not None:
            required_capital = max(float(required_capital), restart_capital)
        if float(required_capital) < 5:
            logger.warning(f"BACKTEST restart minimum not met; launch deferred: {ticker}")
            return
        capital, fresh, identity = reserve(BASE_PATH, ticker, required_capital, fund_from_safe=True)
        if capital <= 0:
            logger.warning(f"PAPER CASH and confirmed SAFE below required capital {required_capital}; launch deferred: {ticker}")
            return
        if fresh or identity is None:
            await reset_bot_state_files(ticker, True, config, capital_override=capital)
        bind(BASE_PATH, ticker, await safe_load_json(str(CORE_PATH / f"paper_state_{ticker}.json"), {}))
    
    # Перед запуском: сбрасываем state для paper (чистый старт), для real — только если файлов нет
    if config and not runtime_arg:
        if is_paper:
            state_path = CORE_PATH / f"paper_state_{ticker}.json"
            if state_path.exists():
                state = await safe_load_json(str(state_path), {})
                wallet_path = CORE_PATH / f"paper_shadow_{ticker}.json"
                wallet = await safe_load_json(str(wallet_path), {})
                if (not state.get("started_at") or not wallet or state.get("startup_blocked")
                        or state.get("cash_invariant_violation") or state.get("rebalance_inflight")
                        or (state.get("funding_halt") or {}).get("active")):
                    raise ValueError(f"PAPER resume requires reconciliation: {ticker}")
                if state.get("trailing_stop_triggered"):
                    if (not state.get("paper_close_complete")
                            or any(float(qty) != 0 for qty in wallet.get("positions", {}).values())):
                        raise ValueError(f"PAPER terminal close is unverified: {ticker}")
                    raise ValueError(f"PAPER terminal session was not reallocated: {ticker}")
                logger.info(f"PAPER RESUME: {ticker}; wallet/session/opening/ATH retained")
            else:
                if (CORE_PATH / f"paper_shadow_{ticker}.json").exists():
                    raise ValueError(f"PAPER wallet exists without strategy identity: {ticker}")
                await reset_bot_state_files(ticker, is_paper=True, config=config)
        else:
            state_path = CORE_PATH / f"real_state_{ticker}.json"
            if not state_path.exists():
                await reset_bot_state_files(ticker, is_paper=False, config=config)

    # Restart guard: prevent rapid restarts for same ticker
    now = time.time()
    key = f"{'p' if is_paper else 'r'}_{ticker}"
    last = _last_start_time.get(key, 0)
    if now - last < _RESTART_COOLDOWN_SEC:
        logger.warning(f"⏭️ Start guard: skipping {proc_name}, last start {now - last:.1f}s ago")
        return
    _last_start_time[key] = now

    # Check if process already exists in PM2 (avoid duplicate starts)
    running = await get_running_bots_info()
    if key in running:
        logger.warning(f"⏭️ Process {proc_name} already running in PM2, skipping start")
        return
    if not is_paper and sum(name.startswith('r_') for name in running) >= 1:
        raise ValueError('Only one REAL worker is authorized for the initial launch')

    # Add PM2 restart limits to prevent infinite restart loops
    # max_restarts=10, min_uptime=60s (60000ms)
    restart_policy="--max-restarts 10 --restart-delay 5000" if is_paper else "--no-autorestart"
    if not is_paper:
        token = manual_market.claim_manual_worker_start(BASE_PATH,CONFIG_PATH,ticker,guard_connector,manual_admission,
                                                await operator_real.manual_paper_binding(ticker))
        runtime_arg += f" --manual-worker-token {token}"
    cmd = f'pm2 start {entrypoint} --name "{proc_name}" --cwd "{BASE_PATH}" --update-env --interpreter "{sys.executable}" --instances 1 {restart_policy} -- --config config.json --ticker {ticker} {mode_flag}{runtime_arg}' 
    process = await asyncio.create_subprocess_shell(
        cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, env={**paper_child_environment(), "PYTHONPATH": str(BASE_PATH)}
    )
    _, error = await process.communicate()
    if process.returncode:
        detail = error.decode(errors="replace")[-2000:] if is_paper else "manual worker effect unknown; no retry"
        raise RuntimeError(f"PM2 start failed for {proc_name} (exit {process.returncode}): {detail}")

def calculate_bot_score(ticker: str, p: dict, is_running_real: bool, is_in_drawdown: bool, min_cycles_required: int) -> float:
    """
    Рассчитывает скоринг для бота с учетом минимальных циклов и защиты от просадки.
    """
    if is_in_drawdown:
        logger.info(f"🛡️ Scored {ticker}: REAL bot in drawdown. LOCKED IN COMBAT (Score: INF).")
        return float('inf')

    cycles = p.get('cycles', 0)
    net_pnl = p.get('profit', 0.0)

    # Фильтр по минимальным циклам для бумажных кандидатов
    if not is_running_real and cycles < min_cycles_required:
        logger.info(f"❌ Scored {ticker}: Rejected (Cycles {cycles} < {min_cycles_required}). (Score: -INF)")
        return -float('inf')

    if net_pnl > 0:
        eff_cycles = max(cycles, min_cycles_required)
        base_score = (float(net_pnl) / eff_cycles) * math.log1p(cycles)
        # Hysteresis: +20% bonus for existing profitable real bots
        sort_eff = base_score * 1.2 if is_running_real else base_score
        logger.info(f"⚖️ Scored {ticker}: Net:{net_pnl:.2f}, Cyc:{cycles}, Score:{sort_eff:.4f}")
        return sort_eff
    else:
        logger.info(f"❌ Scored {ticker}: Unprofitable. (Score: -INF)")
        return -float('inf')


async def selective_merge_incubator(
    old_incubator: list,
    scanner_results: list,
    config: dict,
    perf_map: dict,
) -> list:
    """
    Ротация инкубатора (paper):
    1. Из текущих 20 ботов Супервайзер ранжирует по calculate_bot_score
       (перспективность для реальной торговли: profit/cycles * log(cycles))
    2. Лучшие 10 остаются ВСЕГДА
    3. Худшие 10 могут быть заменены новыми из сканера,
       но не более max_replace_per_cycle (10) за цикл
    4. Сканер уже ранжирован по волатильности — берём первых из топа
    5. При первом старте (old=[]) — запускаем всех max_bots из сканера
    """
    max_bots = config.get('paper_mode_bots', config.get('max_bots', 20))
    max_replace = config.get("max_replace_per_cycle", max_bots // 2)
    min_cycles = config.get("min_cycles_for_rank", 10)
    min_cycles_rotation = config.get("min_cycles_for_rotation", 6)

    # Топ-max_bots из сканера (ранжированы по волатильности)
    scanner_top = [r['symbol'] for r in scanner_results[:max_bots]]
    scanner_set = set(scanner_top)

    # Первый старт: берём max_bots из сканера
    if not old_incubator:
        final = scanner_top[:max_bots]
        logger.info(f"🚀 First-start: launching {len(final)} bots from scanner: {final}")
        return final

    # 1. Ранжируем ТЕКУЩИХ ботов по calculate_bot_score (перспективность для REAL)
    scored_old = {}
    for t in old_incubator:
        p = perf_map.get(t, {"profit": 0.0, "cycles": 0})
        score = _calc_rotation_score(t, p, min_cycles)
        scored_old[t] = score

    # Вычищаем карантинных юнитов из старого пула (строгая изоляция)
    toxic_blacklist = config.get("toxic_blacklist_paper", {})
    healthy_old_incubator = [t for t in old_incubator if t not in toxic_blacklist]

    # 2. Классификация текущих ботов по трем группам:
    old_set = set(healthy_old_incubator)
    # Группа A: Прибыльные — ВСЕГДА остаются (не подлежат замене)
    profitable = {t for t in healthy_old_incubator if perf_map.get(t, {}).get("profit", 0) > 0}
    # Группа B: Незрелые (cycles < min_cycles_for_rotation) — ЗАЩИЩЕНЫ от замены,
    # даже если убыточные. Нужно наработать статистику.
    immature = {
        t for t in healthy_old_incubator
        if t not in profitable
        and perf_map.get(t, {}).get("cycles", 0) < min_cycles_rotation
    }
    # Группа C: Зрелые убыточные — кандидаты на замену (конкурируют с новыми)
    protected = {t for t in healthy_old_incubator if perf_map.get(t, {}).get('rotation_protected')}
    if protected:
        logger.info("Rotation Guard: retaining losing open PAPER sessions: %s", sorted(protected))
    unprofitable_mature = old_set - profitable - immature - protected

    if immature:
        logger.info(f"🛡️ Rotation Guard: Protecting immature bots (cycles < {min_cycles_rotation}): {sorted(immature)}")

    # 3. Новые тикеры из сканера получают score 0 (нейтральный)
    scanner_new = [t for t in scanner_top if t not in old_set]

    # 4. Формируем финал: прибыльные + незримые (оба защищены), потом конкуренция
    idle = {t for t in old_set if perf_map.get(t, {}).get('idle')}
    unprofitable_mature -= idle
    final = list(profitable | immature | idle | protected)
    if len(final) > max_bots:
        raise ValueError(f"Protected PAPER sessions exceed capacity: {len(final)} > {max_bots}; reconcile before rotation")

    # 5. Слоты для остальных: конкуренция между зрелыми убыточными и новыми
    # Ранжируем зрелых убыточных по score
    unprofiled_scored = [(t, scored_old[t]) for t in unprofitable_mature]
    unprofiled_scored.sort(key=lambda x: x[1], reverse=True)

    # Новые с score 0
    admission_limit = max_replace + max(0, max_bots - len(healthy_old_incubator))
    new_scored = [(t, 0.0) for t in scanner_new[:admission_limit]]

    # Объединяем и сортируем
    competitors = unprofiled_scored + new_scored
    competitors.sort(key=lambda x: x[1], reverse=True)

    # Заполняем оставшиеся слоты
    for t, score in competitors:
        if len(final) >= max_bots:
            break
        final.append(t)

    final_set = set(final)
    to_remove = [t for t in old_incubator if t not in final_set]
    to_add = [t for t in final if t not in old_set]

    logger.info(f"🔄 Rotation: keep={len(final) - len(to_add)}, add={len(to_add)}, remove={len(to_remove)}")
    if to_remove:
        logger.info(f"🔄   removing (worst by score): {to_remove}")
    if to_add:
        logger.info(f"🔄   adding (best from scanner): {to_add}")
    logger.info(f"📋 Final incubator ({len(final)} bots): {final}")
    return final


def _calc_rotation_score(ticker: str, p: dict, min_cycles: int) -> float:
    """
    Рассчитывает score для ротации инкубатора (упрощённый calculate_bot_score).
    Для ботов без paper-state (новых) используется proxy данных от сканера.
    """
    cycles = p.get("cycles", 0)
    net_pnl = p.get("profit", 0.0)

    # Фильтр: если cycles < min_cycles и net_pnl <= 0 — скор = -inf
    if cycles < min_cycles and net_pnl <= 0:
        return -float('inf')

    if net_pnl > 0:
        eff_cycles = max(cycles, min_cycles)
        base_score = (float(net_pnl) / eff_cycles) * math.log1p(cycles)
        return base_score
    else:
        # Бот без прибыли — получает низкий, но не бесконечно низкий скор
        # Чтобы новые тикеры с proxy > 0 могли вытеснить убыточных
        return net_pnl * 0.01  # маленький отрицательный скор

def paper_activity_at(root, ticker, state):
    if state.get('initial_build_pending') or state.get('paper_close_complete') or state.get('startup_blocked'):
        return None
    anchor = state.get('last_rebalance_completed_at') or state.get('initial_build_completed_at')
    start = state.get('started_at', 0)
    if anchor is not None:
        return anchor if isinstance(anchor, (int, float)) and math.isfinite(anchor) and anchor >= start else None
    path = root / 'core/logs' / f'paper_{ticker}.log'
    try:
        for line in reversed(path.read_text(encoding='utf-8', errors='replace').splitlines()):
            if re.search(r'Rebalance #\d+ complete\.', line):
                at = time.mktime(time.strptime(line[:19], '%Y-%m-%d %H:%M:%S'))
                if at >= start:
                    return at
    except (OSError, ValueError):
        pass
    return None


def rotate_idle(final, old, candidates, performance):
    final = list(final)
    metrics = {r['symbol']:r.get('backtest', {}) for r in candidates}
    for ticker in old:
        if performance.get(ticker, {}).get('rotation_protected'):
            continue
        if not performance.get(ticker, {}).get('idle'):
            continue
        current = metrics.get(ticker, {})
        if 'error' in current or 'pass' not in current:
            continue
        if not current['pass']:
            final = [t for t in final if t != ticker]
            logger.info(f'PAPER idle gate rejected: {ticker}')
            continue
        for candidate in candidates:
            symbol = candidate['symbol']
            test = metrics[symbol]
            if symbol in final or symbol in old or not test.get('pass') or 'error' in test:
                continue
            if (test['net_pct'] >= current['net_pct'] and test['max_dd_pct'] <= current['max_dd_pct']
                    and (test['net_pct'] > current['net_pct'] or test['max_dd_pct'] < current['max_dd_pct'])
                    and performance[symbol]['profit'] > performance[ticker]['profit']):
                final = [symbol if t == ticker else t for t in final]
                logger.info(f'PAPER idle replacement: {ticker} -> {symbol}; backtest and cumulative Net improved')
                break
    return final


async def get_bot_efficiency(ticker: str, config: dict, is_real: bool = False) -> dict:
    """
    Строгий расчет эффективности на основе непрерывного трека инкубатора.
    Для REAL ботов читает real_state_{ticker}.json, для paper — paper_state_{ticker}.json.
    """
    if is_real:
        state = await safe_load_json(str(CORE_PATH / f"real_state_{ticker}.json"), {})
    else:
        state = await safe_load_json(str(CORE_PATH / f"paper_state_{ticker}.json"), {})
    min_cycles = config.get("min_cycles_for_rank", 10)

    if not state:
        return {
            "profit": 0.0,
            "cycles": 0,
            "eff": 0.0,
            "trailing_stop_paper_timeout_end": 0.0
        }

    profit_usdt = float(state.get("last_profit", 0.0))
    session_profit = profit_usdt
    rotation_protected = False
    if (not is_real and session_profit < 0 and not state.get('paper_close_complete')
            and not state.get('trailing_stop_triggered')):
        wallet = await safe_load_json(str(CORE_PATH / f"paper_shadow_{ticker}.json"), {})
        rotation_protected = True
        if (wallet and isinstance(wallet.get('positions'), dict)
                and {f'{ticker}_LONG', f'{ticker}_SHORT'}.issubset(wallet['positions'])):
            validate_paper_positions(wallet)
            rotation_protected = any(Decimal(str(qty)) != 0 for qty in wallet['positions'].values())
    if not is_real and (CORE_PATH / "paper_budget.sqlite").exists():
        from core.paper_budget import ticker_history
        history = ticker_history(BASE_PATH, ticker)
        profit_usdt = history['closed_net'] + (session_profit if history['active_session'] == str(state.get('started_at')) else 0)
    cycles = int(state.get("rebalance_cycles", 0))
    cumulative = config.get('real_use_cumulative_paper_cycles', False)
    if type(cumulative) is not bool:
        raise ValueError('real_use_cumulative_paper_cycles must be boolean')
    real_cycles = cycles
    if cumulative and not is_real:
        from core.paper_budget import cumulative_cycles
        real_cycles = cumulative_cycles(BASE_PATH, ticker, state)
    activity = None if is_real else paper_activity_at(BASE_PATH, ticker, state)
    idle_hours = float(config.get("paper_idle_hours", 6.0))
    if not math.isfinite(idle_hours) or idle_hours < 0:
        raise ValueError("paper_idle_hours must be finite and non-negative")

    return {
        "profit": profit_usdt,
        "session_profit": session_profit,
        "rotation_protected": rotation_protected,
        "activity_at": activity,
        "idle": idle_hours > 0 and activity is not None and time.time() - activity >= idle_hours * 3600,
        "cycles": cycles,
        "real_cycles": real_cycles,
        "eff": profit_usdt / max(cycles, min_cycles),
        "trailing_stop_paper_timeout_end": state.get("trailing_stop_paper_timeout_end", 0.0)
    }

async def _confirmed_existing_real_owner(connector, config):
    from core.real_allocation import active_owner, account_key
    owner = active_owner(BASE_PATH)
    if not isinstance(owner, dict) or not isinstance(owner.get("ticker"), str) or not owner.get("id"):
        return None
    ticker = owner["ticker"]
    try:
        await confirm_real_owner(ticker, owner, config=config)
        if account_key(connector) != owner.get("account_key"):
            raise ValueError("REAL owner account key does not match connector")
    except Exception as error:
        logger.warning(
            "REAL existing owner unconfirmed; broad REAL stop/delete disabled: %s", error)
        return None
    return owner


async def _stop_existing_real_owner(owner, reason):
    from . import operator_real as operator
    ticker = owner["ticker"]
    logger.warning("REAL existing owner exact-owner stop/reconcile (%s): %s", reason, ticker)
    return await operator.stop(ticker, expected_owner_id=owner["id"])


def _preserve_active_real_owner_registration(config, ticker, owner_id=None):
    from core.real_allocation import active_owner
    try:
        current = active_owner(BASE_PATH)
    except Exception:
        current = None
    if (isinstance(current, dict) and current.get("ticker") == ticker
            and (owner_id is None or current.get("id") == owner_id)):
        live_swarm = set(config.get("live_swarm") or [])
        live_swarm.add(ticker)
        config["live_swarm"] = live_swarm
        return True
    return False


async def _attempt_existing_real_owner_stop(owner, reason, config):
    try:
        await _stop_existing_real_owner(owner, reason)
    except Exception as error:
        logger.critical(
            "REAL existing owner stop failed (%s): %s; flag/owner/outcome preserved "
            "for reconciliation and PAPER cycle continues", reason, error)
        _preserve_active_real_owner_registration(
            config, owner.get("ticker"), owner.get("id"))
        return False
    return True


async def _resume_existing_real_owner_stop(ticker, owner_id, config):
    from . import operator_real as operator
    try:
        await operator.stop(ticker, expected_owner_id=owner_id)
    except Exception as error:
        logger.critical(
            "REAL existing owner stop resume failed (%s): %s; flag/owner/outcome preserved "
            "for reconciliation and PAPER cycle continues", ticker, error)
        _preserve_active_real_owner_registration(config, ticker, owner_id)
        return False
    live_swarm = set(config.get("live_swarm") or [])
    live_swarm.discard(ticker)
    config["live_swarm"] = live_swarm
    return True


async def _reconcile_existing_real_owner(connector, owner):
    ticker = owner["ticker"]
    try:
        positions = await connector.get_positions()
    except Exception as error:
        logger.warning("REAL existing owner reconciliation unavailable for %s: %s", ticker, error)
        return
    if not isinstance(positions, dict):
        logger.warning("REAL existing owner reconciliation invalid positions payload for %s", ticker)
        return
    wallet = await safe_load_json(str(CORE_PATH / f"shadow_state_{ticker}.json"), {})
    shadow = (wallet.get("positions") if isinstance(wallet, dict) else None) or {}
    mismatches, open_positions, unowned = [], {}, set()
    for key, position in positions.items():
        if not isinstance(key, str) or not isinstance(position, dict):
            mismatches.append(f"invalid exchange position {key!r}")
            continue
        ticker_part = key.split("_")[0]
        try:
            qty = abs(Decimal(str(position.get("qty", "0"))))
        except (InvalidOperation, ValueError):
            mismatches.append(f"invalid exchange qty {key}")
            continue
        if not qty.is_finite():
            mismatches.append(f"non-finite exchange qty {key}")
            continue
        if qty != 0:
            if ticker_part == ticker:
                open_positions[key] = str(qty)
            else:
                unowned.add(ticker_part)
    for leg in ("LONG", "SHORT"):
        key = f"{ticker}_{leg}"
        try:
            exchange_qty = abs(Decimal(str((positions.get(key) or {}).get("qty", "0"))))
            shadow_qty = abs(Decimal(str(shadow.get(key, 0))))
        except (InvalidOperation, ValueError, AttributeError):
            mismatches.append(f"{key}: invalid quantity")
            continue
        if not exchange_qty.is_finite() or not shadow_qty.is_finite() or exchange_qty != shadow_qty:
            mismatches.append(f"{key}: exchange={exchange_qty} shadow={shadow_qty}")
    if mismatches:
        logger.warning(
            "REAL existing owner reconciliation mismatch for %s: %s; manual reconciliation required",
            ticker, "; ".join(mismatches))
    else:
        logger.info(
            "REAL existing owner reconciled: %s open positions=%s; new order/start remains refused",
            ticker, sorted(open_positions))
    if unowned:
        logger.warning(
            "REAL unowned exchange exposure preserved; broad stop/delete disabled: %s",
            sorted(unowned))


async def manage_swarm():
    from filelock import FileLock, Timeout
    # Same locks as operator and manual_pair; no new parallel admission/reaper race.
    try:
        with FileLock(str(CORE_PATH/"manual_market_operator.lock"),timeout=0), FileLock(str(CORE_PATH/"manual_market_launch.lock"),timeout=0):
            hold,owner,reason=_manual_pilot_status()
            if hold:
                return await _manual_pilot_cycle(owner,reason)
            return await _manage_swarm_normal()
    except Timeout:
        logger.warning("Manual operator busy; discretionary PAPER cycle deferred")


async def _manage_swarm_normal():
    logger.info("--- Starting Pure Live Supervisor (Strict Scanner Sync) ---")
    config = await safe_load_json(CONFIG_PATH, {})
    if not config: return
    initial_config = copy.deepcopy(config)
    from scanner.backtest_gate import admission_windows, scanner_min_volume
    admission_windows(config)
    scanner_min_volume(config)
    if type(config.get('real_use_cumulative_paper_cycles', False)) is not bool:
        raise ValueError('real_use_cumulative_paper_cycles must be boolean')

    paper_only = (config.get("paper_mode") is True
                  and config.get("max_bots", 10) <= config.get("paper_mode_bots", 9))
    if paper_only:
        running = await get_pm2_processes()
        if (config.get("live_swarm")
                or any(p.get("name", "").startswith("real-") for p in running)):
            raise RuntimeError("Paper-only swarm refuses to manage existing REAL bots or allocations")
        logger.info("PAPER ONLY: exchange reconciliation and REAL process management disabled.")

    from core.paper_budget import reconcile_terminal_allocations
    returned, blocked_returns = reconcile_terminal_allocations(BASE_PATH)
    for ticker in returned:
        logger.info(f"PAPER terminal capital returned before selection: {ticker}")
    for ticker, reason in blocked_returns.items():
        logger.error(f"PAPER allocation retained; reconciliation required: {ticker}: {reason}")

    # [P1] O(1) lookup: конвертируем list → set для проверок в runtime
    if "black_list" in config and isinstance(config["black_list"], list):
        config["black_list"] = set(config["black_list"])
    if "live_swarm" in config and isinstance(config["live_swarm"], list):
        config["live_swarm"] = set(config["live_swarm"])

    # Инициализация коннектора для операций на бирже
    connector = None
    real_capability_refused = None if paper_only else ValueError("Manual-only candidate: automatic REAL disabled")
    manage_real = False
    real_owner = None

    # !!! [SAFETY GATE] !!!
    # 0. Принудительная проверка согласованности роя с биржевыми позициями
    healed_tickers = set() if not manage_real else await enforce_swarm_consistency(connector, config)

    # 0.5. [SSOT] Чтение и маршрутизация сигналов от ботов (stop/exit flags)
    # Worker → Read-Only + Signal. Supervisor — единственный мутатор config.json.
    signals_dir = BASE_PATH / "signals"
    now_ts = time.time()
    toxic_cooldown_sec = config.get("toxic_cooldown_days", 0.02) * 86400
    probation_cooldown_sec = config.get("probation_period_days", 0.041) * 86400

    bl_paper = config.get("toxic_blacklist_paper", {})
    bl_real = config.get("toxic_blacklist_real", {})
    prob_paper = config.get("probation_paper", {})
    prob_real = config.get("probation_real", {})

    if signals_dir.exists():
        for flag_file in signals_dir.glob("*.flag"):
            parts = flag_file.stem.split("_", 2)
            if len(parts) != 3:
                await asyncio.to_thread(flag_file.unlink)
                continue

            signal_type, mode_tag, ticker = parts
            resume_stop_owner_id = None
            if mode_tag != "paper":
                if paper_only:
                    continue
                if real_capability_refused is not None and (
                        real_owner is None or ticker != real_owner.get("ticker")):
                    if signal_type == "stop":
                        marker = read_real_stop_marker(CORE_PATH, ticker)
                        if (isinstance(marker, dict)
                                and marker.get("status") in ("pending", "retired")
                                and isinstance(marker.get("owner_id"), str)
                                and marker.get("owner_id")):
                            resume_stop_owner_id = marker["owner_id"]
                    if resume_stop_owner_id is None:
                        logger.warning(
                            "REAL signal preserved; no confirmed existing owner for %s; "
                            "broad stop/delete disabled", flag_file.name)
                        continue

            # 1. Удаляем из live_swarm в любом случае
            live_swarm = config.get("live_swarm", [])
            if mode_tag == "real" and ticker in live_swarm:
                live_swarm.remove(ticker)
                config["live_swarm"] = live_swarm
                logger.info(f"🗑️ {ticker} removed from live_swarm (signal: {signal_type})")

            # 2. Маршрутизация по типу сигнала
            if signal_type == "stop":
                # Токсичный исход (Убыток/Ликвидация) → toxic_blacklist + permanent black_list
                bl_key = "toxic_blacklist_paper" if mode_tag == "paper" else "toxic_blacklist_real"
                if bl_key not in config:
                    config[bl_key] = {}
                config[bl_key][ticker] = now_ts + toxic_cooldown_sec

                stop_key = "paper_stop_blacklist" if mode_tag == "paper" else "real_stop_blacklist"
                config[stop_key] = sorted(set(config.get(stop_key,[])) | {ticker})

                logger.critical(
                    f"🚫 STOP signal: {ticker} ({mode_tag}) → {bl_key} + mode-specific STOP list "
                    f"(expires {time.ctime(now_ts + toxic_cooldown_sec)})"
                )

            elif signal_type in ("exit", "siphon", "drawdown"):
                # Прибыльный исход (Пробация) → probation (мягкий cooldown, без перманентного бана)
                prob_key = "probation_paper" if mode_tag == "paper" else "probation_real"
                probation = prob_paper if mode_tag == "paper" else prob_real
                cooldown_sec = toxic_cooldown_sec if signal_type == "siphon" else probation_cooldown_sec
                closed = await safe_load_json(str(CORE_PATH / f'{mode_tag}_state_{ticker}.json'), {})
                strategy_stop = closed.get('stop_reason') in ('equity_trailing_stop', 'max_dd_stop', 'max_drawdown', 'liquidation_guard')
                if strategy_stop:
                    wallet_name = 'paper_shadow' if mode_tag == 'paper' else 'shadow_state'
                    wallet = await safe_load_json(str(CORE_PATH / f'{wallet_name}_{ticker}.json'), {})
                    if (closed.get('startup_blocked') or not closed.get('trailing_stop_triggered')
                            or not wallet.get('positions') or any(float(q) != 0 for q in wallet['positions'].values())
                            or (mode_tag == 'paper' and not closed.get('paper_close_complete'))
                            or (mode_tag == 'real' and closed.get('live_close', {}).get('status') != 'complete')):
                        raise ValueError(f'Strategy cooldown requires a confirmed terminal close: {ticker}')
                    until = float(closed['restart_not_before'])
                    if not math.isfinite(until) or until < 0:
                        raise ValueError('Invalid strategy cooldown deadline')
                    probation[ticker] = until
                else:
                    probation[ticker] = now_ts + cooldown_sec
                config[prob_key] = probation

                if signal_type == "siphon":
                    closed = await safe_load_json(str(CORE_PATH / f"{mode_tag}_state_{ticker}.json"), {})
                    if (not closed.get("trailing_stop_triggered") or closed.get("startup_blocked")
                            or closed.get("rebalance_inflight") or (closed.get("funding_halt") or {}).get("active")):
                        raise ValueError(f"SAFE credit requires a reconciled terminal session: {ticker}")
                    if mode_tag == "paper":
                        wallet = await safe_load_json(str(CORE_PATH / f"paper_shadow_{ticker}.json"), {})
                        if (not closed.get("paper_close_complete") or "positions" not in wallet
                                or any(float(qty) != 0 for qty in wallet["positions"].values())):
                            raise ValueError(f"SAFE credit requires verified flat PAPER positions: {ticker}")
                    else:
                        positions = await connector.get_positions()
                        if any(float(p["qty"]) != 0 for key,p in positions.items() if key.split("_")[0] == ticker):
                            raise ValueError(f"SAFE credit requires verified flat REAL positions: {ticker}")
                    siphoning.credit_reserve(config, mode_tag, ticker, closed)
                if strategy_stop or signal_type in ("siphon", "drawdown"):
                    signal_config = copy.deepcopy(config)
                    signal_config["black_list"] = sorted(config.get("black_list", []))
                    signal_config["live_swarm"] = sorted(config.get("live_swarm", []))
                    await _save_swarm_config(CONFIG_PATH, initial_config, signal_config)

                logger.info(
                    f"✅ EXIT signal: {ticker} ({mode_tag}) → {prob_key} "
                    f"(expires {time.ctime(now_ts + cooldown_sec)})"
                )
            else:
                logger.warning(f"⚠️ Unknown signal type '{signal_type}' for {ticker}. Ignoring.")

            stop_failed = False
            if mode_tag == "real" and signal_type == "stop":
                if real_owner is not None and ticker == real_owner.get("ticker"):
                    if not await _attempt_existing_real_owner_stop(
                            real_owner, "stop signal", config):
                        stop_failed = True
                    real_owner = None
                elif resume_stop_owner_id is not None:
                    if not await _resume_existing_real_owner_stop(
                            ticker, resume_stop_owner_id, config):
                        stop_failed = True
                    real_owner = None
            if stop_failed:
                continue

            # 3. Удаляем обработанный флаг (async — не блокируем event loop)
            try:
                await asyncio.to_thread(flag_file.unlink)
            except OSError:
                pass

    # Сохраняем обновлённые списки в config для последующей логики
    config["toxic_blacklist_paper"] = bl_paper
    config["toxic_blacklist_real"] = bl_real
    config["probation_paper"] = prob_paper
    config["probation_real"] = prob_real

    # Prune expired entries from blacklists and apply Amnesty (reset state)
    for mode, bl_dict, bl_key in [("paper", bl_paper, "toxic_blacklist_paper"), ("real", bl_real, "toxic_blacklist_real")]:
        if (paper_only or real_capability_refused is not None) and mode == "real":
            continue
        active_bl = {}
        for t, exp in bl_dict.items():
            if exp > now_ts:
                active_bl[t] = exp
            else:
                # Amnesty: reset state file flags to allow re-entry
                state_path = CORE_PATH / f"{mode}_state_{t}.json"
                if state_path.exists():
                    try:
                        s = safe_load_json_sync(str(state_path), {})
                        if s.get("trailing_stop_triggered") and not s.get("paper_close_complete"):
                            s["trailing_stop_triggered"] = False
                            s["trailing_stop_violation_start"] = 0.0
                            s["trailing_stop_paper_timeout_end"] = 0.0
                            safe_save_json_sync(str(state_path), s)
                            logger.info(f"✨ Amnesty granted for {mode.upper()} {t}. TS flags cleared.")
                    except Exception as e: pass
        config[bl_key] = active_bl

    # Prune expired probation entries (soft cooldown — no Amnesty state reset needed)
    for prob_key in ["probation_paper", "probation_real"]:
        prob_dict = config.get(prob_key, {})
        if prob_dict:
            config[prob_key] = {t: exp for t, exp in prob_dict.items() if exp > now_ts}

    # [CACHE] Один вызов pm2 jlist на цикл — результат переиспользуется везде
    running_bots = await get_running_bots_info()
    if paper_only:
        running_bots = {k: v for k, v in running_bots.items() if k.startswith("p_")}
    elif real_capability_refused is not None:
        allowed_real_key = f"r_{real_owner['ticker']}" if real_owner is not None else None
        running_bots = {k: v for k, v in running_bots.items()
                        if k.startswith("p_") or k == allowed_real_key}

    # Дополняем кэш процессов "оздоровленными" тикерами, чтобы защитить их от PM2 latency
    for t in healed_tickers:
        r_key = f"r_{t}"
        if r_key not in running_bots:
            running_bots[r_key] = {"name": f"real-{t.replace('USDT', '').lower()}", "paper": False}

    # [REAPER GUARD] Clean up zombie PM2 processes that hit TS
    for key, info in list(running_bots.items()):
        is_paper = info["paper"]
        # key format is 'p_TICKER' or 'r_TICKER' (see get_running_bots_info)
        parts = key.split("_")
        if len(parts) < 2:
            continue
        ticker = parts[1]
        mode_prefix = "paper" if is_paper else "real"
        state_path = CORE_PATH / f"{mode_prefix}_state_{ticker}.json"
        if state_path.exists():
            try:
                s_data = safe_load_json_sync(str(state_path), {})
            except Exception:
                s_data = {}
            if s_data.get("trailing_stop_triggered", False):
                logger.info(f"🧹 Reaper Guard: Deleting zombie PM2 process for {mode_prefix.upper()} {ticker} (TS Triggered)")
                if (not is_paper and real_owner is not None
                        and ticker == real_owner.get("ticker")):
                    if await _attempt_existing_real_owner_stop(
                            real_owner, "trailing stop state", config):
                        live_swarm = config.get("live_swarm", [])
                        if ticker in live_swarm:
                            live_swarm.remove(ticker)
                            config["live_swarm"] = live_swarm
                    real_owner = None
                else:
                    try:
                        await stop_bot(ticker, is_paper)
                    except Exception:
                        pass
                running_bots.pop(key, None)

    if real_owner is not None:
        await _reconcile_existing_real_owner(connector, real_owner)

    logger.info("Running ticker scanner (Min Vol: %.2fM)...", scanner_min_volume(config)/1e6)
    try:
        from scanner.backtest_gate import scanner_min_volume
        scanner_results = await asyncio.wait_for(run_scanner(quiet=True, min_volume=scanner_min_volume(config)), timeout=60)
        if not scanner_results:
            logger.error("❌ Scanner returned nothing. Aborting cycle to prevent config wipe.")
            return
    except asyncio.TimeoutError:
        logger.error("❌ Scanner timed out after 120s. Aborting cycle to prevent config wipe.")
        return
    except Exception as e:
        logger.error(f"❌ Scanner failed: {e}")
        return

    # 2. Формирование списка Инкубатора (Selective Rotation)
    # Сначала фильтруем сканер от toxic, потом мержим с текущим инкубатором
    now = time.time()
    cooldown_sec = config.get("toxic_cooldown_days", config.get("scanner_period_days", 1.0)) * 86400
    bl_paper = config.get("toxic_blacklist_paper", {})

    # Обновляем toxic_blacklist от сканера
    for r in scanner_results:
        symbol = r['symbol']
        if r.get('is_toxic') and symbol not in bl_paper:
            expiry = now + cooldown_sec
            bl_paper[symbol] = expiry
            logger.info(f"🚫 {symbol} marked toxic by scanner. Blacklisted (PAPER) until {time.ctime(expiry)}")

    config["toxic_blacklist_paper"] = bl_paper

    # "Чистый" результат сканера (без toxic) — для selective_merge
    clean_scanner = []
    for r in scanner_results:
        symbol = r['symbol']
        if config.get("probation_paper", {}).get(symbol, 0) > time.time():
            continue
        if symbol in bl_paper or symbol in config.get("paper_stop_blacklist",[]):
            logger.info(f"⏳ {symbol} is in Toxic Quarantine. Skipping.")
            continue
        clean_scanner.append(r)

    # Declarations are candidates, not proof of an existing protected session.
    running_paper_from_pm2 = [k.replace("p_", "") for k in running_bots.keys() if k.startswith("p_")]
    reserved_paper = set()
    if (CORE_PATH / "paper_budget.sqlite").exists():
        from core.paper_budget import read_budget
        reserved_paper = set(read_budget(BASE_PATH)["allocations"])
    old_incubator = sorted(set(running_paper_from_pm2).union(reserved_paper) - set(returned))
    if (CORE_PATH / "paper_budget.sqlite").exists():
        from core.paper_budget import ticker_history
        cooldown = config.get('toxic_cooldown_days', 0.1) * 86400
        blocked = {t for t in set(old_incubator).union(r['symbol'] for r in clean_scanner)
                   if ticker_history(BASE_PATH, t)['loss_at'] + cooldown > time.time()}
        clean_scanner = [r for r in clean_scanner if r['symbol'] not in blocked]
        old_incubator = [t for t in old_incubator if t not in blocked]

    # Фильтруем тикеры в toxic_blacklist_paper — они не должны попадать в инкубатор
    old_incubator = [t for t in old_incubator if t not in bl_paper
                     and t not in config.get("paper_stop_blacklist",[])
                     and config.get("probation_paper", {}).get(t, 0) <= time.time()]

    old_perf_tasks = [get_bot_efficiency(t, config) for t in old_incubator]
    old_perf_results = await asyncio.gather(*old_perf_tasks)
    global_perf_map = dict(zip(old_incubator, old_perf_results))
    idle_tickers = {t for t in old_incubator if global_perf_map[t].get('idle')}
    # Собираем метрики для старых тикеров (для оценки PnL в ротации)
    if config.get("paper_backtest_gate", False):
        from scanner.backtest_gate import filter_candidates, admission_windows
        before_gate = len(clean_scanner)
        clean_scanner = await filter_candidates(BASE_PATH, clean_scanner, config, set(old_incubator), reassess=idle_tickers)
        logger.info(f"PAPER backtest gate: {before_gate} -> {len(clean_scanner)} candidates; existing sessions retained; windows={admission_windows(config)}, each Net>0, DD<=50%, cycles>=2")

    # Selective Rotation: мержим старых + новых
    from core.paper_budget import selection_ready
    if not selection_ready(BASE_PATH, config):
        logger.info('PAPER selection deferred after confirmed close')
        return
    limit_bots = config.get('paper_mode_bots', config.get('max_bots', 20))
    final_incubator = await selective_merge_incubator(
        old_incubator=old_incubator,
        scanner_results=clean_scanner,
        config=config,
        perf_map=global_perf_map,
    )
    if idle_tickers and config.get('paper_backtest_gate', False):
        new_tickers = [r['symbol'] for r in clean_scanner if r['symbol'] not in global_perf_map]
        new_performance = await asyncio.gather(*(get_bot_efficiency(t, config) for t in new_tickers))
        global_perf_map.update(zip(new_tickers, new_performance))
        final_incubator = rotate_idle(final_incubator, old_incubator, clean_scanner, global_perf_map)

    logger.info(f"📋 Incubator ready: {final_incubator}")

    # 3. Выбор Чемпионов для REAL
    # [FIX-2] Собираем метрики для ВСЕХ кандидатов (final_incubator + текущие REAL боты),
    # а не только для final_incubator. Иначе REAL бот, выпавший из инкубатора,
    # получает fallback profit=0.0 → -INF → автоматический стоп.
    # [OPTIMIZATION] Повторно используем running_bots из начала цикла (строка ~424) —
    # читаем с диска только тикеров, которых ещё нет в global_perf_map.
    current_real_tickers = [k.replace("r_", "") for k in running_bots.keys() if k.startswith("r_")]
    # Объединяем с только что восстановленными ботами для компенсации задержки старта PM2
    current_real_tickers = list(set(current_real_tickers).union(healed_tickers))

    # [FIX] Удаляем карантинных ботов из пула "текущих", чтобы они не попали в target_real_bots
    bl_real = config.get("toxic_blacklist_real", {})
    current_real_tickers = [t for t in current_real_tickers if t not in bl_real]

    all_evaluated_tickers = set(final_incubator).union(current_real_tickers)

    missing_tickers = [t for t in all_evaluated_tickers if t not in global_perf_map]
    if missing_tickers:
        logger.info(f"📊 Fetching missing performance data for {len(missing_tickers)} candidates...")
        # Для REAL ботов читаем real_state, для paper — paper_state
        missing_tasks = [get_bot_efficiency(t, config, is_real=(t in current_real_tickers)) for t in missing_tickers]
        missing_results = await asyncio.gather(*missing_tasks)
        global_perf_map.update(dict(zip(missing_tickers, missing_results)))

    perf_map = global_perf_map

    # Сортировка по эффективности
    replacement_threshold = config.get("replacement_efficiency_threshold_pct", 20.0)
    min_cycles_required = config.get("min_cycles_for_rank", 10)
    real_whitelist = set(config.get("real_whitelist", []))

    ready_pool = []
    use_whitelist = config.get("use_real_whitelist", True)

    for ticker in all_evaluated_tickers:
        # Whitelist check
        if use_whitelist and ticker not in real_whitelist and ticker not in current_real_tickers:
            logger.info(f"🚫 Skipping {ticker}: Not in real_whitelist and not a currently running real bot.")
            continue

        # Strict Blacklist Guard
        if ticker in bl_real:
            logger.info(f"🚫 Skipping {ticker}: In REAL toxic blacklist. Quarantined.")
            continue

        # 1. Fetch data
        is_running_real = ticker in current_real_tickers
        p = perf_map.get(ticker)
        if p is None:
            p = {"profit": 0.0, "cycles": 0, "eff": 0.0, "trailing_stop_paper_timeout_end": 0.0}

        if not is_running_real:
            p = dict(p, cycles=p.get('real_cycles', p['cycles']))

        # 2. Strict Drawdown Protection (Highest Priority)
        # Используем profit из perf_map (для REAL ботов — из real_state, для paper — из paper_state)
        is_in_drawdown = is_running_real and p.get("profit", 0.0) < 0

        # 3. [P3] Probation Check — единый источник кулдаунов в config (не в state-файле)
        prob_key = "probation_paper" if not is_running_real else "probation_real"
        prob_dict = config.get(prob_key, {})
        if ticker in prob_dict and time.time() < prob_dict[ticker]:
            logger.info(f"⏳ Skipping {ticker}: In {prob_key} until {time.ctime(prob_dict[ticker])}.")
            continue

        # 4. Scoring Logic
        sort_eff = calculate_bot_score(
            ticker=ticker,
            p=p,
            is_running_real=is_running_real,
            is_in_drawdown=is_in_drawdown,
            min_cycles_required=min_cycles_required
        )

        p['sort_eff'] = sort_eff
        perf_map[ticker] = p
        if sort_eff > -float('inf'):
            ready_pool.append(ticker)

    ready_pool.sort(key=lambda x: perf_map.get(x, {}).get('sort_eff', -float('inf')), reverse=True)
    max_real_slots = max(
        0, config.get("max_bots", 10) - config.get("paper_mode_bots", 9))

    # Sophisticated substitution logic: hysteresis, profit protection, and score cushion
    # current_real_tickers is already strictly filtered from bl_real above
    # current_real_tickers = [k.replace("r_", "") for k in running_bots.keys() if k.startswith("r_")]

    # 1. Start with currently running bots
    target_real_bots = list(current_real_tickers)
    if real_capability_refused is not None:
        existing_live = set(config.get("live_swarm") or [])
        if real_owner is not None:
            owner_ticker = real_owner.get("ticker")
            if owner_ticker in bl_real:
                target_real_bots = sorted(existing_live - {owner_ticker})
            else:
                target_real_bots = sorted(existing_live | {owner_ticker})
        else:
            target_real_bots = sorted(existing_live)
        max_real_slots = len(target_real_bots)

    # 2. Identify candidates from incubator (ready_pool)
    # Candidates are those in ready_pool NOT currently running as REAL
    incubator_candidates = [t for t in ready_pool if t not in current_real_tickers]

    # 3. Filling empty slots
    while len(target_real_bots) < max_real_slots and incubator_candidates:
        best_cand = incubator_candidates.pop(0)
        if best_cand not in target_real_bots:
            target_real_bots.append(best_cand)
            logger.info(f"✅ Filling empty REAL slot with {best_cand}")

    # 2. Evaluate replacing existing REAL bots with better candidates
    if incubator_candidates and real_capability_refused is None:
        real_bots_scoring = []
        for t in current_real_tickers:
            p = perf_map.get(t, {})
            score = p.get('sort_eff', -float('inf'))
            profit = p.get('profit', 0.0)
            cycles = p.get('cycles', 0)
            real_bots_scoring.append((t, score, profit, cycles))

        # Sort: worst score first for potential replacement
        real_bots_sorted = sorted(real_bots_scoring, key=lambda x: (x[1], x[2]))

        max_replace = config.get("max_replace_per_cycle", 1)
        replacements_count = 0

        for ticker, score, profit, cycles in real_bots_sorted:
            if not incubator_candidates:
                break

            # Skip if score is INF (drawdown protection - locked in combat)
            if score == float('inf'):
                continue

            # Сбор метрик времени жизни бота для гистерезиса
            state_path = CORE_PATH / f"real_state_{ticker}.json"
            started_at = time.time()
            if state_path.exists():
                try:
                    with open(state_path, "r", encoding="utf-8") as f:
                        sdata = json.load(f)
                        started_at = sdata.get("started_at", time.time())
                except Exception:
                    pass

            age_hours = (time.time() - started_at) / 3600.0
            probation_days = config.get("probation_period_days", 0.01)
            probation_hours = probation_days * 24.0

            # Если у бота много циклов, он не на испытательном сроке, даже если стейт файл новый
            is_probation = age_hours < probation_hours and cycles < config.get("min_cycles_for_rank", 20)

            best_cand = incubator_candidates[0]
            cand_score = perf_map.get(best_cand, {}).get('sort_eff', -float('inf'))

            logger.info(
                f"🧐 Evaluating REAL {ticker} [Score: {score:.4f}, Profit: ${profit:.2f}, Age: {age_hours:.2f}h] "
                f"vs Candidate {best_cand} [Score: {cand_score:.4f}]"
            )

            # Защита 1: Временной гистерезис (Испытательный срок)
            if is_probation:
                logger.info(f"🛡️ Hysteresis Guard: Protecting {ticker}. Age: {age_hours:.2f}h, Cycles: {cycles} < Min Cycles.")
                continue

            # Защита 2: Защита прибыльных позиций
            if profit > 0.0:
                logger.info(f"🛡️ Profit Guard: Protecting {ticker} from replacement because it has positive profit (${profit:.2f})")
                continue

            # Защита 3: Порог изменения скоринга (Score Cushion) — из конфига
            score_cushion = config.get("replacement_efficiency_threshold_pct", 25.0) / 100.0
            if cand_score > (score + score_cushion):
                logger.info(f"♻️ Substitution Triggered: Replacing {ticker} with {best_cand} (Score delta {cand_score - score:.4f} > Cushion {score_cushion})")
                if ticker in target_real_bots:
                    target_real_bots.remove(ticker)
                target_real_bots.append(best_cand)
                incubator_candidates.pop(0)
                replacements_count += 1
                if replacements_count >= max_replace:
                    break
            else:
                logger.info(f"⏭️ Skipping Replacement: Candidate {best_cand} score is not high enough to warrant rotation (Required cushion: +{score_cushion})")

    # 3. Final safety check: if we somehow have more bots than slots (e.g. config change), trim the worst ones
    if len(target_real_bots) > max_real_slots:
        target_real_bots_scored = []
        for t in target_real_bots:
            target_real_bots_scored.append((t, perf_map.get(t, {}).get('sort_eff', -float('inf'))))
        # Keep INF scores (drawdown protection) and then best scores
        target_real_bots_scored.sort(key=lambda x: x[1], reverse=True)
        target_real_bots = [t for t, s in target_real_bots_scored[:max_real_slots]]
        logger.info(f"✂️ Reduced REAL swarm to {max_real_slots} slots by removing least efficient bots.")
    # -------------------------------------------------------------------------
    # 3.5. [Authoritative Cleanup] Close exchange positions for those not in live_swarm/whitelist,
    # even if PM2 process is missing (stray positions).
    real_whitelist = config.get("real_whitelist", [])
    active_positions = {} if not manage_real else await connector.get_positions()
    allowed_cleanup_tickers = set(target_real_bots).union(set(real_whitelist))
    stray_tickers = {key.split('_')[0] for key, position in active_positions.items()
                     if float(position.get("qty", 0)) != 0 and key.split('_')[0] not in allowed_cleanup_tickers}
    for ticker in sorted(stray_tickers):
        logger.warning(f"Authoritative Cleanup: closing unassigned REAL owner {ticker}")
        await stop_bot(ticker, is_paper=False)

    # 4. Исполнение в PM2: Доктрина Параллельного Слежения (Защищенная версия)
    # -------------------------------------------------------------------------
    # [REAPER GUARD] Phase: Reconciling PM2 state with target configuration.
    logger.info("⚔️ [REAPER GUARD] Phase: Reconciling PM2 state with target configuration.")
    if not selection_ready(BASE_PATH, config):
        logger.info('PAPER execution deferred: close occurred during selection')
        return
    await _reconcile_swarm_state_unlocked(final_incubator, "paper")
    real_cleanup_pool = list(set(target_real_bots).union(set(config.get("real_whitelist", []))))
    if manage_real:
        await reconcile_swarm_state(real_cleanup_pool, "real")

    # Обновляем кэш процессов после тотальной зачистки орфанов
    running_bots = await get_running_bots_info()
    if paper_only:
        running_bots = {k: v for k, v in running_bots.items() if k.startswith("p_")}
    elif real_capability_refused is not None:
        allowed_real_key = f"r_{real_owner['ticker']}" if real_owner is not None else None
        running_bots = {k: v for k, v in running_bots.items()
                        if k.startswith("p_") or k == allowed_real_key}
    # Создаем мутабельное множество текущих запущенных ключей для исключения рассинхрона
    active_running_keys = set(running_bots.keys())

    # Сначала гасим тех, кто вылетел
    real_whitelist = config.get("real_whitelist", [])
    for key, info in list(running_bots.items()):
        ticker = key.split("_")[1]

        if key.startswith("p_") and ticker not in final_incubator:
            logger.info(f"🛑 Stopping Incubator (Out of Scanner): {ticker}")
            await stop_bot(ticker, is_paper=True)
            active_running_keys.discard(key)

        if key.startswith("r_") and ticker not in target_real_bots:
            if manage_real:
                if ticker in real_whitelist:
                    logger.info(f"🛡️ Whitelist Guard: {ticker} is not in target_real_bots but is explicitly whitelisted. Skipping termination.")
                    continue

                logger.info(f"🛑 Stopping Combat REAL process: {ticker} (Rolling back to pure paper tracking)")
                await stop_bot(ticker, is_paper=False)
                active_running_keys.discard(key)
            elif real_owner is not None and ticker == real_owner.get("ticker"):
                if not await _attempt_existing_real_owner_stop(
                        real_owner, "not in target swarm", config):
                    target_real_bots = sorted(set(target_real_bots).union({ticker}))
                real_owner = None
                active_running_keys.discard(key)

    # Пауза для стабильности дескрипторов PM2
    await asyncio.sleep(1.5)

    # ЗАПУСК: Инкубатор (PAPER) работает ВСЕГДА для всех тикеров из сканера
    for ticker in final_incubator:
        p_key = f"p_{ticker}"
        if p_key not in active_running_keys:
            if not selection_ready(BASE_PATH, config):
                logger.info('PAPER launch deferred after confirmed close')
                break
            logger.info(f"🚀 [A] Launching Continuous Incubator (PAPER): {ticker}")
            await start_bot(ticker, is_paper=True, config=config)
            active_running_keys.add(p_key) # Жестко фиксируем запуск локально

    # ЗАПУСК: Боевые боты (REAL) включаются ПАРАЛЛЕЛЬНО к бумажным
    if manage_real:
        for ticker in target_real_bots:
            r_key = f"r_{ticker}"
            if r_key not in active_running_keys:
                logger.info(f"🔥 [A] LAUNCHING PARALLEL COMBAT (REAL): {ticker}")
                try:
                    await start_bot(ticker, is_paper=False, config=config)
                except ValueError as error:
                    if str(error).startswith("REAL launch refused before registration/allocation/process start:"):
                        logger.warning("REAL launch skipped by capability preflight: %s: %s", ticker, error)
                        target_real_bots = [t for t in target_real_bots if t != ticker]
                        continue
                    from core.real_allocation import active_owner
                    owner = active_owner(BASE_PATH)
                    if ((owner and owner.get("ticker") == ticker)
                            or read_real_stop_marker(CORE_PATH, ticker) is not None):
                        logger.warning(
                            "REAL launch refused: active owner/stop registration for %s: %s; "
                            "cycle ends without config mutation", ticker, error)
                        return
                    raise
                active_running_keys.add(r_key) # Жестко фиксируем запуск локально

    # 5. Сохранение конфига: СНАЧАЛА пишем целевой пул, ЗАТЕМ прогоняем через Invariant Gate
    config["live_swarm"] = sorted(target_real_bots)

    # --- [INVARIANT GATE] ---
    if manage_real:
        await enforce_invariant_gate(connector, config)
    config["tickers"] = sorted(final_incubator)
    if paper_only and config.get("base_ticker") not in final_incubator:
        config["base_ticker"] = config["tickers"][0] if config["tickers"] else ""

    # [P1] Конвертируем set → sorted list для JSON-сериализации
    if "black_list" in config and isinstance(config["black_list"], set):
        config["black_list"] = sorted(config["black_list"])
    if "live_swarm" in config and isinstance(config["live_swarm"], set):
        config["live_swarm"] = sorted(config["live_swarm"])

    config = await _save_swarm_config(CONFIG_PATH, initial_config, config)
    await (await asyncio.create_subprocess_shell(
        "pm2 save", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, env=paper_child_environment()
    )).wait()
    logger.info(f"Cycle Complete. REAL Swarm: {config['live_swarm']}")

    # -------------------------------------------------------------------------
    # 5.5. [GUARD] Ensure real bots from live_swarm are actually running in PM2.
    # After supervisor restart, PM2 may have lost processes but config still has
    # them in live_swarm. This detects missing processes and relaunches them.
    # -------------------------------------------------------------------------
    if manage_real:
        await _ensure_real_bots_alive(config)


async def _ensure_real_bots_alive(config: dict):
    if config.get("live_swarm"):
        logger.warning("Manual-only REAL: no automatic process restart; reconcile explicitly")

if __name__ == "__main__":
    asyncio.run(manage_swarm())
