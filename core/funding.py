"""Reserve-only funding, idempotent settlement and crash-safe close recovery."""
import json
import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

from core.capital import validate_virtual_balance, finite_virtual_balance

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


def json_decimal(value: Decimal):
    """Retain exact monetary values when JSON numbers would discard precision."""
    number = float(value)
    return number if Decimal(str(number)) == value else str(value)

# ── data model ───────────────────────────────────────────────────────────────

@dataclass
class FundingEvent:
    event_id: str
    signed_amount: Decimal   # positive = receipt, negative = payment
    event_time: float        # unix timestamp
    source: str = "scenario"
    source_ref: str = ""
    portfolio_id: str = "default"
    symbol: str = ""
    asset: str = "USDT"
    raw_payload_hash: str = ""
    status: str = "received"  # received | applied | conflict | quarantined
    applied_at: Optional[float] = None
    kind: str = "FUNDING_FEE"

    @property
    def payload_key(self) -> Tuple:
        """Stable payload fingerprint for duplicate detection."""
        return (self.signed_amount, self.event_time, self.source_ref,
                self.portfolio_id, self.symbol)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "signed_amount": json_decimal(self.signed_amount),
            "event_time": self.event_time,
            "source": self.source, "source_ref": self.source_ref,
            "portfolio_id": self.portfolio_id, "symbol": self.symbol,
            "asset": self.asset, "raw_payload_hash": self.raw_payload_hash,
            "status": self.status, "applied_at": self.applied_at,
            "kind": self.kind,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "FundingEvent":
        return cls(
            event_id=d["event_id"],
            signed_amount=Decimal(str(d["signed_amount"])),
            event_time=d["event_time"],
            source=d.get("source", "scenario"),
            source_ref=d.get("source_ref", ""),
            portfolio_id=d.get("portfolio_id", "default"),
            symbol=d.get("symbol", ""),
            asset=d.get("asset", "USDT"),
            raw_payload_hash=d.get("raw_payload_hash", ""),
            status=d.get("status", "received"),
            applied_at=d.get("applied_at"),
            kind=d.get("kind", "FUNDING_FEE"),
        )


@dataclass
class CloseLegState:
    leg: str
    close_event_id: str
    status: str = "pending"     # pending | filled | partial | error | skipped | quarantined
    qty_closed: Decimal = Decimal("0")
    qty_remaining: Decimal = Decimal("0")
    fill_price: Decimal = Decimal("0")
    commission: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    filled_at: Optional[float] = None
    execution_id: Optional[str] = None  # order identity of the close fill, for crash reconciliation
    client_order_id: Optional[str] = None
    submission_state: str = ""
    reconciliation_error: str = ""
    reconciliation_payload: Dict[str, Any] = field(default_factory=dict)
    fee_obligations: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "leg": self.leg,
            "close_event_id": self.close_event_id,
            "status": self.status,
            "qty_closed": float(self.qty_closed),
            "qty_remaining": float(self.qty_remaining),
            "fill_price": float(self.fill_price),
            "commission": float(self.commission),
            "realized_pnl": float(self.realized_pnl),
            "filled_at": self.filled_at,
            "execution_id": self.execution_id,
            "client_order_id": self.client_order_id,
            "submission_state": self.submission_state,
            "reconciliation_error": self.reconciliation_error,
            "reconciliation_payload": self.reconciliation_payload,
            "fee_obligations": self.fee_obligations,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "CloseLegState":
        return cls(
            leg=d["leg"],
            close_event_id=d["close_event_id"],
            status=d.get("status", "pending"),
            qty_closed=Decimal(str(d.get("qty_closed", 0))),
            qty_remaining=Decimal(str(d.get("qty_remaining", 0))),
            fill_price=Decimal(str(d.get("fill_price", 0))),
            commission=Decimal(str(d.get("commission", 0))),
            realized_pnl=Decimal(str(d.get("realized_pnl", 0))),
            filled_at=d.get("filled_at"),
            execution_id=d.get("execution_id"),
            client_order_id=d.get("client_order_id"),
            submission_state=d.get("submission_state", ""),
            reconciliation_error=d.get("reconciliation_error", ""),
            reconciliation_payload=d.get("reconciliation_payload", {}),
            fee_obligations=d.get("fee_obligations", {}),
        )


