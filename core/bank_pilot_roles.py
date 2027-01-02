"""Narrow role perimeter; REAL effects are intentionally DORMANT.
Post-pair review receipt is NOT an effect/launch authority. No provider enrolled.
"""
import os,json,hashlib,time,stat,sqlite3
from pathlib import Path
from contextlib import closing
from filelock import FileLock

BANK="BANKUSDT"
READ_METHODS=frozenset({"futures_ping","futures_position_information","futures_mark_price",
"futures_symbol_ticker","get_all_tickers","futures_exchange_info","futures_klines","futures_account",
"futures_get_open_orders","futures_get_open_algo_orders","futures_get_position_mode","futures_account_balance",
"futures_order_book","futures_commission_rate","futures_get_order","futures_income_history","futures_account_trades"})
PUBLIC_METHODS=frozenset({"futures_ping","futures_mark_price","futures_symbol_ticker","get_all_tickers",
"futures_exchange_info","futures_klines","futures_order_book"})
MUTATING_METHODS=frozenset({"futures_create_order","futures_cancel_order","futures_change_leverage","futures_change_margin_type"})
class AuthorityError(ValueError): pass
def require_scope(*a,**kw):
    raise AuthorityError("BANK REAL external owner/effect/worker provider not enrolled; NO-GO")
def _plain(v):
    k=type(v)
    if v is None or k in (bool,int,float,str):return v
    if k is list:return [_plain(x) for x in v]
    if k is dict and all(type(x)is str for x in v):return {x:_plain(y) for x,y in v.items()}
    raise AuthorityError("SDK result is not plain JSON data")
class SDKCapability:
    __slots__=("__sdk","__public_only")
    def __init__(self,sdk,account_key=None,*,public_only=False):
        if account_key is not None:require_scope()
        self.__sdk=sdk;self.__public_only=public_only
    def __getattr__(self,name):
        if self.__public_only and name not in PUBLIC_METHODS:
            raise AuthorityError("PAPER public denies non-public method")
        if name in READ_METHODS:
            def read(*a,**kw):return _plain(getattr(self.__sdk,name)(*a,**kw))
            return read
        if name in MUTATING_METHODS:require_scope()
        raise AuthorityError("SDK method denied")
def paper_child_environment():
    # Allow only operating-system/runtime path names needed by Windows PM2.
    allowed={"SYSTEMROOT","WINDIR","SYSTEMDRIVE","COMSPEC","PATH","PATHEXT","TEMP","TMP",
             "USERPROFILE","APPDATA","LOCALAPPDATA","HOMEDRIVE","HOMEPATH","PROGRAMFILES",
             "PROGRAMFILES(X86)","PROGRAMDATA","PM2_HOME","TZ","LANG","PYTHONIOENCODING"}
    return {k:os.environ[k] for k in os.environ if k.upper() in allowed}

def require_clean_startup_environment():
    # Environment only: this is not a storage/ACL or live PM2 custody guarantee.
    names = {name.upper() for name in os.environ}
    forbidden = {"BINANCE_API_KEY", "BINANCE_SECRET_KEY", "REAL_API_KEY", "REAL_SECRET_KEY",
                 "REAL_PROVIDER_TOKEN", "OWNER_SIGNING_KEY"}
    if any(name in forbidden or ("BINANCE" in name and any(part in name for part in ("KEY", "SECRET", "TOKEN")))
           or ("REAL" in name and any(part in name for part in ("KEY", "SECRET", "TOKEN")))
           for name in names):
        raise AuthorityError("Shared credential environment refused; no values inspected")


def canonical(x):return json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def need(x,msg):
    if not x:raise AuthorityError(msg)
def verify_external_owner(document):
    """External owner-authenticated provider absent. No env/config/flag fallback."""
    raise AuthorityError("external owner consent verifier not enrolled")
