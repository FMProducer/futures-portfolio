"""Persist confirmed fill receipts; addition admission uses the separate CASH budget."""
from decimal import Decimal


def _amount(value):
    out = Decimal(str(value))
    if not out.is_finite():
        raise ValueError("Profit budget amounts must be finite")
    return out


def ledger(book):
    row = book.setdefault("profit_budget", {"balance": "0", "receipts": {}, "blocked": False})
    if (not isinstance(row, dict) or not isinstance(row.get("receipts"), dict)
            or not isinstance(row.get("blocked"), bool)):
        raise ValueError("Invalid persisted profit budget")
    _amount(row["balance"])
    return row


def balance(book):
    return _amount(ledger(book)["balance"])


def available(book):
    return Decimal('0') if ledger(book)["blocked"] else max(Decimal('0'), balance(book))


def charge(book, expense):
    expense = _amount(expense)
    if expense < 0:
        raise ValueError("Profit budget expense must be nonnegative")
    ledger(book)["balance"] = str(balance(book) - expense)


_PAYLOAD_FIELDS = ("type", "symbol", "side", "qty", "price", "commission",
                   "trade_pnl", "reduce_only", "diff_usdt")


def _payload(fill, leverage, initial_build):
    payload = {key: str(fill.get(key)) for key in _PAYLOAD_FIELDS}
    payload.update(leverage=str(leverage), initial_build=str(initial_build))
    return payload


def _fill_change(fill, leverage, initial_build, virtual):
    if virtual:
        expense = max(Decimal('0'), _amount(fill["diff_usdt"])) if not initial_build else Decimal('0')
        return -expense
    qty, price, fee, pnl, lev = map(_amount, (
        fill["qty"], fill["price"], fill["commission"], fill["trade_pnl"], leverage))
    if qty <= 0 or price <= 0 or fee < 0 or lev <= 0:
        raise ValueError("Invalid confirmed profit-budget fill")
    if fill.get("reduce_only"):
        return pnl - fee
    expense = qty * price / lev + fee if not initial_build else Decimal('0')
    return -expense if not initial_build else -fee