@dataclass
class FundingHalt:
    active: bool = False
    reason: str = ""
    event_id: str = ""
    halted_at: float = 0.0
    shortfall_amount: Decimal = Decimal("0")
    increases_blocked: bool = False
    close_state: Dict[str, CloseLegState] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "active": self.active,
            "reason": self.reason,
            "event_id": self.event_id,
            "halted_at": self.halted_at,
            "shortfall_amount": float(self.shortfall_amount),
            "increases_blocked": self.increases_blocked,
            "close_state": {k: v.to_dict() for k, v in self.close_state.items()},
        }

    @classmethod
    def from_dict(cls, d: Optional[Dict]) -> "FundingHalt":
        if not d:
            return cls()
        cs = {}
        for k, v in d.get("close_state", {}).items():
            cs[k] = CloseLegState.from_dict(v)
        return cls(
            active=d.get("active", False),
            reason=d.get("reason", ""),
            event_id=d.get("event_id", ""),
            halted_at=d.get("halted_at", 0.0),
            shortfall_amount=Decimal(str(d.get("shortfall_amount", 0))),
            increases_blocked=d.get("increases_blocked", False),
            close_state=cs,
        )


# ── journal ──────────────────────────────────────────────────────────────────

class FundingJournal:
    """Ordered journal of funding events with duplicate/conflict detection."""

    def __init__(self):
        self.events: Dict[str, FundingEvent] = {}
        self._order: List[str] = []

    def __len__(self) -> int:
        return len(self._order)

    def to_list(self) -> List[Dict]:
        return [self.events[eid].to_dict() for eid in self._order]

    @classmethod
    def from_list(cls, data: Optional[List[Dict]], *, config_path=None, state=None) -> "FundingJournal":
        journal = cls()
        journal.archive_context = (config_path, 'real' if (state or {}).get('live_funding') is not None else 'paper',
                                   (state or {}).get('base_ticker'), bool((state or {}).get('funding_journal_archived')),
                                   (state or {}).get('funding_archive_sequence', 0))
        if journal.archive_context[3] and (type(journal.archive_context[4]) is not int or journal.archive_context[4] <= 0):
            raise ValueError('Archived funding checkpoint is missing or invalid')
        if not journal.archive_context[3] and journal.archive_context[4] != 0:
            raise ValueError('Funding archive checkpoint requires its archive marker')
        if not data:
            return journal
        for d in data:
            event = FundingEvent.from_dict(d)
            journal.events[event.event_id] = event
            journal._order.append(event.event_id)
        return journal

    def _payload_match(self, a: FundingEvent, b: FundingEvent) -> bool:
        return (a.signed_amount == b.signed_amount
                and a.event_time == b.event_time
                and a.source_ref == b.source_ref
                and a.portfolio_id == b.portfolio_id
                and a.symbol == b.symbol)

    def receive(self, event: FundingEvent) -> str:
        existing = self.events.get(event.event_id)
        context = getattr(self, 'archive_context', None)
        if context and context[3] and not context[0]:
            raise ValueError('Archived funding requires its ledger context')
        if existing is None and context and context[0] and context[2]:
            from core.funding_store import archived_event
            archived = archived_event(*context[:3], event.event_id, required=context[3], checkpoint=context[4])
            if archived is not None:
                existing = FundingEvent.from_dict(archived)
                if self._payload_match(existing, event):
                    # A newer archive must not acknowledge money absent from a restored bot snapshot.
                    if archived['_archive_sequence'] <= context[4]:
                        return 'duplicate'
                    event = existing
                    existing = None
                else:
                    self.events[event.event_id] = existing
                    self._order.append(event.event_id)
        if existing is not None:
            if existing.status == "applied":
                if self._payload_match(existing, event):
                    return "duplicate"
                existing.status = "conflict"
                logger.error(
                    f"Funding conflict: {event.event_id} — applied payload differs"
                )
                return "conflict"
            if existing.status == "received":
                if self._payload_match(existing, event):
                    return "duplicate"
                existing.status = "conflict"
                logger.error(f"Funding conflict: {event.event_id} — received payload differs")
                return "conflict"
            return existing.status

        event.status = "received"
        self.events[event.event_id] = event
        self._order.append(event.event_id)
        return "new"

    def mark_applied(self, event_id: str) -> None:
        event = self.events.get(event_id)
        if event and event.status == "received":
            event.status = "applied"
            event.applied_at = event.applied_at if event.applied_at is not None else time.time()

    def mark_quarantined(self, event_id: str, reason: str = "late_event") -> None:
        event = self.events.get(event_id)
        if event:
            event.status = "quarantined"
            logger.warning(f"Funding event {event_id} quarantined: {reason}")

    def get_received(self) -> List[FundingEvent]:
        received = [self.events[eid] for eid in self._order if self.events[eid].status == "received"]
        context = getattr(self, 'archive_context', None)
        if context and context[3] and not context[0]:
            raise ValueError('Archived funding requires its ledger context')
        if context and context[0] and context[2]:
            from core.funding_store import archived_event
            for index,event in enumerate(received):
                archived = archived_event(*context[:3], event.event_id, required=context[3], checkpoint=context[4])
                if archived is not None:
                    canonical = FundingEvent.from_dict(archived)
                    if not self._payload_match(canonical,event):
                        event.status = 'conflict'
                        raise ValueError('Received funding conflicts with archived application')
                    canonical.status = 'received'
                    received[index] = self.events[event.event_id] = canonical
        return received

    def latest_applied_time(self) -> float:
        latest = 0.0
        for eid in self._order:
            e = self.events[eid]
            if e.status == "applied" and (e.applied_at or 0) > latest:
                latest = e.applied_at or 0
        return latest