def clean_path(p):
    p=Path(p);need(p.is_absolute() and p.resolve()==p,"canonical consent path required")
    for q in (p,*p.parents):
        st=q.lstat()
        need(not stat.S_ISLNK(st.st_mode) and not getattr(st,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT,"consent alias")
        need(not stat.S_ISREG(st.st_mode) or st.st_nlink==1,"consent hardlink")
    return p
def bind_review_receipt(root,source_root,doc):
    """One-use post-pair review receipt only; never authorizes connector/effect.
    Positive test uses pre-existing synthetic R6 actual-generated owner/attempt
    facts; future actual provider and pre-owner/effect sequence are not shipped.
    """
    verify_external_owner(doc)
    root=clean_path(root);source_root=clean_path(source_root)
    expected_sources=("core/main.py","core/connector.py","core/bank_pilot_roles.py","core/manual_market.py","core/real_allocation.py","supervisor/operator_real.py","supervisor/swarm_manager.py","core/live_close.py")
    fields={"schema","root","source_root","ticker","operation","challenge","owner_decision","epoch","subject_account_id","credential_role_id","role","r6_account_key","owner_id","attempt_id","issued_ms","expires_ms","source_sha256","config_sha256","attempt_sha256","ledger_sha256","actual_execution_authorized"}
    def verify():
        verify_external_owner(doc)
        need(type(doc)is dict and set(doc)==fields and doc["schema"]=="bank-owner-postpair-review-v1" and doc["root"]==str(root) and doc["source_root"]==str(source_root) and doc["ticker"]==BANK and doc["operation"]=="post_pair_review_only" and doc["role"]=="REAL_DEDICATED" and doc["actual_execution_authorized"] is False,"wrong consent scope/role")
        need(all(type(doc[k])is str and doc[k] for k in ("challenge","owner_decision","epoch","subject_account_id","credential_role_id","r6_account_key","owner_id","attempt_id")),"missing consent identity")
        now=time.time_ns()//1000000;need(type(doc["issued_ms"])is int and type(doc["expires_ms"])is int and doc["issued_ms"]<=now<doc["expires_ms"]<=doc["issued_ms"]+120000,"expired external consent")
        need(doc["source_sha256"]=={k:sha(clean_path(source_root/k)) for k in expected_sources},"source changed")
        cfg=clean_path(root/"config.json");at=clean_path(root/"core/manual_market_attempt_BANKUSDT.json");db=clean_path(root/"core/real_budget.sqlite")
        need(not any(os.path.lexists(Path(str(db)+x)) for x in ("-wal","-shm","-journal")),"ledger sidefile HOLD")
        need((doc["config_sha256"],doc["attempt_sha256"],doc["ledger_sha256"])==(sha(cfg),sha(at),sha(db)),"config/attempt/ledger drift")
        cfgd=json.loads(cfg.read_bytes());attempt=json.loads(at.read_bytes())
        need(cfgd.get("live_swarm")==[BANK] and cfgd.get("real_whitelist")==[BANK],"registration mismatch")
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro&immutable=1",uri=True)) as c:
            rows=c.execute("SELECT id,proof FROM allocations WHERE active=1").fetchall()
        need(len(rows)==1 and rows[0][0]==doc["owner_id"],"owner mismatch")
        owner=json.loads(rows[0][1])
        need(owner.get("ticker")==BANK and owner.get("id")==doc["owner_id"] and owner.get("account_key")==doc["r6_account_key"],"foreign owner/account")
        need(attempt.get("status")=="complete" and attempt.get("ticker")==BANK and attempt.get("owner_id")==doc["owner_id"] and attempt.get("attempt_id")==doc["attempt_id"] and attempt.get("account_key")==doc["r6_account_key"] and set(attempt.get("fills",{}))=={"LONG","SHORT"},"wrong generated attempt/pair")
        need((doc["config_sha256"],doc["attempt_sha256"],doc["ledger_sha256"])==(sha(cfg),sha(at),sha(db)),"late source drift")
    with FileLock(str(root/"bank_post_pair_review.lock"),timeout=0):
        verify()
        receipt= root/"bank_post_pair_review.json"
        need(not os.path.lexists(receipt),"review consent already consumed; no replay")
        d={"scope":"POST_PAIR_REVIEW_ONLY","document_sha256":hashlib.sha256(canonical(doc)).hexdigest(),"owner_id":doc["owner_id"],"attempt_id":doc["attempt_id"],"subject_account_id":doc["subject_account_id"],"credential_role_id":doc["credential_role_id"],"actual_execution_authorized":False}
        with receipt.open("xb") as f:f.write(canonical(d));f.flush();os.fsync(f.fileno())
        return d
