"""Deterministic PAPER closing receipts; no exchange calls."""

from copy import deepcopy
from decimal import Decimal
import logging

from core.funding import json_decimal, reserve_funding
from core.storage import update_json_sync


def close_wallet(wallet, ticker, price, event_id, fee_rate, slippage_rate=0):
    price, rate, slippage = map(lambda value: Decimal(str(value)), (price, fee_rate, slippage_rate))
    if (not price.is_finite() or price <= 0 or not rate.is_finite() or rate < 0
            or not slippage.is_finite() or not 0 <= slippage < 1):
        raise ValueError("Invalid PAPER close price or fee")
    result = deepcopy(wallet)
    balance = Decimal(str(result["balance"]))
    if not balance.is_finite():
        raise ValueError("Invalid PAPER wallet")
    receipts = result.setdefault("share_fill_receipts", {})
    for leg in ("LONG", "SHORT"):
        symbol = f"{ticker}_{leg}"
        qty = Decimal(str(result.get("positions", {}).get(symbol, 0)))
        if not qty.is_finite() or qty < 0:
            raise ValueError("Invalid PAPER hedge quantity")
        if not qty:
            continue
        key = f"paper-close:{event_id}:{leg}"
        if key in receipts:
            raise ValueError("Close receipt exists but position is still open")
        entry = Decimal(str(result.get(f"{leg.lower()}_entry_price", 0)))
        if not entry.is_finite() or entry <= 0:
            raise ValueError("PAPER close requires a positive entry")
        fill_price = price * (1 - slippage if leg == "LONG" else 1 + slippage)
        pnl = qty * (fill_price - entry) * (1 if leg == "LONG" else -1)
        fee = qty * fill_price * rate
        balance = balance + pnl - fee
        receipts[key] = {"symbol": symbol, "type": leg,
                         "side": "SELL" if leg == "LONG" else "BUY",
                         "qty": str(qty), "price": str(fill_price), "commission": str(fee),
                         "trade_pnl": str(pnl), "reduce_only": "True", "event_id": event_id}
        result["positions"][symbol] = 0.0
        result[f"{leg.lower()}_entry_price"] = 0.0
        result[f"{leg.lower()}_liquidation_price"] = 0.0
    result["balance"] = float(balance)
    result["last_price"] = float(price)
    return result


def book_unsettled_cash_loss(wallet, state, ticker, targets, raw_balance):
    """Keep booked losses visible while the wallet awaits reconciliation or terminal settlement."""
    virtual = Decimal(str(state.get("virt_debt", 0)))
    margin = sum(
        Decimal(str(wallet["positions"].get(f"{ticker}_{side}", 0)))
        * Decimal(str(wallet.get(f"{side.lower()}_entry_price", 0)))
        / Decimal(str(targets[f"BASE_{side}"]["leverage"]))
        for side in ("LONG", "SHORT")
    )
    gap = virtual + margin - raw_balance
    if gap > 0:
        wallet["unsettled_cash_loss"] = str(gap)
        wallet["balance"] = json_decimal(virtual + margin)
    else:
        wallet.pop("unsettled_cash_loss", None)
        wallet["balance"] = json_decimal(raw_balance)


def settled_wallet_balance(wallet):
    return Decimal(str(wallet["balance"])) - Decimal(wallet.get("unsettled_cash_loss", "0"))


def settle_terminal_loss(wallet, state, config_path, event, mode="paper", confirmed_available=None):
    """Classify a confirmed flat close once; unpaid loss remains an explicit liability."""
    virtual = Decimal(str(state.get("virt_debt", 0)))
    raw = settled_wallet_balance(wallet)
    if wallet.get("emergency_loss") or raw >= virtual:
        return
    deficit = virtual - raw
    key = "paper_account_free_margin" if mode == "paper" else "cash_reserve_usdt"
    identity = f"{mode}:{state.get('base_ticker')}:{event}"

    def debit(config):
        receipts = config.setdefault("emergency_margin_receipts", {})
        if identity in receipts:
            receipt = receipts[identity]
            if Decimal(receipt["amount"]) != -deficit:
                raise ValueError("Emergency margin receipt does not match confirmed loss")
            return receipt
        portfolio = config["portfolios"][0]
        available = Decimal(str(portfolio.get(key, 0)))
        if mode == "real":
            available = min(available, confirmed_available)
        receipt = reserve_funding(-deficit, available)
        portfolio[key] = json_decimal(Decimal(str(portfolio.get(key, 0))) + Decimal(receipt["settled"]))
        receipts[identity] = receipt
        return receipt

    try:
        if config_path is None or (mode == "real" and confirmed_available is None):
            raise ValueError("Free margin could not be verified")
        receipt = update_json_sync(config_path, debit)
    except Exception as error:
        logging.getLogger(__name__).error("Emergency loss %s requires reserve reconciliation: %s", identity, error)
        receipt = reserve_funding(-deficit, 0)
    wallet["balance"] = json_decimal(virtual)
    wallet.pop("unsettled_cash_loss", None)
    wallet["emergency_loss"] = {"covered": str(-Decimal(receipt["settled"])),
                                "uncovered": receipt["shortfall"], "event": event}
    if Decimal(receipt["shortfall"]):
        state.update(startup_blocked=True, startup_block_reason="Uncovered emergency closing loss")


def terminal_equity(wallet, state):
    liability = Decimal(wallet.get("emergency_loss", {}).get("uncovered", "0"))
    return settled_wallet_balance(wallet) + Decimal(str(state.get("siphoning_reserve", 0))) - liability
