"""Local one-symbol exchange for the REAL simulation harness; never does I/O to an exchange."""

from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_DOWN
import json
import os
from pathlib import Path
from threading import RLock
import time
from tempfile import NamedTemporaryFile

_ZERO = Decimal(0)
_OPEN = {"NEW", "PARTIALLY_FILLED"}
_FAULTS = {"ack_timeout", "partial", "reject", "status_timeout"}


def _decimal(value):
    try:
        n = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("invalid decimal") from exc
    if not n.is_finite() or n < 0:
        raise ValueError("nonfinite or negative decimal")
    return n


class SimExchange:
    """A deliberately small exchange double, not a liquidity or margin simulator."""

    api_key = "LOCAL_SIMULATION_ONLY"
    client = True
    testnet = False

    def __init__(self, symbol, state_path, *, starting_cash="1000", commission_rate="0.0004",
                 clock=time.time, step_size=".001", tick_size=".001", max_quote_age_seconds=30):
        self.symbol = symbol
        self.path = Path(state_path)
        self.clock = clock
        self.step = _decimal(step_size)
        self.tick = _decimal(tick_size)
        self.max_quote_age = float(_decimal(max_quote_age_seconds))
        if not self.step or not self.tick or not self.max_quote_age:
            raise ValueError("invalid symbol increment or quote age")
        self.lock = RLock()
        self.quote = None
        self.futures_client = self
        rate = str(_decimal(commission_rate))
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state["symbol"] != symbol or self.state["fee_rate"] != rate:
                raise ValueError("simulation wallet identity differs")
        else:
            self.state = {
                "symbol": symbol, "fee_rate": rate, "wallet": str(_decimal(starting_cash)),
                "orders": {}, "trades": {}, "positions": {
                    leg: {"qty": "0", "entry_price": "0"} for leg in ("LONG", "SHORT")
                },
                "ledger": [], "faults": [], "stopped": False, "leverage": 3,
            }

    def _save(self):
        with NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent,
                                prefix=".sim-exchange-", delete=False) as file:
            pending = Path(file.name)
            try:
                json.dump(self.state, file, allow_nan=False)
                file.flush()
                os.fsync(file.fileno())
            except BaseException:
                file.close()
                pending.unlink(missing_ok=True)
                self.state["stopped"] = True
                raise
        try:
            pending.replace(self.path)
        except OSError:
            self.state["stopped"] = True
            pending.unlink(missing_ok=True)
            raise

    def _event(self, kind, **data):
        self.state["ledger"].append({"kind": kind, "at": self.clock(), **data})
        self._save()

    def set_quote(self, bid, ask):
        bid, ask = _decimal(bid), _decimal(ask)
        if not bid or ask < bid:
            raise ValueError("invalid bid/ask")
        with self.lock:
            self.quote = bid, ask, self.clock()

    def clear_quote(self):
        with self.lock:
            self.quote = None

    def _quote(self):
        if self.quote is None:
            raise RuntimeError("no usable public quote")
        age = self.clock() - self.quote[2]
        if not 0 <= age <= self.max_quote_age:
            raise RuntimeError("stale public quote")
        return self.quote

    def _symbol(self, symbol):
        if symbol != self.symbol:
            raise ValueError("only one symbol is permitted")

    def snapshot(self):
        with self.lock:
            return deepcopy(self.state)

    def arm_fault(self, fault):
        if fault not in _FAULTS:
            raise ValueError("unknown simulation fault")
        with self.lock:
            self.state["faults"].append(fault)
            self._event("fault_armed", fault=fault)

    def _fault(self, allowed):
        faults = self.state["faults"]
        if faults and faults[0] in allowed:
            return faults.pop(0)
        return None

    def stop(self):
        with self.lock:
            self.state["stopped"] = True
            self._event("stopped")

    @staticmethod
    def _increasing(side, leg):
        return (side, leg) in {("BUY", "LONG"), ("SELL", "SHORT")}

    def futures_create_order(self, *, symbol, side, type, quantity, positionSide,
                             price=None, timeInForce=None, newClientOrderId=None,
                             newOrderRespType=None):
        self._symbol(symbol)
        qty = _decimal(quantity)
        if side not in {"BUY", "SELL"} or positionSide not in {"LONG", "SHORT"} or not qty:
            raise ValueError("invalid hedge order")
        if type not in {"MARKET", "LIMIT", "LIMIT_MAKER"}:
            raise ValueError("unsupported order type")
        with self.lock:
            orders = self.state["orders"]
            oid = len(orders) + 1
            cid = newClientOrderId or f"sim-{oid}"
            if self.state["stopped"]:
                self._event("submission_blocked", client_id=cid)
                raise RuntimeError("simulation emergency stop")
            if cid in orders:
                self._event("duplicate_submission", client_id=cid)
                raise ValueError("duplicate client order ID")
            bid, ask, _ = self._quote()
            execution_price = ask if side == "BUY" else bid
            limit = _decimal(price) if type != "MARKET" else None
            crossing = type == "MARKET" or (execution_price <= limit if side == "BUY" else execution_price >= limit)
            if type == "LIMIT_MAKER" and crossing:
                raise ValueError("maker would take liquidity")
            position = self.state["positions"][positionSide]
            if not self._increasing(side, positionSide) and qty > Decimal(position["qty"]):
                raise ValueError("order would reverse simulated hedge leg")

            supported_faults = {"ack_timeout", "reject", "partial"} if crossing else {"ack_timeout", "reject"}
            fault = self._fault(supported_faults)
            if fault == "partial":
                partial = (qty / (self.step * 2)).to_integral_value(rounding=ROUND_DOWN) * self.step
                if not partial:
                    self._event("submission_rejected", client_id=cid, reason="partial_below_lot")
                    raise ValueError("partial fill would be below one lot")
            if fault == "reject":
                self._event("submission_rejected", client_id=cid)
                raise ValueError("simulated exchange rejection")
            order = {
                "symbol": symbol, "orderId": oid, "clientOrderId": cid, "side": side,
                "positionSide": positionSide, "origQty": str(qty), "executedQty": "0",
                "avgPrice": "0", "type": type, "status": "NEW",
            }
            orders[cid] = order
            self.state["trades"][cid] = {}
            self._event("accepted", client_id=cid)
            if crossing:
                self.apply_fill(cid, f"{cid}:initial", partial if fault == "partial" else qty, execution_price)
            if timeInForce == "IOC" and order["status"] in _OPEN:
                order["status"] = "EXPIRED"
                self._event("expired", client_id=cid)
            if fault == "ack_timeout":
                self._event("accepted_without_ack", client_id=cid)
                raise TimeoutError("simulated lost acknowledgement after order acceptance")
            return deepcopy(order)

    def apply_fill(self, cid, event_id, quantity, price):
        """Apply a scripted exchange fill at most once, including across restart."""
        qty, price = _decimal(quantity), _decimal(price)
        if not qty or not price:
            raise ValueError("zero fill quantity or price")
        with self.lock:
            order = self.state["orders"][cid]
            trades = self.state["trades"][cid]
            if event_id in trades:
                trade = trades[event_id]
                if (qty, price) != (Decimal(trade["qty"]), Decimal(trade["price"])):
                    raise ValueError("conflicting duplicate fill")
                return False
            filled, total = Decimal(order["executedQty"]), Decimal(order["origQty"])
            if order["status"] not in _OPEN or qty > total - filled:
                raise ValueError("fill exceeds open remainder")
            leg = order["positionSide"]
            position = self.state["positions"][leg]
            held, entry = Decimal(position["qty"]), Decimal(position["entry_price"])
            if self._increasing(order["side"], leg):
                held, entry, pnl = held + qty, (held * entry + qty * price) / (held + qty), _ZERO
            else:
                if qty > held:
                    raise ValueError("fill exceeds current position")
                direction = 1 if leg == "LONG" else -1
                held, pnl = held - qty, direction * qty * (price - entry)
                if not held:
                    entry = _ZERO
            fee = qty * price * Decimal(self.state["fee_rate"])
            average = (Decimal(order["avgPrice"]) * filled + qty * price) / (filled + qty)
            order.update(executedQty=str(filled + qty), avgPrice=str(average),
                         status="FILLED" if filled + qty == total else "PARTIALLY_FILLED")
            trades[event_id] = {"id": event_id, "orderId": order["orderId"], "qty": str(qty),
                                "price": str(price), "commissionAsset": "USDT",
                                "commission": str(fee), "realizedPnl": str(pnl)}
            position.update(qty=str(held), entry_price=str(entry))
            self.state["wallet"] = str(Decimal(self.state["wallet"]) + pnl - fee)
            self._event("fill", client_id=cid, fill_id=event_id)
            return True

    def _find(self, order_id):
        for order in self.state["orders"].values():
            if order["orderId"] == order_id:
                return order
        raise KeyError(f"unknown simulated order: {order_id}")

    def _status(self, order):
        if self._fault({"status_timeout"}):
            self._event("status_unavailable", client_id=order["clientOrderId"])
            raise TimeoutError("simulated order status unavailable")
        return deepcopy(order)

    async def get_order_status(self, symbol, order_id):
        self._symbol(symbol)
        with self.lock:
            return self._status(self._find(order_id))

    async def get_order_by_client_id(self, symbol, client_order_id):
        self._symbol(symbol)
        with self.lock:
            return self._status(self.state["orders"][client_order_id])

    async def get_order_trades(self, symbol, order_id):
        self._symbol(symbol)
        with self.lock:
            cid = self._find(order_id)["clientOrderId"]
            return deepcopy(list(self.state["trades"][cid].values()))

    async def get_open_orders(self, symbol=None):
        self._symbol(symbol or self.symbol)
        with self.lock:
            return deepcopy([o for o in self.state["orders"].values() if o["status"] in _OPEN])

    async def cancel_order(self, symbol, order_id):
        self._symbol(symbol)
        with self.lock:
            order = self._find(order_id)
            if order["status"] in _OPEN:
                order["status"] = "CANCELED"
                self._event("cancelled", client_id=order["clientOrderId"])
            return deepcopy(order)

    async def place_ioc_order(self, symbol, side, qty, price, position_side, client_order_id):
        return self.futures_create_order(symbol=symbol, side=side, type="LIMIT", quantity=qty,
                                         positionSide=position_side, price=price, timeInForce="IOC",
                                         newClientOrderId=client_order_id)

    async def place_limit_maker_order(self, symbol, side, qty, price, position_side="BOTH", reduce_only=False):
        return self.futures_create_order(symbol=symbol, side=side, type="LIMIT_MAKER", quantity=qty,
                                         positionSide=position_side, price=price)

    async def get_order_book(self, symbol, limit=5):
        self._symbol(symbol)
        with self.lock:
            bid, ask, at = self._quote()
            return {"bids": [[str(bid), "10000000"]], "asks": [[str(ask), "10000000"]], "_fetched_at": at}

    async def get_futures_prices(self, tickers):
        for ticker in tickers:
            self._symbol(ticker)
        with self.lock:
            bid, ask, _ = self._quote()
            return {self.symbol: float((bid + ask) / 2)}

    get_mark_prices = get_futures_prices

    async def get_positions(self, symbol=None):
        self._symbol(symbol or self.symbol)
        with self.lock:
            return {
                f"{self.symbol}_{leg}": {"qty": float(v["qty"]) * (1 if leg == "LONG" else -1),
                                         "entry_price": float(v["entry_price"])}
                for leg, v in self.state["positions"].items() if Decimal(v["qty"])
            }

    get_position_risk = get_positions

    async def get_usdt_account(self):
        with self.lock:
            wallet = Decimal(self.state["wallet"])
            margin = sum(Decimal(p["qty"]) * Decimal(p["entry_price"]) for p in self.state["positions"].values())
            return {"wallet": str(wallet), "available": str(wallet - margin / self.state["leverage"])}

    async def get_free_balance(self):
        return float((await self.get_usdt_account())["wallet"])

    async def get_margin_ratio(self, symbol=None):
        self._symbol(symbol or self.symbol)
        account = await self.get_usdt_account()
        return {"margin_ratio": 1000, "total_wallet_balance": float(account["wallet"])}

    async def get_funding_income(self, symbol, start_ms, end_ms):
        self._symbol(symbol)
        return []

    async def get_exchange_info(self):
        return {"symbols": [{"symbol": self.symbol, "status": "TRADING",
                             "quoteAsset": "USDT", "marginAsset": "USDT",
                             "orderTypes": ["MARKET", "LIMIT"], "timeInForce": ["IOC"], "filters": [
            {"filterType": "LOT_SIZE", "stepSize": str(self.step)},
            {"filterType": "PRICE_FILTER", "tickSize": str(self.tick)},
            {"filterType": "MIN_NOTIONAL", "notional": "5"},
        ]}]}

    async def get_hedge_mode(self):
        return True

    async def set_leverage(self, symbol, leverage):
        self._symbol(symbol)
        if not isinstance(leverage, int) or leverage <= 0:
            raise ValueError("invalid simulated leverage")
        with self.lock:
            self.state["leverage"] = leverage
            self._event("leverage_set", leverage=leverage)

    async def set_margin_type(self, symbol, margin_type):
        self._symbol(symbol)

    async def ioc_commission_bound(self, symbol):
        self._symbol(symbol)
        return self.state["fee_rate"]

    async def place_fee_bounded_ioc_order(self, symbol, side, qty, price, leg, client_id, fee):
        if _decimal(fee) < Decimal(await self.ioc_commission_bound(symbol)):
            raise ValueError("simulated commission exceeds IOC bound")
        return await self.place_ioc_order(symbol, side, qty, price, leg, client_id)

    async def get_commission_rates(self, symbol):
        self._symbol(symbol)
        return {"takerCommissionRate": self.state["fee_rate"]}