# ── save / reload ────────────────────────────────────────────────────────────

def save_funding_state(journal: FundingJournal, halt: FundingHalt,
                        state: Dict, wallet: Optional[Dict] = None) -> Dict:
    """Persist funding journal + halt into the state dict for atomic JSON save."""
    state["funding_journal"] = journal.to_list()
    state["funding_halt"] = halt.to_dict()
    return state


def load_funding_state(state: Dict, config_path=None) -> Tuple[FundingJournal, FundingHalt]:
    """Restore journal + halt from persisted state dict."""
    journal = FundingJournal.from_list(state.get("funding_journal"), config_path=config_path, state=state)
    halt = FundingHalt.from_dict(state.get("funding_halt"))
    return journal, halt


# ── funding application ──────────────────────────────────────────────────────

def reserve_funding(signed_amount, reserve):
    """Settle only available reserve and expose an unpaid debit as a shortfall."""
    amount, before = map(Decimal, map(str, (signed_amount, reserve)))
    if not amount.is_finite() or not before.is_finite() or before < 0:
        raise ValueError("Funding and nonnegative reserve must be finite")
    settled = max(amount, -before)
    after = before + settled
    shortfall = max(Decimal(0), -(before + amount))
    return {"amount": str(amount), "settled": str(settled),
            "reserve_before": str(before), "reserve_after": str(after),
            "shortfall": str(shortfall)}


def settle_funding_reserve(config_path, mode, symbol, event, *, expected_owner=None, owner_ledger=None):
    """Persist a shared-account settlement once, before committing the bot journal."""
    if mode not in ("paper", "real") or not symbol or not event.event_id:
        raise ValueError("Funding settlement requires mode, symbol and event identity")
    if expected_owner is not None and mode != "real":
        raise ValueError("REAL owner binding requires REAL settlement")
    from core.funding_store import settle
    return settle(config_path, mode, symbol, event,
                  expected_owner=expected_owner, owner_ledger=owner_ledger)