def _record_separate_fills(book, fill, leverage, initial_build, require_confirmed, identity):
    if fill.get("fills_separately_confirmed") is not True:
        raise ValueError("Separate fills require confirmed separate accounting")
    if fill.get("type") == "VIRTUAL_ORDER":
        raise ValueError("Separate fills require exchange execution")
    fills = fill.get("fills")
    if not isinstance(fills, list) or not fills:
        raise ValueError("Invalid separate fills")
    base = str(fill.get("symbol", "")).split("_")[0]
    prefix = f"binance:{base}:"
    if not base or not str(identity).startswith(prefix):
        raise ValueError("Separate fill identity requires exchange order identity")
    leg_identities = []
    leg_fills = []
    limit_identities = []
    for leg in fills:
        if not isinstance(leg, dict):
            raise ValueError("Invalid separate fill")
        order_id = leg.get("order_id")
        order_type = leg.get("order_type")
        if order_id is None or str(order_id).strip() == "" or order_type not in ("LIMIT_MAKER", "MARKET"):
            raise ValueError("Invalid separate fill identity")
        leg_identity = prefix + str(order_id)
        if leg_identity in leg_identities:
            raise ValueError("Duplicate separate fill identity requires reconciliation")
        if order_type == "LIMIT_MAKER":
            limit_identities.append(leg_identity)
        try:
            qty = _amount(leg.get("executed_qty"))
            price = _amount(leg.get("avg_price"))
            commission = _amount(leg.get("commission"))
            pnl = _amount(leg.get("realized_pnl"))
        except (KeyError, ValueError, TypeError, ArithmeticError):
            raise ValueError("Invalid separate fill accounting")
        if qty <= 0 or price <= 0 or commission < 0:
            raise ValueError("Invalid separate fill accounting")
        leg_fills.append({
            "status": fill.get("status"),
            "execution_id": leg_identity,
            "execution_pending": bool(fill.get("execution_pending"))
                                 or bool(leg.get("execution_pending")),
            "financials_confirmed": (fill.get("financials_confirmed") is True
                                     and leg.get("financials_confirmed") is True),
            "type": fill.get("type"),
            "symbol": fill.get("symbol"),
            "side": fill.get("side"),
            "qty": qty,
            "price": price,
            "commission": commission,
            "trade_pnl": pnl,
            "reduce_only": fill.get("reduce_only"),
            "diff_usdt": fill.get("diff_usdt"),
        })
        leg_identities.append(leg_identity)
    if limit_identities and (len(limit_identities) != 1 or limit_identities[0] != str(identity)):
        raise ValueError("Separate fill identity conflicts with execution identity")
    if (sum(item["qty"] for item in leg_fills) != _amount(fill.get("qty", 0))
            or sum(item["commission"] for item in leg_fills) != _amount(fill.get("commission", 0))
            or sum(item["trade_pnl"] for item in leg_fills) != _amount(fill.get("trade_pnl", 0))):
        raise ValueError("Separate fill totals do not match aggregate fill")
    total_change = _fill_change(fill, leverage, initial_build, False)
    leg_changes = {leg_identity: _fill_change(leg_fill, leverage, initial_build, False)
                   for leg_identity, leg_fill in zip(leg_identities, leg_fills)}
    if sum(leg_changes.values()) != total_change:
        raise ValueError("Separate fill accounting does not match aggregate totals")

    row = ledger(book)
    if str(identity) not in leg_identities and row["receipts"].get(identity) is not None:
        raise ValueError("Changed confirmed fill requires profit-budget reconciliation")
    new_receipts = {}
    pending_receipt = False
    for leg_identity, leg_fill in zip(leg_identities, leg_fills):
        payload = _payload(leg_fill, leverage, initial_build)
        old = row["receipts"].get(leg_identity)
        if old is not None:
            if old != payload:
                raise ValueError("Changed confirmed fill requires profit-budget reconciliation")
            continue
        new_receipts[leg_identity] = payload
        if (leg_fill["execution_pending"]
                or (require_confirmed and leg_fill["financials_confirmed"] is not True)):
            pending_receipt = True
    if not new_receipts:
        return False
    if pending_receipt:
        row["blocked"] = True
        row["reason"] = "unconfirmed_execution_financials"
        for leg_identity, payload in new_receipts.items():
            row["receipts"][leg_identity] = payload
        return True
    applied_change = sum(leg_changes[leg_identity] for leg_identity in new_receipts)
    row["balance"] = str(balance(book) + applied_change)
    for leg_identity, payload in new_receipts.items():
        row["receipts"][leg_identity] = payload
    return True


def record_fill(book, fill, leverage=1, initial_build=False, require_confirmed=False):
    if fill.get("status") not in ("SUCCESS", "SUCCESS_LIMIT", "SUCCESS_FALLBACK"):
        return False
    virtual = fill.get("type") == "VIRTUAL_ORDER"
    if not virtual and _amount(fill.get("qty", 0)) <= 0:
        return False
    identity = fill.get("execution_id")
    if not identity:
        raise ValueError("Confirmed profit-budget fill has no execution identity")
    if "fills" in fill:
        return _record_separate_fills(book, fill, leverage, initial_build,
                                      require_confirmed, identity)
    payload = _payload(fill, leverage, initial_build)
    row = ledger(book)
    old = row["receipts"].get(identity)
    if old is not None:
        if old != payload:
            raise ValueError("Changed confirmed fill requires profit-budget reconciliation")
        return False
    if fill.get("execution_pending") or (require_confirmed and not virtual and fill.get("financials_confirmed") is not True):
        row["blocked"] = True
        row["reason"] = "unconfirmed_execution_financials"
        row["receipts"][identity] = payload
        return True
    change = _fill_change(fill, leverage, initial_build, virtual)
    row["balance"] = str(balance(book) + change)
    row["receipts"][identity] = payload
    return True
