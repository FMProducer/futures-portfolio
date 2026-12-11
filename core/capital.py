"""Keep external account margin outside trading capital and portfolio shares."""
import copy
import math
from decimal import Decimal, InvalidOperation

# An internal designation below the accounting resolution is not an execution.
MIN_VIRTUAL_DESIGNATION = Decimal("0.00000001")


def funded_virtual_designation(requested, confirmed_cash):
    """Leave one accounting atom uncommitted at the budget boundary.

    The amount reserved for a new transfer is never rounded up. This bounds
    cross-ledger serialization noise without modifying negative CASH or
    treating any unverified amount as spendable.
    """
    approved = min(requested, confirmed_cash - MIN_VIRTUAL_DESIGNATION)
    return approved if approved >= MIN_VIRTUAL_DESIGNATION else Decimal(0)


def finite_virtual_balance(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("VIRTUAL balance must be numeric") from error
    if not amount.is_finite():
        raise ValueError("VIRTUAL balance must be finite and nonnegative")
    return amount


def validate_virtual_balance(value):
    amount = finite_virtual_balance(value)
    if amount < 0:
        raise ValueError("VIRTUAL balance must be finite and nonnegative")
    return amount


def trailing_stop_active(peak, initial_capital, activation_pct):
    return activation_pct == 0 or peak > initial_capital * (1 + activation_pct / 100)


def capital_with_reserve(portfolio, trading_capital):
    reserve = portfolio.get("cash_reserve_usdt", 0)
    try:
        reserve = Decimal(str(reserve)) if type(reserve) in (int, float, str) else Decimal('NaN')
    except InvalidOperation:
        reserve = Decimal('NaN')
    if (not reserve.is_finite() or reserve < 0
            or type(trading_capital) not in (int, float) or not math.isfinite(trading_capital)
            or trading_capital <= 0):
        raise ValueError("Trading capital must be positive and CASH reserve finite and nonnegative")
    targets = copy.deepcopy(portfolio["targets"])
    total = trading_capital
    if not math.isfinite(total):
        raise ValueError("Total capital must be finite")
    if reserve:
        for target in targets.values():
            share = target["share"]
            if type(share) not in (int, float) or not math.isfinite(share) or share < 0:
                raise ValueError("Target shares must be finite and nonnegative")
        if sum(t["share"] for t in portfolio["targets"].values()) > 1 + 1e-12:
            raise ValueError("Trading shares must not exceed one with a CASH reserve")
    return total, targets


def drawdown_threshold(reference, initial_capital, limit_pct):
    """Subtract the fixed initial-capital loss budget from the portfolio equity peak."""
    reference, initial_capital, limit_pct = map(float, (reference, initial_capital, limit_pct))
    if (not all(math.isfinite(v) for v in (reference, initial_capital, limit_pct))
            or initial_capital <= 0 or limit_pct < 0):
        raise ValueError("Drawdown inputs must be finite, capital positive and limit nonnegative")
    return -math.inf if limit_pct >= 100 else reference - initial_capital * limit_pct / 100