def apply_funding_paper(signed_amount: Decimal, paper_wallet: Dict,
                         strategy_state: Dict, reserve_result=None) -> Dict:
    """Settle funding exclusively outside the worker's trading portfolio."""
    amount = Decimal(str(signed_amount))
    if strategy_state.get('funding_paid', 0) and strategy_state.get('funding_strategy_accounting') != 'external_reserve_only':
        raise ValueError('Legacy funding snapshot requires explicit accounting reconciliation')
    previous = [Decimal(str(strategy_state.get(key, 0))) for key in
                ("funding_paid", "funding_from_reserve", "funding_reserve_shortfall")]
    if not amount.is_finite() or not all(value.is_finite() for value in previous) or previous[2] < 0:
        raise ValueError("Funding counters must be finite and shortfall nonnegative")
    virtual = validate_virtual_balance(strategy_state.get("virt_debt", 0))
    if reserve_result is None:
        key = "cash_reserve_usdt" if strategy_state.get("live_funding") is not None else "paper_account_free_margin"
        reserve_result = reserve_funding(amount, strategy_state.get(key, 0))
        strategy_state[key] = json_decimal(Decimal(reserve_result["reserve_after"]))
    if Decimal(reserve_result["amount"]) != amount:
        raise ValueError("Funding reserve amount mismatch")
    strategy_state['funding_strategy_accounting'] = 'external_reserve_only'
    strategy_state["funding_paid"] = float(Decimal(str(strategy_state.get("funding_paid", 0))) - amount)
    strategy_state["funding_from_reserve"] = float(Decimal(str(strategy_state.get("funding_from_reserve", 0))) - amount)
    strategy_state["funding_reserve_shortfall"] = float(
        Decimal(str(strategy_state.get("funding_reserve_shortfall", 0))) + Decimal(reserve_result["shortfall"]))
    return {**reserve_result, "shortfall": float(strategy_state["funding_reserve_shortfall"]),
            "v_before": float(virtual), "v_after": float(virtual), "cash_change": 0.0}


def apply_funding_backtest(signed_amount: Decimal, state) -> Dict:
    """Debit or credit the external reserve without changing trading buckets."""
    amount = Decimal(str(signed_amount))
    v_before = validate_virtual_balance(state.virt_debt)
    result = reserve_funding(amount, state.account_free_margin)
    state.account_free_margin = Decimal(result["reserve_after"])
    state.funding_paid -= amount
    state.funding_from_reserve -= amount
    state.funding_reserve_shortfall += Decimal(result["shortfall"])
    return {**result, "shortfall": float(state.funding_reserve_shortfall),
            "v_before": float(v_before), "v_after": float(state.virt_debt), "cash_change": 0.0}


def pay_funding_legacy(state, amount: Decimal) -> Decimal:
    """Keep the legacy rate model; settle its expense from the same reserve."""
    amount = Decimal(str(amount))
    apply_funding_backtest(-amount, state)
    return amount


# ── halt + close intents ─────────────────────────────────────────────────────

def commit_funding_halt(
    halt: FundingHalt, event_id: str, shortfall: Decimal,
    strategy_state: Optional[Dict] = None,
) -> FundingHalt:
    halt.active = True
    halt.reason = "funding_shortfall"
    halt.event_id = event_id
    halt.halted_at = time.time()
    halt.shortfall_amount = shortfall
    halt.increases_blocked = True
    halt.close_state = {}
    if strategy_state is not None:
        strategy_state["funding_halt"] = halt.to_dict()
        strategy_state["funding_shortfall"] = float(shortfall)
    return halt


def begin_close_leg(halt: FundingHalt, leg: str, close_event_id: str,
                     qty_total: Decimal = Decimal("0")) -> CloseLegState:
    existing = halt.close_state.get(leg)
    if existing and existing.status in ("filled", "partial"):
        return existing
    intent = CloseLegState(leg=leg, close_event_id=close_event_id,
                            status="pending", qty_remaining=qty_total)
    halt.close_state[leg] = intent
    return intent


def record_close_result(
    halt: FundingHalt, leg: str, status: str, qty: Decimal,
    price: Decimal, commission: Decimal, realized_pnl: Decimal,
    qty_remaining: Decimal = Decimal("0"),
    execution_id: Optional[str] = None,
) -> None:
    cs = halt.close_state.get(leg)
    if cs is None:
        cs = CloseLegState(leg=leg, close_event_id=f"close_{leg}_{int(time.time())}")
        halt.close_state[leg] = cs
    cs.status = status
    cs.qty_closed += qty
    cs.qty_remaining = qty_remaining
    cs.fill_price = price
    cs.commission += commission
    cs.realized_pnl += realized_pnl
    cs.filled_at = time.time()
    if execution_id is not None:
        cs.execution_id = execution_id


def all_legs_closed(halt: FundingHalt) -> bool:
    expected = 2
    if not halt.close_state:
        return False
    if len(halt.close_state) < expected:
        return False
    return all(cs.status == "filled" for cs in halt.close_state.values())


# ── durable save (WAL pattern) ──────────────────────────────────────────────

import os as _os
import json as _json


def atomic_save_json(path: str, data: Dict) -> None:
    """Write data to path atomically via temp+rename."""
    from core.storage import _atomic_save_json
    _atomic_save_json(path, data, default=str)


def save_funding_boundary(strategy_path: str, wallet_path: str,
                           state: Dict, paper_state: Dict,
                           journal: FundingJournal, halt: FundingHalt) -> None:
    """Atomic funding+wallet save via WAL intent.

    Intent contains FULL wallet + strategy snapshots for recovery.
    Writes: intent → strategy state → wallet → clear intent.
    Crash between strategy+wallet: replay intent to restore both.
    """
    state["funding_journal"] = journal.to_list()
    state["funding_halt"] = halt.to_dict()
    if state.get("live_funding") is not None:
        source = state["live_funding"]
        identity = {"symbol": source["symbol"], "snapshot_ms": source["snapshot_ms"]}
        if paper_state.get("live_funding_snapshot", identity) != identity:
            raise ValueError("Funding snapshot pair identity mismatch")
        paper_state["live_funding_snapshot"] = identity
    intent = {
        "strategy_state": dict(state),
        "paper_wallet": dict(paper_state),
        "intent_time": time.time(),
    }
    intent_path = strategy_path + ".funding_intent"
    atomic_save_json(intent_path, intent)
    context = getattr(journal, 'archive_context', None)
    applied = [eid for eid in journal._order if journal.events[eid].status == 'applied']
    if context and context[0] and context[2] and applied:
        from core.funding_store import archive_events
        sequence = archive_events(*context[:3], [journal.events[eid].to_dict() for eid in applied])
        removed = set(applied[:-2])
        journal._order = [eid for eid in journal._order if eid not in removed]
        for eid in removed:
            del journal.events[eid]
        sequence = max(context[4], sequence)
        journal.archive_context = (*context[:3], True, sequence)
        state['funding_journal_archived'] = True
        state['funding_archive_sequence'] = sequence
        state['funding_journal'] = journal.to_list()
    atomic_save_json(strategy_path, state)
    atomic_save_json(wallet_path, paper_state)
    if _os.path.exists(intent_path):
        _os.remove(intent_path)


# Recovery result enum
RECOVERY_ABSENT = "ABSENT"
RECOVERY_RECOVERED = "RECOVERED"
RECOVERY_FAILED = "FAILED"


def recover_funding_boundary(strategy_path: str, wallet_path: str
                              ) -> Tuple[str, Optional[Dict], Optional[Dict]]:
    """Check for uncommitted funding intent.

    Returns (status, recovered_state, recovered_wallet):
      ABSENT   — no intent or quarantined file found.
      RECOVERED — intent applied, files restored, intent cleared.
      FAILED    — intent exists but cannot be resolved; startup MUST block.

    Payload corruption → quarantined as .corrupted (never deleted).
    Write failure → intent kept for retry; still FAILED (unsafe to proceed).
    Existing .corrupted file → FAILED until operator manually resolves it.
    """
    intent_path = strategy_path + ".funding_intent"
    corrupted_path = intent_path + ".corrupted"
    if _os.path.exists(corrupted_path):
        logger.critical(
            f"Unresolved corrupted funding intent at {corrupted_path}. "
            f"Startup blocked until operator resolves."
        )
        return RECOVERY_FAILED, None, None
    if not _os.path.exists(intent_path):
        return RECOVERY_ABSENT, None, None
    # Read payload
    try:
        with open(intent_path, "r", encoding="utf-8") as f:
            intent = _json.load(f)
    except Exception as e:
        logger.critical(f"Funding intent unreadable at {intent_path}: {e}")
        try:
            _os.replace(intent_path, intent_path + ".corrupted")
        except Exception:
            pass
        return RECOVERY_FAILED, None, None

    recovered_state = intent.get("strategy_state")
    recovered_wallet = intent.get("paper_wallet")
    if not recovered_state or not recovered_wallet:
        logger.critical(f"Funding intent missing snapshots at {intent_path}")
        try:
            _os.replace(intent_path, intent_path + ".corrupted")
        except Exception:
            pass
        return RECOVERY_FAILED, None, None

    try:
        finite_virtual_balance(recovered_state.get("virt_debt", 0))
    except (ValueError, AttributeError) as error:
        logger.critical("Funding intent has invalid strategy accounting at %s: %s", intent_path, error)
        return RECOVERY_FAILED, None, None

    # Restore both files
    try:
        logger.warning("Funding recovery: restoring from WAL intent")
        atomic_save_json(strategy_path, recovered_state)
        atomic_save_json(wallet_path, recovered_wallet)
    except Exception as e:
        logger.critical(f"Funding recovery write failed: {e}. Intent kept for retry.")
        return RECOVERY_FAILED, None, None

    _os.remove(intent_path)
    return RECOVERY_RECOVERED, recovered_state, recovered_wallet


def commit_funding_halt_with_intents(
    halt: FundingHalt, event_id: str, shortfall: Decimal,
    long_qty: Decimal = Decimal("0"), short_qty: Decimal = Decimal("0"),
) -> FundingHalt:
    """Commit halt AND auto-register close intents for both legs.

    This ensures recovery always knows which positions to close, even if
    a crash occurs before explicit begin_close_leg calls.
    """
    halt.active = True
    halt.reason = "funding_shortfall"
    halt.event_id = event_id
    halt.halted_at = time.time()
    halt.shortfall_amount = shortfall
    halt.increases_blocked = True
    halt.close_state = {}
    if long_qty > 0:
        begin_close_leg(halt, "BASE_LONG",
                         f"close_{event_id}_LONG", long_qty)
    if short_qty > 0:
        begin_close_leg(halt, "BASE_SHORT",
                         f"close_{event_id}_SHORT", short_qty)
    return halt


# ── close recovery ──────────────────────────────────────────────────────────

def get_pending_close_legs(halt: FundingHalt) -> List[str]:
    """Return legs that need closing (pending/error/skipped/partial).

    Excludes filled (done) and quarantined (terminal — operator must resolve)."""
    return [leg for leg, cs in halt.close_state.items()
            if cs.status not in ("filled", "quarantined")]


# ── compute funding from rates ───────────────────────────────────────────────

def compute_funding_from_rates(
    qty_long: Decimal, qty_short: Decimal,
    mark_price: Decimal, funding_rate: Decimal,
) -> Decimal:
    long_funding = -qty_long * mark_price * funding_rate
    short_funding = qty_short * mark_price * funding_rate
    return long_funding + short_funding


def prepare_live_funding_snapshot(state, wallet, symbol, snapshot_ms, exchange_wallet, positions, allocation=None):
    """Prepare an explicit opening boundary; caller commits it with the existing WAL."""
    from copy import deepcopy

    if (type(snapshot_ms) is not int or snapshot_ms <= 0 or state.get("live_funding")
            or state.get("base_ticker") != symbol or wallet.get("base_ticker") != symbol
            or state.get("initial_build_pending") or state.get("startup_blocked")
            or state.get("funding_journal") or FundingHalt.from_dict(state.get("funding_halt")).active):
        raise ValueError("Opening snapshot requires a clean reconciled funding boundary")
    actual, shadow = Decimal(str(exchange_wallet)), Decimal(str(wallet["balance"]))
    virtual = Decimal(str(state["virt_debt"]))
    allocated = False
    if allocation is not None:
        if not isinstance(allocation, dict):
            raise ValueError('Invalid REAL allocation receipt')
        capital, account, reserve = (Decimal(str(allocation.get(k, 'NaN')))
                                      for k in ('capital', 'account_wallet', 'reserve'))
        allocated = (all(v.is_finite() for v in (capital, account, reserve, actual, shadow))
                     and allocation.get('ticker') == symbol and allocation.get('snapshot_ms') == snapshot_ms
                     and capital == shadow and account == actual and reserve >= 0
                     and actual >= shadow + reserve and Decimal(str(state.get('initial_tpv', shadow))) == shadow)
        if not allocated:
            raise ValueError('Opening REAL allocation does not reconcile')
    if not all(v.is_finite() for v in (actual, shadow, virtual)) or (not allocated and actual != shadow) or virtual < 0:
        raise ValueError("Opening wallet does not reconcile")
    for side in ("LONG", "SHORT"):
        key = f"{symbol}_{side}"
        qty = Decimal(str(wallet["positions"].get(key, 0)))
        real = abs(Decimal(str(positions.get(key, {}).get("qty", 0))))
        if not qty.is_finite() or not real.is_finite() or qty < 0 or qty != real:
            raise ValueError("Opening positions do not reconcile")
    result = deepcopy(state)
    initial = Decimal(str(state.get("initial_tpv", actual)))
    if not initial.is_finite() or initial <= 0 or virtual > shadow:
        raise ValueError("Invalid opening capital or VIRTUAL allocation")
    result["initial_tpv"] = float(initial)
    result["reference_tpv"] = float(initial)
    result["funding_model"] = "signed_actual"
    result["live_funding"] = {"symbol": symbol, "snapshot_ms": snapshot_ms,
        "boundary_ms": snapshot_ms, "opening_wallet": str(actual), "blocked": ""}
    if allocated:
        result['live_funding']['allocation'] = deepcopy(allocation)
    return result


def live_snapshot_pair_error(strategy_path: str, wallet_path: str, ticker: str) -> str:
    """Blocking reason for a launch that expects a live snapshot; '' when usable.

    Reads the raw files: safe_load_json substitutes defaults for a missing or
    corrupt pair, which is exactly the fresh legacy start this gate must refuse.
    """
    problems: List[str] = []
    docs: Dict[str, Dict] = {}
    for label, path in (("strategy", strategy_path), ("wallet", wallet_path)):
        if not _os.path.exists(path):
            problems.append(f"{label} snapshot missing: {path}")
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                doc = _json.load(fh)
        except Exception as exc:
            problems.append(f"{label} snapshot unreadable: {exc}")
            continue
        if not isinstance(doc, dict):
            problems.append(f"{label} snapshot is not a JSON object")
            continue
        docs[label] = doc
    if problems:
        return "; ".join(problems)
    strategy, wallet = docs["strategy"], docs["wallet"]
    if strategy.get("base_ticker") != ticker or wallet.get("base_ticker") != ticker:
        problems.append(
            f"snapshot ticker mismatch (strategy={strategy.get('base_ticker')}, "
            f"wallet={wallet.get('base_ticker')}, expected={ticker})")
    try:
        finite_virtual_balance(strategy.get("virt_debt", 0))
    except ValueError as error:
        problems.append(str(error))
    source = strategy.get("live_funding")
    if (not isinstance(source, dict) or source.get("symbol") != ticker
            or type(source.get("snapshot_ms")) is not int or source.get("snapshot_ms", 0) <= 0):
        problems.append("strategy snapshot has no live funding boundary")
    elif wallet.get("live_funding_snapshot") != {
            "symbol": source.get("symbol"), "snapshot_ms": source.get("snapshot_ms")}:
        problems.append("wallet reciprocal marker missing or mismatched")
    return "; ".join(problems)


async def poll_live_funding(connector, state, symbol, end_ms, config_path=None):
    """Receive a bounded overlap without applying cashflows or advancing on errors."""
    import hashlib
    from copy import deepcopy

    source = state["live_funding"]
    if (source.get("symbol") != symbol or state.get("funding_model") != "signed_actual"
            or type(source.get("snapshot_ms")) is not int
            or type(source.get("boundary_ms")) is not int
            or source["snapshot_ms"] <= 0 or source["boundary_ms"] < source["snapshot_ms"]
            or type(end_ms) is not int or end_ms < source["boundary_ms"]):
        raise ValueError("Invalid live funding boundary")
    if source.get("blocked"):
        raise ValueError("Live funding source requires operator reconciliation")
    rows = await connector.get_funding_income(symbol, source["snapshot_ms"], end_ms)
    journal = FundingJournal.from_list(deepcopy(state.get("funding_journal")), config_path=config_path, state=state)
    for row in rows:
        timestamp = row["time"]
        if timestamp <= source["snapshot_ms"]:
            continue
        event = FundingEvent(event_id=f"binance:FUNDING_FEE:{row['tranId']}",
            signed_amount=Decimal(str(row["income"])), event_time=timestamp / 1000,
            source="binance_income", source_ref=str(row["tranId"]), symbol=symbol,
            raw_payload_hash=hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest())
        status = journal.receive(event)
        if status not in ("new", "duplicate"):
            state["funding_journal"] = journal.to_list()
            raise ValueError("Funding identity conflict or quarantine")
        if status == "new" and timestamp <= source["boundary_ms"]:
            journal.mark_quarantined(event.event_id, "late_event")
            state["funding_journal"] = journal.to_list()
            raise ValueError("Late funding requires snapshot replay")
    state["funding_journal"] = journal.to_list()
    source["boundary_ms"] = end_ms
    return journal
