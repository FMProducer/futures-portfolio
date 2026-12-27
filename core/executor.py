"""Исполнение ордеров на Binance Futures (Hedge Mode)."""
import logging
import asyncio
import json
import time
from copy import deepcopy
from uuid import uuid4
from typing import Dict, Optional, Tuple, Any, List, TYPE_CHECKING
from decimal import Decimal, ROUND_HALF_EVEN, getcontext, InvalidOperation

if TYPE_CHECKING:
    from core.connector import BinanceConnector

from core.capital import funded_virtual_designation, validate_virtual_balance
from core.calculator import book_vwap
from core.funding import json_decimal
from core import profit_budget

logger = logging.getLogger(__name__)

REAL_BOUNDED_IOC_METHODS = (
    "ioc_commission_bound", "place_fee_bounded_ioc_order", "place_ioc_order",
    "short_ioc_price_cap", "place_price_and_fee_bounded_short_ioc",
)


def require_bounded_real_execution(connector, ticker, config=None):
    """Fail closed before any REAL registration, allocation, WAL or worker process start."""
    missing = [name for name in REAL_BOUNDED_IOC_METHODS
               if not callable(getattr(type(connector), name, None))]
    if missing:
        raise ValueError(
            "REAL launch refused before registration/allocation/process start: "
            "unconfirmed SHORT execution price cap or commission upper bound; "
            "missing adapter capabilities: " + ", ".join(missing))
    targets_ok = False
    try:
        portfolios = (config or {}).get("portfolios")
        if isinstance(portfolios, list) and portfolios and isinstance(portfolios[0], dict):
            targets = portfolios[0].get("targets")
            targets_ok = isinstance(targets, dict) and all(
                isinstance(targets.get(key), dict)
                and float(targets[key].get("share", 0) or 0) > 0
                for key in ("BASE_LONG", "BASE_SHORT"))
    except (TypeError, ValueError):
        targets_ok = False
    if not targets_ok:
        raise ValueError(
            "REAL launch refused before registration/allocation/process start: "
            "initial LONG+SHORT pair targets are required")
    return True

# Set decimal precision and rounding mode globally for financial calculations
getcontext().prec = 28
getcontext().rounding = ROUND_HALF_EVEN

PAPER_COMMISSION_RATE = Decimal('0.0004')
PAPER_SLIPPAGE_RATE = Decimal('0.0005')


def financials_confirmed(trades, executed_qty):
    try:
        return bool(trades) and sum(Decimal(str(t['qty'])) for t in trades) == executed_qty and all(
            t.get('commissionAsset') == 'USDT' and Decimal(str(t['commission'])).is_finite()
            and Decimal(str(t['commission'])) >= 0 and Decimal(str(t['realizedPnl'])).is_finite()
            for t in trades)
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return False

def validate_limit_terminal_status(status, *, order_id, symbol, side, position_side,
                                   qty, previous_filled=Decimal('0')):
    if not isinstance(status, dict):
        return None, "status is not an object"
    status_name = status.get("status")
    if status_name not in {"FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH"}:
        return None, f"non-terminal or unknown status {status_name!r}"
    if (order_id is None or status.get("orderId") is None
            or str(status.get("orderId")) != str(order_id)):
        return None, "orderId missing or mismatched"
    if status.get("symbol") != symbol:
        return None, "symbol missing or mismatched"
    if "side" in status and status.get("side") != side:
        return None, "side mismatched"
    if "positionSide" in status:
        if position_side in ("LONG", "SHORT") and status.get("positionSide") != position_side:
            return None, "positionSide mismatched"
        if position_side == "BOTH" and status.get("positionSide") not in (None, "BOTH"):
            return None, "positionSide mismatched"
    if "type" in status and status.get("type") not in ("LIMIT_MAKER", "LIMIT"):
        return None, "type mismatched"
    if ("executedQty" not in status or status.get("executedQty") is None
            or str(status.get("executedQty")).strip() == ""):
        return None, "executedQty missing"
    try:
        executed = Decimal(str(status["executedQty"]))
        raw_avg = status.get("avgPrice")
        avg = Decimal(str(raw_avg if raw_avg not in (None, "") else "0"))
    except (InvalidOperation, TypeError, ValueError):
        return None, "executedQty or avgPrice invalid"
    if not executed.is_finite() or executed < 0 or executed > qty:
        return None, "executedQty out of range"
    if executed < previous_filled:
        return None, "executedQty decreased below previously observed fill"
    if executed > 0:
        if not avg.is_finite() or avg <= 0:
            return None, "avgPrice missing or invalid for executed quantity"
    elif not avg.is_finite() or avg < 0:
        return None, "avgPrice invalid"
    if status_name == "FILLED" and executed != qty:
        return None, "FILLED status requires full executedQty"
    return {"status": status_name, "executed_qty": executed, "avg_price": avg}, None


def validate_limit_poll_status(status, *, order_id, symbol, side, position_side, qty):
    if not isinstance(status, dict):
        return None, "status is not an object"
    status_name = status.get("status")
    if status_name not in {
            "NEW", "PARTIALLY_FILLED", "FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH"}:
        return None, f"invalid status {status_name!r}"
    if (order_id is None or status.get("orderId") is None
            or str(status.get("orderId")) != str(order_id)):
        return None, "orderId missing or mismatched"
    if status.get("symbol") != symbol:
        return None, "symbol missing or mismatched"
    if "side" in status and status.get("side") != side:
        return None, "side mismatched"
    if "positionSide" in status:
        if position_side in ("LONG", "SHORT") and status.get("positionSide") != position_side:
            return None, "positionSide mismatched"
        if position_side == "BOTH" and status.get("positionSide") not in (None, "BOTH"):
            return None, "positionSide mismatched"
    if "type" in status and status.get("type") not in ("LIMIT_MAKER", "LIMIT"):
        return None, "type mismatched"
    if ("executedQty" not in status or status.get("executedQty") is None
            or str(status.get("executedQty")).strip() == ""):
        return None, "executedQty missing"
    try:
        executed = Decimal(str(status["executedQty"]))
        raw_avg = status.get("avgPrice")
        avg = Decimal(str(raw_avg if raw_avg not in (None, "") else "0"))
    except (InvalidOperation, TypeError, ValueError):
        return None, "executedQty or avgPrice invalid"
    if not executed.is_finite() or executed < 0 or executed > qty:
        return None, "executedQty out of range"
    if executed > 0:
        if not avg.is_finite() or avg <= 0:
            return None, "avgPrice missing or invalid for executed quantity"
    elif not avg.is_finite() or avg < 0:
        return None, "avgPrice invalid"
    if status_name == "FILLED" and executed != qty:
        return None, "FILLED status requires full executedQty"
    return {"status": status_name, "executed_qty": executed, "avg_price": avg}, None


def validate_market_poll_status(status, *, order_id, symbol, side, position_side, qty):
    if not isinstance(status, dict):
        return None, "status is not an object"
    if (order_id is None or status.get("orderId") is None
            or str(status.get("orderId")) != str(order_id)):
        return None, "orderId missing or mismatched"
    if status.get("symbol") != symbol:
        return None, "symbol missing or mismatched"
    if status.get("status") not in {
            "NEW", "PARTIALLY_FILLED", "FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH"}:
        return None, "status missing or invalid"
    if "side" in status and status.get("side") != side:
        return None, "side mismatched"
    if "positionSide" in status and position_side in ("LONG", "SHORT"):
        if status.get("positionSide") != position_side:
            return None, "positionSide mismatched"
    if ("executedQty" not in status or status.get("executedQty") is None
            or str(status.get("executedQty")).strip() == ""):
        return None, "executedQty missing"
    try:
        executed = Decimal(str(status["executedQty"]))
    except (InvalidOperation, TypeError, ValueError):
        return None, "executedQty invalid"
    if not executed.is_finite() or executed < 0 or executed > qty:
        return None, "executedQty out of range"
    avg = None
    if "avgPrice" in status:
        raw_avg = status.get("avgPrice")
        if raw_avg is None or (isinstance(raw_avg, str) and not raw_avg.strip()):
            return None, "avgPrice present but invalid"
        try:
            avg = Decimal(str(raw_avg))
        except (InvalidOperation, TypeError, ValueError):
            return None, "avgPrice present but invalid"
        if not avg.is_finite() or avg < 0:
            return None, "avgPrice present but invalid"
        if executed > 0 and avg <= 0:
            return None, "avgPrice present but invalid for executed quantity"
    cum_quote = None
    if "cumQuote" in status:
        raw_quote = status.get("cumQuote")
        if raw_quote is None or (isinstance(raw_quote, str) and not raw_quote.strip()):
            return None, "cumQuote present but invalid"
        try:
            cum_quote = Decimal(str(raw_quote))
        except (InvalidOperation, TypeError, ValueError):
            return None, "cumQuote present but invalid"
        if not cum_quote.is_finite() or cum_quote < 0:
            return None, "cumQuote present but invalid"
    if status.get("status") == "FILLED" and executed != qty:
        return None, "FILLED status requires full executedQty"
    return {"status": status.get("status"), "executed_qty": executed,
            "avg_price": avg, "cum_quote": cum_quote}, None


def validate_market_create_response(result, *, symbol, side, position_side, qty):
    if not isinstance(result, dict):
        return None, "create response is not an object"
    if result.get("orderId") is None:
        return None, "orderId missing"
    if result.get("symbol") != symbol:
        return None, "symbol missing or mismatched"
    status_name = result.get("status")
    if status_name not in {
            "NEW", "PARTIALLY_FILLED", "FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH"}:
        return None, "status missing or invalid"
    if "side" in result and result.get("side") != side:
        return None, "side mismatched"
    if "positionSide" in result and position_side in ("LONG", "SHORT"):
        if result.get("positionSide") != position_side:
            return None, "positionSide mismatched"
    if ("executedQty" not in result or result.get("executedQty") is None
            or str(result.get("executedQty")).strip() == ""):
        return None, "executedQty missing"
    try:
        executed = Decimal(str(result["executedQty"]))
    except (InvalidOperation, TypeError, ValueError):
        return None, "executedQty invalid"
    if not executed.is_finite() or executed < 0 or executed > qty:
        return None, "executedQty out of range"
    avg = None
    if "avgPrice" in result:
        raw_avg = result.get("avgPrice")
        if raw_avg is None or (isinstance(raw_avg, str) and not raw_avg.strip()):
            return None, "avgPrice present but invalid"
        try:
            avg = Decimal(str(raw_avg))
        except (InvalidOperation, TypeError, ValueError):
            return None, "avgPrice present but invalid"
        if not avg.is_finite() or avg < 0:
            return None, "avgPrice present but invalid"
        if executed > 0 and avg <= 0:
            return None, "avgPrice present but invalid for executed quantity"
    cum_quote = None
    if "cumQuote" in result:
        raw_quote = result.get("cumQuote")
        if raw_quote is None or (isinstance(raw_quote, str) and not raw_quote.strip()):
            return None, "cumQuote present but invalid"
        try:
            cum_quote = Decimal(str(raw_quote))
        except (InvalidOperation, TypeError, ValueError):
            return None, "cumQuote present but invalid"
        if not cum_quote.is_finite() or cum_quote < 0:
            return None, "cumQuote present but invalid"
    if status_name == "FILLED" and executed != qty:
        return None, "FILLED status requires full executedQty"
    return {"status": status_name, "executed_qty": executed, "avg_price": avg,
            "cum_quote": cum_quote}, None


def validate_paper_positions(paper_state):
    positions = paper_state.get("positions")
    if not isinstance(positions, dict):
        raise ValueError("Invalid PAPER positions")
    try:
        quantities = [Decimal(str(qty)) for qty in positions.values()]
    except (InvalidOperation, ValueError, TypeError) as error:
        raise ValueError("Invalid PAPER hedge quantity") from error
    if any(not qty.is_finite() or qty < 0 for qty in quantities):
        raise ValueError("Invalid PAPER hedge quantity")


class PortfolioExecutor:
    def __init__(self, connector: 'BinanceConnector', base_ticker: str = "BTCUSDT", max_orders_per_second: int = 10):
        self.connector = connector
        self.base_ticker = base_ticker
        self.semaphore = asyncio.Semaphore(max_orders_per_second)

    def calculate_order_size(self, target_share: float, current_value: float, total_value: float, spot_price: float) -> Decimal:
        """Расчёт размера ордера в контрактах."""
        dec_target_share = Decimal(str(target_share))
        dec_current_value = Decimal(str(current_value))
        dec_total_value = Decimal(str(total_value))
        dec_spot_price = Decimal(str(spot_price))
        
        target_value = dec_target_share * dec_total_value
        delta_value = target_value - dec_current_value
        order_qty = delta_value / dec_spot_price
        return order_qty

    def round_quantity(self, qty: Decimal, step_size: Decimal) -> Decimal:
        """
        Умное округление: использует шаг биржи, но ограничивает точность до 3 знаков (0.001).
        Это позволяет торговать дорогими монетами (TAO, BTC) и при этом избегать 'пыли'.
        """
        if step_size <= 0:
            return qty.quantize(Decimal('1.000'), rounding="ROUND_FLOOR").normalize()

        # Используем шаг биржи. Если он слишком мелкий (например, 0.000001), 
        # укрупняем его до 0.001 для чистоты учета.
        effective_step = max(step_size, Decimal('0.001'))
        
        # Округляем ВНИЗ до ближайшего разрешенного шага
        rounded = (qty / effective_step).quantize(Decimal('1'), rounding="ROUND_FLOOR") * effective_step
        return rounded.normalize()

    async def execute_market_order(self, symbol: str, qty: Any, side: str, step_size: Any = Decimal('0'), reduce_only: bool = False, position_side: str = "BOTH", min_notional: Any = Decimal('6.0'), price: Any = Decimal('0'), client_order_id: Optional[str] = None) -> Dict:
        """
        Отправка рыночного ордера на Binance Futures с полной точностью Decimal.
        """
        # Ensure Decimal for all numeric inputs to prevent float errors
        qty = Decimal(str(qty))
        step_size = Decimal(str(step_size))
        min_notional = Decimal(str(min_notional))
        price = Decimal(str(price))

        if qty == 0:
            return {"status": "NO_ORDER", "message": "Размер ордера равен нулю"}

        if step_size > 0:
            qty = self.round_quantity(qty, step_size)
            if qty == 0:
                return {"status": "NO_ORDER", "message": "Округлилось до нуля"}

        expected_reduction = ((position_side == "LONG" and side == "SELL")
                              or (position_side == "SHORT" and side == "BUY"))
        if reduce_only and not expected_reduction:
            return {"status": "SKIPPED",
                    "message": "Direction and reduction flag mismatch; no order"}
        if position_side in ("LONG", "SHORT") and bool(reduce_only) != expected_reduction:
            return {"status": "SKIPPED",
                    "message": "Direction and reduction flag mismatch; no order"}

        # Проверка минимальной стоимости (Notional Value)
        try:
            if price <= 0:
                prices = await self.connector.get_futures_prices([symbol])
                price = Decimal(str(prices.get(symbol, 0.0)))

            if price > 0 and (abs(qty) * price) < min_notional:
                msg = f"Order too small: {float(abs(qty) * price):.2f} USDT < {float(min_notional)} USDT. Skipping."
                logger.info(msg)
                return {"status": "SKIPPED", "message": msg}
        except Exception as e:
            logger.warning(f"Could not verify notional value: {e}")

        try:
            # Конвертируем в строку для API Binance, чтобы избежать float-погрешностей
            str_qty = "{:f}".format(abs(qty).normalize())

            params = {
                "symbol": symbol,
                "side": side,
                "type": "MARKET",
                "quantity": str_qty,  # Передаем строкой! Binance API это отлично переваривает
                "positionSide": position_side
            }
            if client_order_id is not None:
                params["newClientOrderId"] = client_order_id

            submitted_at_ms = int(time.time() * 1000)
            result = await asyncio.to_thread(
                self.connector.futures_client.futures_create_order,
                **params
            )

            create_ok, create_error = validate_market_create_response(
                result, symbol=symbol, side=side, position_side=position_side, qty=abs(qty))
            if create_error is not None:
                logger.error(
                    f"Market order create response unverified for {symbol}: {create_error}")
                return {
                    "status": "ERROR",
                    "message": f"Market order response unverified; reconciliation required: {create_error}",
                    "result": result, "execution_pending": True,
                    "financials_confirmed": False, "trade_pnl": 0.0, "commission": 0.0,
                }
            order_id = result["orderId"]
            executed_qty = create_ok["executed_qty"]
            avg_price = create_ok["avg_price"]
            reported_cum_quote = create_ok.get("cum_quote")

            if executed_qty > 0 and create_ok["status"] != "FILLED":
                try:
                    current_status = await self.connector.get_order_status(symbol, order_id)
                except Exception as error:
                    return {
                        "status": "ERROR",
                        "message": f"Current MARKET order status unverified; reconciliation required: {error}",
                        "result": result, "execution_pending": True,
                        "financials_confirmed": False, "trade_pnl": 0.0, "commission": 0.0,
                    }
                verified, error = validate_market_poll_status(
                    current_status, order_id=order_id, symbol=symbol, side=side,
                    position_side=position_side, qty=abs(qty))
                if error is not None or verified["status"] != "FILLED" or verified["executed_qty"] != abs(qty):
                    reason = error or "first MARKET fill not confirmed full FILLED by current status"
                    return {
                        "status": "ERROR",
                        "message": f"MARKET current status unverified; reconciliation required: {reason}",
                        "result": result, "execution_pending": True,
                        "financials_confirmed": False, "trade_pnl": 0.0, "commission": 0.0,
                    }
                result.update(current_status)
                executed_qty = verified["executed_qty"]
                avg_price = verified["avg_price"]
                if verified.get("cum_quote") is not None:
                    reported_cum_quote = verified.get("cum_quote")

            # [POLLING] Если Бинанс вернул 0 (бывает при задержках в ядре)
            if (executed_qty == 0 and create_ok["status"] in {"NEW", "PARTIALLY_FILLED"}
                    and order_id):
                logger.info(f"Market order {order_id} initial fill is 0. Polling status...")
                for _ in range(5):
                    await asyncio.sleep(0.3)
                    status = await self.connector.get_order_status(symbol, order_id)
                    verified, error = validate_market_poll_status(
                        status, order_id=order_id, symbol=symbol, side=side,
                        position_side=position_side, qty=abs(qty))
                    if error is not None:
                        logger.error(
                            f"Market order status unverified for {symbol} order {order_id}: {error}")
                        return {
                            "status": "ERROR",
                            "message": f"Market order status unverified; reconciliation required: {error}",
                            "result": result, "execution_pending": True,
                            "financials_confirmed": False, "trade_pnl": 0.0, "commission": 0.0,
                        }
                    result.update(status)
                    executed_qty = verified["executed_qty"]
                    avg_price = verified["avg_price"]
                    if verified.get("cum_quote") is not None:
                        reported_cum_quote = verified.get("cum_quote")
                    if executed_qty > 0: break

            if avg_price == 0 and executed_qty > 0:
                avg_price = price

            logger.info(f"Order EXECUTED on Binance: {side} {str_qty} {symbol} ({position_side}) | Fact Qty: {executed_qty}")

            if executed_qty == 0:
                return {
                    "status": "ERROR",
                    "message": f"Binance executed 0.0 contracts for order {order_id}",
                    "result": result, "execution_pending": True,
                    "financials_confirmed": False, "trade_pnl": 0.0, "commission": 0.0,
                }

            # --- REAL TRADE DATA SYNC ---
            # Both present and absent optional avgPrice/cumQuote paths need the same strict proof.
            real_pnl = Decimal('0.0')
            real_commission = Decimal('0.0')
            trades = []
            try:
                await asyncio.sleep(0.5)
                trades = await self.connector.get_order_trades(symbol, order_id)
                from core import manual_market
                validated = manual_market.validate_market_trades(
                    trades, symbol=symbol, side=side, leg=position_side,
                    order_id=order_id, executed_qty=executed_qty,
                    order_avg_price=avg_price, expected_taker_rate=None,
                    submitted_at_ms=submitted_at_ms,
                    now_ms=int(time.time() * 1000),
                    price_tick=Decimal("0.00000001"),
                    order_cum_quote=reported_cum_quote)
                avg_price = validated["weighted_price"]
                real_pnl = validated["total_realized"]
                real_commission = validated["total_fee"]
                trades = validated["trades"]
                logger.info(f"Realized data for {symbol} Order {order_id}: PnL={float(real_pnl):+.4f}, Commission={float(real_commission):.4f}")
            except Exception as e:
                logger.error(f"Market order trade facts unverified for {symbol} order {order_id}: {e}")
                return {
                    "status": "ERROR",
                    "message": (
                        "Market order trade facts unverified; reconciliation required: "
                        f"{e}"),
                    "result": result, "execution_pending": True,
                    "financials_confirmed": False, "trade_pnl": 0.0, "commission": 0.0,
                }

            return {
                "status": "SUCCESS",
                "result": result,
                "executed_qty": executed_qty,
                "avg_price": avg_price,
                "realized_pnl": real_pnl,
                "financials_confirmed": financials_confirmed(trades, executed_qty),
                "commission": real_commission
            }
        except Exception as e:
            import traceback
            logger.error(f"Order FAILED for {symbol}: {e}")
            logger.error(traceback.format_exc())
            return {"status": "ERROR", "message": str(e) if str(e) else f"Unknown error of type {type(e).__name__}", "trade_pnl": 0.0, "commission": 0.0}

    async def execute_manual_market_leg(self, *, symbol: str, leg: str, side: str,
                                        qty: Any, step_size: Any, min_notional: Any,
                                        client_order_id: str, price: Any,
                                        price_tick: Any = None,
                                        expected_taker_rate: Any = None,
                                        reduce_only: bool = False) -> Dict:
        """Submit one explicitly admitted practical MANUAL MARKET leg without retry."""
        from core import manual_market

        def unknown(message, **extra):
            out = {"status": "UNKNOWN", "client_order_id": client_order_id,
                   "requested_qty": str(quantity), "message": message}
            out.update(extra)
            return out

        try:
            requested = Decimal(str(qty))
            step = Decimal(str(step_size))
            minimum = Decimal(str(min_notional))
            expected_price = Decimal(str(price))
            tick = Decimal(str(price_tick)) if price_tick is not None else Decimal("0.00000001")
        except (InvalidOperation, TypeError, ValueError) as error:
            return {"status": "SKIPPED", "message": f"Invalid manual MARKET bounds: {error}"}
        if (not requested.is_finite() or requested <= 0 or not step.is_finite() or step <= 0
                or not minimum.is_finite() or minimum < 0 or not expected_price.is_finite()
                or expected_price <= 0 or not tick.is_finite() or tick <= 0):
            return {"status": "SKIPPED", "message": "Invalid manual MARKET bounds"}
        expected_side = (("SELL" if leg == "LONG" else "BUY") if reduce_only
                         else ("BUY" if leg == "LONG" else "SELL" if leg == "SHORT" else None))
        if leg not in ("LONG", "SHORT") or side != expected_side:
            return {"status": "SKIPPED", "message": "Invalid manual MARKET leg/side"}
        quantity = (requested / step).to_integral_value(rounding="ROUND_FLOOR") * step
        if quantity <= 0 or quantity * expected_price < minimum:
            return {"status": "SKIPPED", "message": "Manual MARKET quantity violates LOT/min_notional"}
        if not isinstance(client_order_id, str) or not client_order_id or len(client_order_id) > 36:
            return {"status": "SKIPPED", "message": "Invalid manual MARKET client_order_id"}
        taker = None
        if expected_taker_rate is not None:
            try:
                taker = Decimal(str(expected_taker_rate))
            except (InvalidOperation, TypeError, ValueError):
                return {"status": "SKIPPED", "message": "Invalid manual MARKET taker rate"}
            if not taker.is_finite() or taker < 0 or taker >= 1:
                return {"status": "SKIPPED", "message": "Invalid manual MARKET taker rate"}
        params = {
            "symbol": symbol, "side": side, "type": "MARKET",
            "quantity": format(quantity, "f"), "positionSide": leg,
            "newClientOrderId": client_order_id, "newOrderRespType": "RESULT",
        }
        submitted_at_ms = int(time.time() * 1000)
        try:
            response = await asyncio.to_thread(
                self.connector.futures_client.futures_create_order, **params)
        except Exception as error:
            return unknown(f"MARKET submission outcome unknown; no repeat: {error}")
        now_ms = int(time.time() * 1000)
        facts, error = manual_market.validate_market_order_payload(
            response, symbol=symbol, side=side, leg=leg, requested_qty=quantity,
            client_order_id=client_order_id, previous=None,
            submitted_at_ms=submitted_at_ms, now_ms=now_ms, require_client_id=True)
        if error is not None:
            safe_response = None
            if isinstance(response, dict):
                try:
                    safe_response = json.loads(json.dumps(response, default=str))
                except Exception:
                    safe_response = None
            return unknown(f"MARKET create response unverified; no repeat: {error}",
                           response=safe_response, submitted_at_ms=submitted_at_ms)
        order_id = facts["order_id"]
        if facts["status"] in ("NEW", "PARTIALLY_FILLED"):
            try:
                current = await self.connector.get_order_status(symbol, order_id)
            except Exception as error:
                return unknown(
                    f"MARKET status unavailable; no repeat: {error}", order_id=order_id,
                    reported_executed=str(facts["executed"]),
                    reported_avg_price=str(facts["avg_price"]),
                    submitted_at_ms=submitted_at_ms)
            now_ms = int(time.time() * 1000)
            verified, error = manual_market.validate_market_order_payload(
                current, symbol=symbol, side=side, leg=leg, requested_qty=quantity,
                client_order_id=client_order_id, previous=facts,
                submitted_at_ms=submitted_at_ms, now_ms=now_ms,
                require_client_id=False)
            if error is not None or verified["status"] in ("NEW", "PARTIALLY_FILLED"):
                return unknown(
                    f"MARKET execution not terminal/confirmed; no repeat: {error or verified['status']}",
                    order_id=order_id, reported_executed=str(facts["executed"]),
                    reported_avg_price=str(facts["avg_price"]),
                    submitted_at_ms=submitted_at_ms)
            facts = verified
        executed = facts["executed"]
        if executed <= 0:
            return unknown(
                "MARKET order confirmed zero executed quantity; reconciliation required",
                order_id=order_id, reported_status=facts["status"],
                submitted_at_ms=submitted_at_ms)
        try:
            trades = await self.connector.get_order_trades(symbol, order_id)
        except Exception as error:
            return unknown(
                f"MARKET trades unavailable; no repeat: {error}", order_id=order_id,
                reported_executed=str(executed),
                reported_avg_price=str(facts["avg_price"]),
                submitted_at_ms=submitted_at_ms)
        if not isinstance(trades, list) or not trades:
            return unknown(
                "MARKET trades missing; no repeat", order_id=order_id,
                reported_executed=str(executed),
                reported_avg_price=str(facts["avg_price"]),
                submitted_at_ms=submitted_at_ms)
        now_ms = int(time.time() * 1000)
        try:
            validated = manual_market.validate_market_trades(
                trades, symbol=symbol, side=side, leg=leg, order_id=order_id,
                executed_qty=executed, order_avg_price=facts.get("avg_price"),
                expected_taker_rate=taker, submitted_at_ms=submitted_at_ms,
                now_ms=now_ms, price_tick=tick,
                order_cum_quote=facts.get("cum_quote"))
        except Exception as error:
            return unknown(
                f"MARKET trade facts unverified; no repeat: {error}",
                order_id=order_id, reported_executed=str(executed),
                reported_avg_price=str(facts.get("avg_price")),
                submitted_at_ms=submitted_at_ms)
        return {
            "status": "CONFIRMED", "order_id": order_id,
            "client_order_id": client_order_id,
            "symbol": symbol, "leg": leg, "side": side,
            "requested_qty": str(quantity),
            "executed_qty": str(validated["total_qty"]),
            "avg_price": str(validated["weighted_price"]),
            "weighted_trade_price": str(validated["weighted_price"]),
            "quote": str(validated["total_quote"]),
            "commission": str(validated["total_fee"]),
            "commission_asset": "USDT",
            "realized_pnl": str(validated["total_realized"]),
            "trade_ids": validated["trade_ids"], "trades": validated["trades"],
            "partial": executed < quantity,
            "reported_status": facts["status"],
            "submitted_at_ms": submitted_at_ms, "validated_at_ms": now_ms,
            "order_time_ms": facts.get("order_time_ms"),
            "order_cum_quote": (str(facts.get("cum_quote"))
                                if facts.get("cum_quote") is not None else None),
            "price_tick": str(tick),
            "taker_rate": (str(taker) if taker is not None else None),
            "financials_confirmed": True, "execution_pending": False,
        }

    async def execute_limit_with_fallback(self, symbol: str, qty: Any, side: str,
                                           step_size: Any = Decimal('0'), reduce_only: bool = False,
                                           position_side: str = "BOTH",
                                           offset_pct: Any = Decimal('0.2'),
                                           timeout_sec: int = 30,
                                           min_notional: Any = Decimal('6.0'),
                                           price: Any = Decimal('0'),
                                           fuse_gate: Optional[Dict[str, Any]] = None) -> Dict:
        """
        Limit + Fallback с проверкой минимальной стоимости с использованием Decimal.
        """
        qty = Decimal(str(qty))
        step_size = Decimal(str(step_size))
        offset_pct = Decimal(str(offset_pct))
        min_notional = Decimal(str(min_notional))
        price = Decimal(str(price))

        if qty == 0:
            return {"status": "NO_ORDER", "message": "Размер ордера равен нулю"}

        if step_size > 0:
            qty = self.round_quantity(qty, step_size)
            if qty == 0:
                return {"status": "NO_ORDER", "message": "Округлилось до нуля"}

        expected_reduction = ((position_side == "LONG" and side == "SELL")
                              or (position_side == "SHORT" and side == "BUY"))
        if reduce_only and not expected_reduction:
            return {"status": "SKIPPED",
                    "message": "Direction and reduction flag mismatch; no order"}
        if position_side in ("LONG", "SHORT") and bool(reduce_only) != expected_reduction:
            return {"status": "SKIPPED",
                    "message": "Direction and reduction flag mismatch; no order"}

        order = None
        order_id = None
        placement_attempted = False
        filled_qty = Decimal('0.0')
        avg_fill_price = Decimal('0.0')
        execution_evidence = []
        contradiction = None
        try:
            # 1. Получаем mid-price и проверяем стоимость
            order_book = await self.connector.get_order_book(symbol, limit=5)
            best_bid = Decimal(str(order_book["bids"][0][0]))
            best_ask = Decimal(str(order_book["asks"][0][0]))
            mid_price = (best_bid + best_ask) / 2

            if (abs(qty) * mid_price) < min_notional:
                msg = f"Limit order too small: {float(abs(qty) * mid_price):.2f} USDT < {float(min_notional)} USDT. Skipping."
                logger.info(msg)
                return {"status": "SKIPPED", "message": msg}

            # 2. Рассчитываем цену лимитки (выгоднее mid-price)
            if side == "SELL":
                limit_price = mid_price * (1 + offset_pct / 100)
                if limit_price > best_ask: limit_price = best_ask
            else:
                limit_price = mid_price * (1 - offset_pct / 100)
                if limit_price < best_bid: limit_price = best_bid

            # Логирование для статистики
            expected_improvement_pct = abs(limit_price - mid_price) / mid_price * 100
            logger.info(f"Limit order: {side} {float(qty)} {symbol} @ {float(limit_price):.6f} (mid={float(mid_price):.6f}, expected_gain={float(expected_improvement_pct):.3f}%)")

            # 3. Выставляем POST-ONLY лимитку (гарантия maker-комиссии 0.02%)
            params = {
                "symbol": symbol,
                "side": side,
                "qty": float(qty),
                "price": float(limit_price),
                "position_side": position_side
            }

            placement_attempted = True
            order = await self.connector.place_limit_maker_order(**params)

            order_id = order["orderId"]
            logger.info(f"Limit order placed: {order_id}")

            # 4. Ждём исполнения
            for _ in range(timeout_sec):
                await asyncio.sleep(1)
                status = await self.connector.get_order_status(symbol, order_id)
                execution_evidence.append({"phase": "poll", "response": deepcopy(status)})
                previous_filled = filled_qty
                verified_poll, poll_error = validate_limit_poll_status(
                    status, order_id=order_id, symbol=symbol, side=side,
                    position_side=position_side, qty=qty)
                if poll_error is not None:
                    return {
                        "status": "ERROR",
                        "message": f"Limit polling status unverified; reconciliation required: {poll_error}",
                        "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                        "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                        "financials_confirmed": False, "execution_pending": True,
                        "max_confirmed_qty": filled_qty,
                        "execution_evidence": execution_evidence,
                        "result": order,
                    }
                observed_qty = verified_poll["executed_qty"]
                if observed_qty < filled_qty:
                    contradiction = {
                        "max_confirmed_qty": filled_qty,
                        "observed_qty": observed_qty,
                        "message": (f"Limit executedQty decreased from {filled_qty} "
                                    f"to {observed_qty} for order {order_id}; "
                                    "reconciliation required"),
                    }
                    break
                filled_qty = observed_qty
                if verified_poll["avg_price"] > 0:
                    avg_fill_price = verified_poll["avg_price"]

                if verified_poll["status"] == "FILLED":
                    verified, error = validate_limit_terminal_status(
                        status, order_id=order_id, symbol=symbol, side=side,
                        position_side=position_side, qty=qty,
                        previous_filled=previous_filled)
                    if error is not None:
                        return {
                            "status": "ERROR",
                            "message": f"Limit terminal status unverified; reconciliation required: {error}",
                            "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                            "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                            "financials_confirmed": False, "execution_pending": True,
                            "max_confirmed_qty": filled_qty,
                            "execution_evidence": execution_evidence,
                            "result": order,
                        }
                    filled_qty = verified["executed_qty"]
                    avg_fill_price = (verified["avg_price"] if verified["avg_price"] > 0
                                      else avg_fill_price)
                    # --- REAL DATA SYNC ---
                    real_pnl = Decimal('0.0')
                    real_commission = Decimal('0.0')
                    trades = []
                    try:
                        await asyncio.sleep(0.5)
                        trades = await self.connector.get_order_trades(symbol, order_id)
                        for t in trades:
                            real_pnl += Decimal(str(t.get("realizedPnl", "0.0")))
                            real_commission += Decimal(str(t.get("commission", "0.0")))
                    except Exception:
                        pass

                    return {
                        "status": "SUCCESS_LIMIT",
                        "executed_qty": filled_qty,
                        "avg_price": avg_fill_price,
                        "realized_pnl": real_pnl,
                        "financials_confirmed": financials_confirmed(trades, filled_qty),
                        "commission": real_commission,
                        "order_type": "LIMIT_MAKER",
                        # orderId: stable execution identity for the fill-receipt journal
                        "result": order
                    }

            if contradiction is not None:
                cancel_error = None
                try:
                    await self.connector.cancel_order(symbol, order_id)
                except Exception as error:
                    cancel_error = error
                if cancel_error is None:
                    try:
                        final_status = await self.connector.get_order_status(symbol, order_id)
                        execution_evidence.append(
                            {"phase": "cancel", "response": deepcopy(final_status)})
                    except Exception as error:
                        cancel_error = error
                message = contradiction["message"]
                if cancel_error is not None:
                    message += f"; cancel/re-read unverified: {cancel_error}"
                return {
                    "status": "ERROR",
                    "message": message,
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "max_confirmed_qty": contradiction["max_confirmed_qty"],
                    "conflicting_executed_qty": contradiction["observed_qty"],
                    "execution_evidence": execution_evidence,
                    "result": order,
                }

            # 5. Timeout — cancel, verify fresh terminal status; never send MARKET by stale filled_qty.
            logger.warning(
                f"Limit order timeout ({timeout_sec}s). Cancelling and reconciling; no stale-size fallback.")
            await self.connector.cancel_order(symbol, order_id)
            try:
                final_status = await self.connector.get_order_status(symbol, order_id)
                execution_evidence.append(
                    {"phase": "cancel", "response": deepcopy(final_status)})
            except Exception as error:
                logger.error(f"Limit cancel status unverified for {symbol} order {order_id}: {error}")
                return {
                    "status": "ERROR",
                    "message": f"Limit cancel status unverified; reconciliation required: {error}",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "max_confirmed_qty": filled_qty,
                    "execution_evidence": execution_evidence, "result": order,
                }
            verified, error = validate_limit_terminal_status(
                final_status, order_id=order_id, symbol=symbol, side=side,
                position_side=position_side, qty=qty, previous_filled=filled_qty)
            if error is not None:
                return {
                    "status": "ERROR",
                    "message": f"Limit cancel outcome unverified; reconciliation required: {error}",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "max_confirmed_qty": filled_qty,
                    "execution_evidence": execution_evidence, "result": order,
                }
            fresh_executed = verified["executed_qty"]
            fresh_avg = verified["avg_price"]
            if reduce_only:
                if fresh_executed == 0:
                    return {
                        "status": "NO_ORDER",
                        "message": "Limit order terminal with zero fill",
                        "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                        "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                        "financials_confirmed": True, "result": order,
                        "order_type": "LIMIT_MAKER",
                    }
                limit_pnl = Decimal('0.0')
                limit_comm = Decimal('0.0')
                trades = []
                try:
                    await asyncio.sleep(0.3)
                    trades = await self.connector.get_order_trades(symbol, order_id)
                    for t in trades:
                        limit_pnl += Decimal(str(t.get("realizedPnl", "0.0")))
                        limit_comm += Decimal(str(t.get("commission", "0.0")))
                except Exception:
                    pass
                return {
                    "status": "SUCCESS_LIMIT" if verified["status"] == "FILLED" else "SUCCESS_FALLBACK",
                    "executed_qty": fresh_executed,
                    "avg_price": fresh_avg,
                    "realized_pnl": limit_pnl,
                    "commission": limit_comm,
                    "financials_confirmed": financials_confirmed(trades, fresh_executed),
                    "order_type": "LIMIT_MAKER",
                    "result": order,
                }

            # Legacy ADD timeout path: reject late fill changes and unverified market outcome.
            if fresh_executed != filled_qty:
                return {
                    "status": "ERROR",
                    "message": "Limit late fill changed after cancel; reconciliation required",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "max_confirmed_qty": max(filled_qty, fresh_executed),
                    "execution_evidence": execution_evidence, "result": order,
                }
            if fresh_executed == qty:
                limit_pnl = Decimal('0.0')
                limit_comm = Decimal('0.0')
                trades = []
                try:
                    await asyncio.sleep(0.3)
                    trades = await self.connector.get_order_trades(symbol, order_id)
                    for t in trades:
                        limit_pnl += Decimal(str(t.get("realizedPnl", "0.0")))
                        limit_comm += Decimal(str(t.get("commission", "0.0")))
                except Exception:
                    pass
                if not financials_confirmed(trades, fresh_executed):
                    return {
                        "status": "ERROR",
                        "message": "Limit full fill financials unverified; reconciliation required",
                        "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                        "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                        "financials_confirmed": False, "execution_pending": True,
                        "result": order,
                    }
                return {
                    "status": "SUCCESS_LIMIT" if verified["status"] == "FILLED" else "SUCCESS_FALLBACK",
                    "executed_qty": fresh_executed,
                    "avg_price": fresh_avg,
                    "realized_pnl": limit_pnl,
                    "commission": limit_comm,
                    "financials_confirmed": True,
                    "order_type": "LIMIT_MAKER",
                    "result": order,
                }
            remaining_qty = qty - fresh_executed
            if abs(remaining_qty) * mid_price < min_notional:
                if fresh_executed == 0:
                    return {
                        "status": "NO_ORDER",
                        "message": "Limit order terminal with no executable remainder",
                        "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                        "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                        "financials_confirmed": True, "result": order,
                        "order_type": "LIMIT_MAKER",
                    }
                limit_pnl = Decimal('0.0')
                limit_comm = Decimal('0.0')
                trades = []
                try:
                    await asyncio.sleep(0.3)
                    trades = await self.connector.get_order_trades(symbol, order_id)
                    for t in trades:
                        limit_pnl += Decimal(str(t.get("realizedPnl", "0.0")))
                        limit_comm += Decimal(str(t.get("commission", "0.0")))
                except Exception:
                    pass
                if not financials_confirmed(trades, fresh_executed):
                    return {
                        "status": "ERROR",
                        "message": "Limit partial fill financials unverified; reconciliation required",
                        "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                        "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                        "financials_confirmed": False, "execution_pending": True,
                        "result": order,
                    }
                return {
                    "status": "SUCCESS_FALLBACK",
                    "executed_qty": fresh_executed,
                    "avg_price": fresh_avg,
                    "realized_pnl": limit_pnl,
                    "commission": limit_comm,
                    "financials_confirmed": True,
                    "order_type": "LIMIT_MAKER",
                    "result": order,
                }
            market_result = await self.execute_market_order(
                symbol=symbol, qty=remaining_qty, side=side, step_size=Decimal('0'),
                reduce_only=False, position_side=position_side,
                min_notional=min_notional, price=mid_price)
            if (market_result.get("status") != "SUCCESS"
                    or market_result.get("financials_confirmed") is not True
                    or market_result.get("execution_pending")):
                return {
                    "status": "ERROR",
                    "message": "Market fallback outcome unverified; reconciliation required",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "max_confirmed_qty": filled_qty,
                    "execution_evidence": execution_evidence, "result": order,
                }
            market_payload = market_result.get("result")
            market_order_id = (market_payload.get("orderId")
                               if isinstance(market_payload, dict) else None)
            market_status = market_payload.get("status") if isinstance(market_payload, dict) else None
            if (market_order_id is None or str(market_order_id) == str(order_id)
                    or market_status != "FILLED"):
                return {
                    "status": "ERROR",
                    "message": "Market fallback identity unverified; reconciliation required",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "max_confirmed_qty": filled_qty,
                    "execution_evidence": execution_evidence, "result": order,
                }
            try:
                market_qty = Decimal(str(market_result.get("executed_qty", "0")))
                market_avg = Decimal(str(market_result.get("avg_price", "0")))
                market_pnl = Decimal(str(market_result.get("realized_pnl", "0")))
                market_comm = Decimal(str(market_result.get("commission", "0")))
            except (InvalidOperation, TypeError, ValueError):
                return {
                    "status": "ERROR",
                    "message": "Market fallback facts invalid; reconciliation required",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "max_confirmed_qty": filled_qty,
                    "execution_evidence": execution_evidence, "result": order,
                }
            if (not market_qty.is_finite() or market_qty != remaining_qty
                    or not market_avg.is_finite() or market_avg <= 0
                    or not market_pnl.is_finite() or not market_comm.is_finite()
                    or market_comm < 0):
                return {
                    "status": "ERROR",
                    "message": "Market fallback quantity unverified; reconciliation required",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "max_confirmed_qty": filled_qty,
                    "execution_evidence": execution_evidence, "result": order,
                }
            limit_pnl = Decimal('0.0')
            limit_comm = Decimal('0.0')
            trades = []
            if fresh_executed > 0:
                try:
                    await asyncio.sleep(0.3)
                    trades = await self.connector.get_order_trades(symbol, order_id)
                    for t in trades:
                        limit_pnl += Decimal(str(t.get("realizedPnl", "0.0")))
                        limit_comm += Decimal(str(t.get("commission", "0.0")))
                except Exception:
                    pass
                if not financials_confirmed(trades, fresh_executed):
                    return {
                        "status": "ERROR",
                        "message": "Limit partial fill financials unverified; reconciliation required",
                        "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                        "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                        "financials_confirmed": False, "execution_pending": True,
                        "max_confirmed_qty": filled_qty,
                        "execution_evidence": execution_evidence, "result": order,
                    }
            fills = []
            if fresh_executed > 0:
                fills.append({
                    "order_type": "LIMIT_MAKER", "order_id": order_id,
                    "status": verified["status"], "executed_qty": fresh_executed,
                    "avg_price": fresh_avg, "commission": limit_comm,
                    "realized_pnl": limit_pnl, "financials_confirmed": True,
                })
            fills.append({
                "order_type": "MARKET", "order_id": market_order_id,
                "status": market_status, "executed_qty": market_qty,
                "avg_price": market_avg, "commission": market_comm,
                "realized_pnl": market_pnl, "financials_confirmed": True,
            })
            total_qty = fresh_executed + market_qty
            total_pnl = limit_pnl + market_pnl
            total_comm = limit_comm + market_comm
            total_avg = (fresh_executed * fresh_avg + market_qty * market_avg) / total_qty if total_qty else Decimal('0')
            if (not total_qty.is_finite() or total_qty != qty
                    or not total_pnl.is_finite() or not total_comm.is_finite()
                    or not total_avg.is_finite()
                    or sum(item["executed_qty"] for item in fills) != total_qty
                    or sum(item["commission"] for item in fills) != total_comm
                    or sum(item["realized_pnl"] for item in fills) != total_pnl):
                return {
                    "status": "ERROR",
                    "message": "Separate LIMIT/MARKET accounting unverified; reconciliation required",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "fills_separately_confirmed": False,
                    "max_confirmed_qty": filled_qty,
                    "execution_evidence": execution_evidence, "result": order,
                }
            return {
                "status": "SUCCESS_FALLBACK",
                "executed_qty": total_qty,
                "avg_price": total_avg,
                "realized_pnl": total_pnl,
                "commission": total_comm,
                "financials_confirmed": True,
                "fills_separately_confirmed": True,
                "fills": fills,
                "result": order,
            }

        except Exception as e:
            logger.error(f"Limit+Fallback FAILED: {e}")
            if placement_attempted:
                return {
                    "status": "ERROR",
                    "message": f"Limit execution outcome unverified; reconciliation required: {e}",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                    "max_confirmed_qty": filled_qty,
                    "execution_evidence": execution_evidence, "result": order,
                }
            if reduce_only:
                return {
                    "status": "ERROR",
                    "message": f"Limit reduction unavailable; no fallback order: {e}",
                    "executed_qty": Decimal('0'), "avg_price": Decimal('0'),
                    "realized_pnl": Decimal('0'), "commission": Decimal('0'),
                    "financials_confirmed": False, "execution_pending": True,
                }
            return await self.execute_market_order(
                symbol=symbol, qty=qty, side=side, step_size=step_size,
                reduce_only=reduce_only, position_side=position_side,
                min_notional=min_notional, price=price
            )


    def get_limit_order_params(self, config: dict) -> Tuple[bool, Decimal, int]:
        """
        Извлечение параметров лимитных ордеров из конфига.
        Возвращает: (enabled, offset_pct, timeout_sec)
        """
        enabled = config.get("limit_order_enabled", False)
        offset_pct = Decimal(str(config.get("limit_offset_pct", 0.2)))
        timeout_sec = config.get("limit_timeout_sec", 30)
        return enabled, offset_pct, timeout_sec

    async def execute_rebalance(self, action: Dict[str, Any], price: float, step_size: float, limit_order: bool = True, portfolio_cfg: Optional[Dict[str, Any]] = None) -> bool:
        """
        Совместимость со старым кодом: выполнение одного действия ребалансировки.
        B7 FIX: Используем mid_price для конвертации qty.
        """
        symbol = action["symbol"]

        base_symbol = action.get("base_symbol")
        pos_side = action.get("position_side")

        if not base_symbol or not pos_side:
            symbol_parts = symbol.split('_')
            base_symbol = symbol_parts[0]
            pos_side = symbol_parts[1] if len(symbol_parts) > 1 else "LONG"

        diff_usdt = Decimal(str(action["diff_usdt"]))
        # B7 FIX: Получаем mid_price для симметричного qty
        try:
            order_book = await self.connector.get_order_book(base_symbol, limit=5)
            best_bid = Decimal(str(order_book["bids"][0][0]))
            best_ask = Decimal(str(order_book["asks"][0][0]))
            qty_price = (best_bid + best_ask) / Decimal('2')
        except Exception as e:
            logger.warning(f"⚠️ B7 FIX: Failed to get order_book for {base_symbol}: {e}. Falling back to mark price.")
            qty_price = Decimal(str(price))
        side = ("BUY" if diff_usdt > 0 else "SELL") if pos_side == "LONG" else ("SELL" if diff_usdt > 0 else "BUY")
        order_qty = abs(diff_usdt / qty_price)
        reduce_only = (pos_side == "LONG" and side == "SELL") or (pos_side == "SHORT" and side == "BUY")
        if action.get('qty') is not None:
            exact_qty = Decimal(str(action['qty']))
            if not reduce_only or not exact_qty.is_finite() or exact_qty <= 0:
                raise ValueError('Explicit quantity requires a positive reduction')
            order_qty = exact_qty

        min_notional = Decimal(str(portfolio_cfg.get("min_notional_usdt", 6.0))) if portfolio_cfg else Decimal('6.0')
        dec_step_size = Decimal(str(step_size))

        if limit_order:
            limit_enabled, limit_offset, limit_timeout = self.get_limit_order_params(portfolio_cfg or {})
            res = await self.execute_limit_with_fallback(
                symbol=base_symbol, qty=order_qty, side=side, step_size=dec_step_size,
                reduce_only=reduce_only, position_side=pos_side, offset_pct=limit_offset,
                timeout_sec=limit_timeout, min_notional=min_notional, price=qty_price
            )
        else:
            res = await self.execute_market_order(
                symbol=base_symbol, qty=order_qty, side=side, step_size=dec_step_size,
                reduce_only=reduce_only, position_side=pos_side, min_notional=min_notional, price=qty_price
            )

        return res["status"] in ["SUCCESS", "SUCCESS_LIMIT", "SUCCESS_FALLBACK"]

    async def _execute_single_action(self, action: Dict[str, Any], price: float, paper_mode: bool, portfolio_cfg: Dict[str, Any], step_sizes: Dict[str, float], paper_state: Optional[Dict] = None, mid_prices: Optional[Dict[str, Decimal]] = None, manual_market_admission: Optional[Dict] = None) -> Dict[str, Any]:
        """Внутренний метод для выполнения одного действия (для gather).
        B7 FIX: mid_prices — dict {base_symbol: mid_price} для симметричного qty.
        """
        if paper_mode and paper_state is not None:
            validate_paper_positions(paper_state)
        if action["type"] == "VIRTUAL_ORDER":
            diff_usdt = action["diff_usdt"]
            side = "BUY" if diff_usdt > 0 else "SELL"
            return {
                "type": "VIRTUAL_ORDER",
                "status": "SUCCESS",
                "execution_id": "virtual:" + uuid4().hex,
                "diff_usdt": json_decimal(Decimal(str(diff_usdt))),
                "side": side
            }

        symbol = action["symbol"]

        base_symbol = action.get("base_symbol")
        pos_side = action.get("position_side")

        if not base_symbol or not pos_side:
            symbol_parts = symbol.split("_")
            base_symbol = symbol_parts[0]
            pos_side = symbol_parts[1] if len(symbol_parts) > 1 else "LONG"

        diff_usdt = Decimal(str(action["diff_usdt"]))
        # B7 FIX: Используем mid_price для конвертации qty, если доступен
        # Это обеспечивает симметричный qty для LONG и SHORT
        if mid_prices and base_symbol in mid_prices:
            qty_price = mid_prices[base_symbol]
        else:
            qty_price = Decimal(str(price))
        if paper_mode and (pos_side not in ("LONG", "SHORT") or not diff_usdt.is_finite()
                           or not qty_price.is_finite() or qty_price <= 0):
            raise ValueError("Invalid PAPER order")
        side = ("BUY" if diff_usdt > 0 else "SELL") if pos_side == "LONG" else ("SELL" if diff_usdt > 0 else "BUY")
        order_qty = abs(diff_usdt / qty_price)
        reduce_only = (pos_side == "LONG" and side == "SELL") or (pos_side == "SHORT" and side == "BUY")
        if (not paper_mode and "is_reduction" in action
                and bool(action.get("is_reduction")) != reduce_only):
            return {
                "type": pos_side, "symbol": symbol, "side": side, "qty": 0.0,
                "status": "SKIPPED", "message": "Direction and reduction flag mismatch; no order",
                "reduce_only": reduce_only,
            }
        if action.get('qty') is not None:
            exact_qty = Decimal(str(action['qty']))
            if not reduce_only or not exact_qty.is_finite() or exact_qty <= 0:
                raise ValueError('Explicit quantity requires a positive reduction')
            order_qty = exact_qty
        step_size = Decimal(str(step_sizes.get(base_symbol, 0.0))) if step_sizes else Decimal('0.0')
        min_notional = Decimal(str(portfolio_cfg.get("min_notional_usdt", 6.0)))

        if reduce_only:
            if paper_state is None:
                raise ValueError(f"Invalid {'PAPER' if paper_mode else 'REAL'} reduction without wallet")
            available = Decimal(str(paper_state["positions"].get(f"{base_symbol}_{pos_side}", 0)))
            if not available.is_finite() or available < 0:
                raise ValueError("Invalid reduction position")
            order_qty = min(order_qty, available)

        if paper_mode:
            qty_rounded = self.round_quantity(order_qty, step_size)
            # B7 FIX: Используем qty_price (mid_price) для расчёта order_value
            fill_price = qty_price * (1 + PAPER_SLIPPAGE_RATE if side == "BUY" else 1 - PAPER_SLIPPAGE_RATE)
            order_value = qty_rounded * fill_price
            
            if qty_rounded * qty_price < min_notional:
                return {
                    "type": pos_side,
                    "symbol": symbol,
                    "side": side,
                    "qty": 0.0,
                    "status": "SKIPPED",
                    "message": f"Order too small: {float(order_value):.2f} USDT < {float(min_notional)} USDT"
                }

            if qty_rounded <= 0:
                return {
                    "type": pos_side,
                    "symbol": symbol,
                    "side": side,
                    "qty": 0.0,
                    "status": "SKIPPED",
                    "message": "Округлено до нуля"
                }
            commission = order_value * PAPER_COMMISSION_RATE

            trade_pnl = Decimal('0.0')
            if paper_state:
                entry_key = "long_entry_price" if pos_side == "LONG" else "short_entry_price"
                old_entry = Decimal(str(paper_state.get(entry_key, price)))
                if reduce_only:
                    if not old_entry.is_finite() or old_entry <= 0:
                        raise ValueError("Invalid PAPER reduction entry")
                    if pos_side == "LONG":
                        trade_pnl = qty_rounded * (fill_price - old_entry)
                    else:
                        trade_pnl = qty_rounded * (old_entry - fill_price)

            return {
                "type": pos_side,
                "symbol": symbol,
                "side": side,
                "qty": float(qty_rounded),
                "execution_id": "paper:" + uuid4().hex,
                "price": float(fill_price),
                "status": "SUCCESS",
                "trade_pnl": float(trade_pnl),
                "commission": float(commission),
                "reduce_only": reduce_only
            }
        else:
            # Real mode
            from core import manual_market
            manual_ok = manual_market.admission_valid(
                manual_market_admission, self.connector, base_symbol)
            async with self.semaphore:
                limit_enabled, limit_offset, limit_timeout = self.get_limit_order_params(portfolio_cfg)
                if limit_enabled:
                    # MARKET-only: no REAL LIMIT/IOC path even when config requests it.
                    return {
                        "status": "SKIPPED",
                        "message": "REAL LIMIT/IOC execution blocked: MARKET-only",
                        "type": pos_side, "symbol": symbol, "side": side,
                        "qty": 0.0, "price": 0.0, "commission": 0.0,
                        "trade_pnl": 0.0, "financials_confirmed": False,
                        "execution_pending": False, "reduce_only": reduce_only,
                    }
                if "cash_budget" in action and not manual_ok:
                    # No production MARKET pre-submit cumulative price/fee/quantity bound.
                    message = (
                        "REAL ordinary reduce blocked: no provable MARKET pre-submit price/fee/quantity bound"
                        if reduce_only else
                        "REAL MARKET execution blocked: no guaranteed spend cap"
                    )
                    return {
                        "status": "SKIPPED",
                        "message": message,
                        "type": pos_side, "symbol": symbol, "side": side,
                        "qty": 0.0, "price": 0.0, "commission": 0.0,
                        "trade_pnl": 0.0, "financials_confirmed": False,
                        "execution_pending": False, "reduce_only": reduce_only,
                    }
                if not reduce_only and not manual_ok:
                    # Direct non-cash REAL increase is not an admitted emergency close path.
                    return {
                        "status": "SKIPPED",
                        "message": "REAL MARKET execution blocked: no guaranteed spend cap",
                        "type": pos_side, "symbol": symbol, "side": side,
                        "qty": 0.0, "price": 0.0, "commission": 0.0,
                        "trade_pnl": 0.0, "financials_confirmed": False,
                        "execution_pending": False, "reduce_only": reduce_only,
                    }
                if manual_ok:
                    try:
                        manual_market.reverify_manual_increase_admission(
                            manual_market_admission, self.connector, base_symbol, action=action)
                    except Exception as error:
                        return {
                            "status": "SKIPPED",
                            "message": f"Manual admission recheck failed; no order: {error}",
                            "type": pos_side, "symbol": symbol, "side": side,
                            "qty": 0.0, "price": 0.0, "commission": 0.0,
                            "trade_pnl": 0.0, "financials_confirmed": False,
                            "execution_pending": False, "reduce_only": reduce_only,
                        }
                manual_precheck = None
                manual_terms = None
                if manual_ok and not reduce_only:
                    try:
                        manual_budget = Decimal(str(action.get("cash_budget")))
                    except (InvalidOperation, TypeError, ValueError):
                        manual_budget = Decimal("NaN")
                    if not manual_budget.is_finite() or manual_budget <= 0:
                        return {
                            "status": "SKIPPED",
                            "message": "Insufficient confirmed CASH for manual increase",
                            "type": pos_side, "symbol": symbol, "side": side,
                            "qty": 0.0, "price": 0.0, "commission": 0.0,
                            "trade_pnl": 0.0, "financials_confirmed": False,
                            "execution_pending": False, "reduce_only": reduce_only,
                        }
                    try:
                        lev = Decimal(str((portfolio_cfg.get("targets", {}).get(
                            f"BASE_{pos_side}", {}).get("leverage", action.get("leverage", 1)))))
                        planned = await manual_market.precheck_manual_increase(
                            self.connector, symbol=base_symbol, leg=pos_side, side=side,
                            requested_qty=order_qty, min_notional=min_notional,
                            leverage=lev, budget=manual_budget)
                        order_qty = Decimal(planned["qty"])
                        step_size = Decimal(planned["step"])
                        if self.round_quantity(order_qty, step_size) != order_qty:
                            raise manual_market.ManualMarketError(
                                "Manual increase quantity changed after approved down-rounding; zero orders")
                        manual_precheck = planned
                        manual_terms = {
                            "price": Decimal(planned["vwap"]),
                            "price_tick": Decimal(planned["price_tick"]),
                            "taker_rate": Decimal(planned["taker_rate"]),
                        }
                    except Exception as error:
                        return {
                            "status": "SKIPPED",
                            "message": str(error),
                            "type": pos_side, "symbol": symbol, "side": side,
                            "qty": 0.0, "price": 0.0, "commission": 0.0,
                            "trade_pnl": 0.0, "financials_confirmed": False,
                            "execution_pending": False, "reduce_only": reduce_only,
                        }
                if manual_ok and reduce_only:
                    try:
                        terms = await manual_market.manual_execution_terms(
                            self.connector, base_symbol, min_notional)
                        step_size = Decimal(str(terms["rules"]["step"]))
                        manual_terms = {
                            "price": qty_price,
                            "price_tick": Decimal(str(terms["rules"]["tick_size"])),
                            "taker_rate": Decimal(str(terms["taker_rate"])),
                        }
                    except Exception as error:
                        return {
                            "status": "SKIPPED",
                            "message": f"Manual reduction terms unavailable; no order: {error}",
                            "type": pos_side, "symbol": symbol, "side": side,
                            "qty": 0.0, "price": 0.0, "commission": 0.0,
                            "trade_pnl": 0.0, "financials_confirmed": False,
                            "execution_pending": False, "reduce_only": reduce_only,
                        }
                if manual_ok:
                    try:
                        manual_market.reverify_manual_increase_admission(
                            manual_market_admission, self.connector, base_symbol, action=action)
                    except Exception as error:
                        return {
                            "status": "SKIPPED",
                            "message": f"Manual admission recheck failed; no order: {error}",
                            "type": pos_side, "symbol": symbol, "side": side,
                            "qty": 0.0, "price": 0.0, "commission": 0.0,
                            "trade_pnl": 0.0, "financials_confirmed": False,
                            "execution_pending": False, "reduce_only": reduce_only,
                        }
                    if (manual_precheck is not None
                            and time.time() - float(manual_precheck["book_fetched_at"])
                            > manual_market.BOOK_MAX_AGE_SEC):
                        return {
                            "status": "SKIPPED",
                            "message": "Manual increase fresh book expired before submit; zero orders",
                            "type": pos_side, "symbol": symbol, "side": side,
                            "qty": 0.0, "price": 0.0, "commission": 0.0,
                            "trade_pnl": 0.0, "financials_confirmed": False,
                            "execution_pending": False, "reduce_only": reduce_only,
                        }
                    client_order_id = action.get("client_order_id") or ("reb-" + uuid4().hex)
                    leg = None
                    try:
                        leg = await self.execute_manual_market_leg(
                            symbol=base_symbol, leg=pos_side, side=side,
                            qty=order_qty, step_size=step_size, min_notional=min_notional,
                            client_order_id=client_order_id, price=manual_terms["price"],
                            price_tick=manual_terms["price_tick"],
                            expected_taker_rate=manual_terms["taker_rate"],
                            reduce_only=reduce_only)
                    except Exception as error:
                        leg = {"status": "UNKNOWN",
                               "message": f"Manual MARKET execution failed; no repeat: {error}"}
                    if isinstance(leg, dict) and leg.get("status") == "SKIPPED":
                        return {
                            "status": "SKIPPED",
                            "message": leg.get("message") or "Manual MARKET bounds refused; zero orders",
                            "type": pos_side, "symbol": symbol, "side": side,
                            "qty": 0.0, "price": 0.0, "commission": 0.0,
                            "trade_pnl": 0.0, "financials_confirmed": False,
                            "execution_pending": False, "reduce_only": reduce_only,
                        }
                    if not isinstance(leg, dict) or leg.get("status") != "CONFIRMED":
                        return {
                            "status": "UNKNOWN",
                            "message": ((leg or {}).get("message")
                                        if isinstance(leg, dict) else None)
                                       or "Manual MARKET outcome unconfirmed; no repeat",
                            "type": pos_side, "symbol": symbol, "side": side,
                            "qty": 0.0, "price": 0.0, "commission": 0.0,
                            "trade_pnl": 0.0, "financials_confirmed": False,
                            "execution_pending": True, "reduce_only": reduce_only,
                            "client_order_id": client_order_id,
                        }
                    try:
                        fill = manual_market.validate_confirmed_fill_record(
                            leg, ticker=base_symbol, leg=pos_side,
                            expected_client_order_id=client_order_id,
                            expected_taker_rate=manual_terms["taker_rate"],
                            price_tick=manual_terms["price_tick"],
                            reduce_only=reduce_only)
                    except Exception as error:
                        return {
                            "status": "UNKNOWN",
                            "message": f"Manual MARKET receipt incompatible; no repeat: {error}",
                            "type": pos_side, "symbol": symbol, "side": side,
                            "qty": 0.0, "price": 0.0, "commission": 0.0,
                            "trade_pnl": 0.0, "financials_confirmed": False,
                            "execution_pending": True, "reduce_only": reduce_only,
                        }
                    payload = {
                        "status": "SUCCESS",
                        "type": pos_side, "symbol": symbol, "side": side,
                        "qty": fill["executed_qty"],
                        "price": fill["weighted_trade_price"],
                        "quote": fill["quote"],
                        "avg_price": fill["avg_price"],
                        "weighted_trade_price": fill["weighted_trade_price"],
                        "commission": fill["commission"],
                        "trade_pnl": fill["realized_pnl"],
                        "reduce_only": reduce_only,
                        "execution_id": f"binance:{base_symbol}:{fill['order_id']}",
                        "execution_pending": False,
                        "financials_confirmed": True,
                        "partial": bool(fill.get("partial")),
                        "reported_status": fill.get("reported_status"),
                        "trade_ids": fill["trade_ids"],
                    }
                    if manual_precheck is not None:
                        payload["manual_precheck"] = manual_precheck
                    return payload

                # Existing separate direct reduce-only close path (live_close/funding); unchanged.
                if self.connector.client is None:
                    await self.connector.verify_connection()

                res = await self.execute_market_order(
                    symbol=base_symbol, qty=order_qty, side=side, step_size=step_size,
                    reduce_only=reduce_only, position_side=pos_side, min_notional=min_notional, price=qty_price,
                    **({"client_order_id": action["client_order_id"]} if action.get("client_order_id") else {})
                )

                # Initialize defaults (fixes UnboundLocalError when res status is not SUCCESS)
                trade_pnl = Decimal('0.0')
                commission = Decimal('0.0')

                if res["status"] in ["SUCCESS", "SUCCESS_LIMIT", "SUCCESS_FALLBACK"]:
                    # Берем строго то, что исполнила биржа
                    executed_qty = res.get("executed_qty", Decimal('0.0'))
                    avg_price = res.get("avg_price", qty_price)
                    trade_pnl = res.get("realized_pnl", Decimal('0.0'))
                    commission = res.get("commission", Decimal('0.0'))

                    if executed_qty == 0:
                        return {
                            "type": pos_side, "symbol": symbol, "side": side, "qty": 0.0,
                            "status": "ERROR", "message": "Fact executed qty is zero",
                            "trade_pnl": 0.0, "commission": 0.0
                        }

                    payload = {
                        "type": pos_side,
                        "symbol": symbol,
                        "side": side,
                        "qty": float(executed_qty),
                        "execution_id": (f"binance:{base_symbol}:{res.get('result', {}).get('orderId')}"
                                         if res.get('result', {}).get('orderId') is not None else None),
                        "price": float(avg_price),
                        "status": "SUCCESS",
                        "execution_pending": (not limit_enabled and res.get("result", {}).get("status") != "FILLED"),
                        "financials_confirmed": res.get("financials_confirmed") is True,
                        "reduce_only": reduce_only,
                        "trade_pnl": float(trade_pnl),
                        "commission": float(commission)
                    }
                    if res.get("fills_separately_confirmed"):
                        payload["fills_separately_confirmed"] = True
                        payload["fills"] = res.get("fills")
                    if manual_precheck is not None:
                        payload["manual_precheck"] = manual_precheck
                    return payload
                
                return {
                    "type": pos_side,
                    "symbol": symbol,
                    "side": side,
                    "qty": float(res.get("executed_qty", Decimal('0.0'))),
                    "price": float(res.get("avg_price", qty_price)),
                    "status": res["status"],
                    "exec_res": res,
                    "reduce_only": reduce_only,
                    "trade_pnl": float(trade_pnl),
                    "commission": float(commission)
                }

    def _supports_capped_short_ioc(self):
        # A normal SELL limit supplies a floor, not a ceiling. Both parts
        # of this adapter contract are required; never fall back to SELL IOC.
        return all(callable(getattr(type(self.connector), name, None)) for name in (
            "short_ioc_price_cap", "place_price_and_fee_bounded_short_ioc",
            "ioc_commission_bound", "place_fee_bounded_ioc_order", "place_ioc_order",
        ))

    async def _execute_cash_ioc(self, action, symbol, leg, side, reduce_only, qty, config, wallet, min_notional):
        if not callable(getattr(type(self.connector), "place_ioc_order", None)):
            return {"status": "SKIPPED", "message": "Adapter does not support bounded IOC execution"}
        if leg not in ("LONG", "SHORT") or bool(action.get("is_reduction")) != reduce_only:
            return {"status": "SKIPPED", "message": "Invalid CASH order direction"}
        capped_short = side == "SELL" and not reduce_only
        if capped_short and not self._supports_capped_short_ioc():
            return {"status": "SKIPPED", "message": "SHORT increase needs an upper execution-price bound"}
        if (not callable(getattr(type(self.connector), "ioc_commission_bound", None))
                or not callable(getattr(type(self.connector), "place_fee_bounded_ioc_order", None))):
            return {"status": "SKIPPED", "message": "Adapter cannot enforce an IOC commission bound"}
        try:
            exchange_info = await self.connector.get_exchange_info()
            instrument = next(row for row in exchange_info["symbols"] if row["symbol"] == symbol)
            if (instrument["quoteAsset"] != "USDT" or instrument["marginAsset"] != "USDT"
                    or "LIMIT" not in instrument["orderTypes"] or "IOC" not in instrument["timeInForce"]):
                return {"status": "SKIPPED", "message": "Instrument does not support USDT IOC execution"}
            filters = {row["filterType"]: row for row in instrument["filters"]}
            tick = Decimal(filters["PRICE_FILTER"]["tickSize"])
            step = Decimal(filters["LOT_SIZE"]["stepSize"])
            fee = Decimal(str(await self.connector.ioc_commission_bound(symbol)))
            if not fee.is_finite() or not 0 <= fee < 1:
                raise ValueError("Invalid enforced commission bound")
            book = await self.connector.get_order_book(symbol, limit=5)
            quote = Decimal(book["asks" if side == "BUY" else "bids"][0][0])
            lev = Decimal(str(config.get("targets", {}).get(f"BASE_{leg}", {}).get(
                "leverage", action.get("leverage", 1))))
            if not all(value.is_finite() and value > 0 for value in (tick, step, quote, lev, qty)):
                raise ValueError("Invalid CASH order bounds")
            price = (quote / tick).to_integral_value(rounding="ROUND_FLOOR" if side == "BUY" else "ROUND_CEILING") * tick
            if price <= 0:
                raise ValueError("Invalid IOC price")
            cap = None
            if capped_short:
                cap = Decimal(str(await self.connector.short_ioc_price_cap(symbol)))
                if not cap.is_finite() or cap < price:
                    raise ValueError("Invalid SHORT execution-price ceiling")
            if reduce_only:
                entry = Decimal(str(wallet.get(f"{leg.lower()}_entry_price", 0)))
                if not entry.is_finite() or entry <= 0:
                    raise ValueError("Unconfirmed reduction entry price")
                # For a LONG reduction the net derivative in price is 1 - fee.
                unit_cost = price * fee - entry / lev - (price - entry) * (1 if leg == "LONG" else -1)
            else:
                debit_price = cap if capped_short else price
                unit_cost = debit_price / lev + debit_price * fee
            budget = action["cash_budget"]
            if unit_cost > 0:
                qty = min(qty, budget / unit_cost)
            qty = (qty / step).to_integral_value(rounding="ROUND_FLOOR") * step
            if budget < 0 or qty <= 0 or qty * unit_cost > budget or qty * price < min_notional:
                return {"status": "SKIPPED", "message": "No affordable IOC quantity"}
        except (KeyError, IndexError, TypeError, ValueError, InvalidOperation, StopIteration) as error:
            return {"status": "SKIPPED", "message": f"Unverified IOC bounds: {error}"}

        client_id = action.get("client_order_id") or "reb-" + uuid4().hex
        if capped_short:
            order = await self.connector.place_price_and_fee_bounded_short_ioc(
                symbol, qty, price, cap, client_id, fee)
        else:
            order = await self.connector.place_fee_bounded_ioc_order(
                symbol, side, qty, price, leg, client_id, fee)
        executed = Decimal(order["executedQty"])
        terminal = order.get("status") in {"FILLED", "EXPIRED", "EXPIRED_IN_MATCH", "CANCELED"}
        if executed == 0 and terminal:
            return {"status": "NO_ORDER", "message": "IOC completed without a fill"}
        if not executed.is_finite() or not 0 < executed <= qty:
            return {"status": "ERROR", "message": "Unconfirmed IOC quantity"}
        order_id = order["orderId"]
        avg_price = Decimal(order["avgPrice"])
        if not avg_price.is_finite() or avg_price <= 0:
            return {"status": "ERROR", "message": "Unconfirmed IOC execution price"}
        try:
            trades = await self.connector.get_order_trades(symbol, order_id)
        except Exception:
            logger.exception("Could not confirm IOC financials for %s order %s", symbol, order_id)
            trades = []
        confirmed = financials_confirmed(trades, executed)
        commission = sum(Decimal(str(t["commission"])) for t in trades) if confirmed else Decimal(0)
        bound_breach = ((avg_price > price if side == "BUY" else avg_price < price)
                        or (capped_short and avg_price > cap)
                        or commission > executed * avg_price * fee)
        return {
            "status": "SUCCESS", "type": leg, "symbol": f"{symbol}_{leg}", "side": side,
            "execution_id": f"binance:{symbol}:{order_id}", "reduce_only": reduce_only,
            "qty": json_decimal(executed), "price": json_decimal(avg_price), "execution_pending": not terminal,
            "financials_confirmed": confirmed, "cash_bound_breach": bound_breach,
            "trade_pnl": json_decimal(sum(Decimal(str(t["realizedPnl"])) for t in trades)) if confirmed else 0,
            "commission": json_decimal(commission),
        }

    async def execute_actions(self, actions: List[Dict[str, Any]], price: float, paper_mode: bool = True, portfolio_cfg: Optional[Dict[str, Any]] = None, step_sizes: Optional[Dict[str, float]] = None, paper_state: Optional[Dict] = None, cash_budget: Optional[Decimal] = None, initial_build: bool = False, virtual_balance: Decimal = Decimal("0"), real_increase_allowed: bool = True, real_reduction_allowed: bool = True, manual_market_admission: Optional[Dict] = None) -> List[Dict[str, Any]]:
        """
        Execute reductions first, then use confirmed net proceeds for additions.
        """
        if not actions:
            return []

        bounded_ioc = self._supports_capped_short_ioc()
        if not paper_mode and initial_build:
            initial_shorts = [a for a in actions if a.get("position_side") == "SHORT"
                              and not a.get("is_reduction")]
            if initial_shorts:
                try:
                    if not self._supports_capped_short_ioc():
                        raise ValueError("No bounded adapter")
                    for short in initial_shorts:
                        symbol = short.get("base_symbol") or short["symbol"].split("_")[0]
                        cap = Decimal(str(await self.connector.short_ioc_price_cap(symbol)))
                        book = await self.connector.get_order_book(symbol, limit=5)
                        bid = Decimal(str(book["bids"][0][0]))
                        if not cap.is_finite() or not bid.is_finite() or not 0 < bid <= cap:
                            raise ValueError("Unverified initial SHORT bound")
                except Exception:
                    return [{"status": "SKIPPED", "message": "Initial hedge needs a bounded SHORT increase"}
                            for action in actions]

        # Surplus-First Doctrine: Execute SELLs (reductions) before BUYs (expansions)
        reductions = [a for a in actions if a.get("is_reduction")]
        expansions = [a for a in actions if not a.get("is_reduction")]
        expansions.sort(key=lambda action: action.get('key') == 'VIRTUAL')

        # Mapping for result tracking to maintain original order
        results_map = {}

        batch_state = deepcopy(paper_state) if paper_state is not None else {}
        if paper_mode and paper_state is not None:
            validate_paper_positions(batch_state)
        budget = Decimal(str(cash_budget)) if cash_budget is not None else Decimal('0')
        if not budget.is_finite():
            raise ValueError("Execution CASH budget must be finite")
        virtual_balance = validate_virtual_balance(virtual_balance)
        opening_cash_invalid = budget < 0
        batch_halt = None
        for action in reductions + expansions:
            if batch_halt:
                results_map[id(action)] = {"status": "SKIPPED", "message": batch_halt}
                continue
            approved = dict(action)
            virtual = action.get("type") == "VIRTUAL_ORDER"
            action_base = action.get("base_symbol") or action.get("symbol", "").split("_")[0]
            manual_ok = False
            if not paper_mode and not virtual and manual_market_admission is not None:
                from core import manual_market
                manual_ok = manual_market.admission_valid(
                    manual_market_admission, self.connector, action_base)
            if not paper_mode and not virtual:
                reducing = bool(action.get("is_reduction"))
                allowed_capability = bounded_ioc or manual_ok
                if not reducing and not (real_increase_allowed and allowed_capability):
                    results_map[id(action)] = {
                        "status": "SKIPPED",
                        "message": "REAL exposure increase blocked by capability prohibition"}
                    continue
                if reducing and not (real_reduction_allowed and allowed_capability):
                    results_map[id(action)] = {
                        "status": "SKIPPED",
                        "message": "REAL reduction requires bounded adapter contract or exact-owner close path"}
                    continue
                if cash_budget is None:
                    results_map[id(action)] = {"status": "SKIPPED", "message": "Missing REAL CASH budget"}
                    continue
                approved["cash_budget"] = budget
            leg = action.get("position_side", "LONG")
            symbol = action_base
            lev = Decimal(str((portfolio_cfg or {}).get("targets", {}).get(f"BASE_{leg}", {}).get("leverage", action.get("leverage", 1))))
            if virtual:
                lev = Decimal('1')
            if virtual and action.get("is_reduction"):
                release = min(abs(Decimal(str(action["diff_usdt"]))), virtual_balance)
                if release <= 0:
                    results_map[id(action)] = {"status": "SKIPPED", "message": "No VIRTUAL balance to release"}
                    continue
                approved["diff_usdt"] = -release
            if not action.get("is_reduction"):
                if opening_cash_invalid or profit_budget.ledger(batch_state)["blocked"] or budget <= 0:
                    results_map[id(action)] = {"status": "SKIPPED", "message": "Insufficient confirmed CASH"}
                    continue
                if paper_mode or virtual:
                    fill_ratio = 1 + PAPER_SLIPPAGE_RATE if leg == 'LONG' else 1 - PAPER_SLIPPAGE_RATE
                    requested = abs(Decimal(str(action["diff_usdt"])))
                    approved["diff_usdt"] = (funded_virtual_designation(requested, budget) if virtual else
                                             min(requested, budget / (fill_ratio * (1 / lev + PAPER_COMMISSION_RATE))))
                    approved["approved_usdt"] = approved["diff_usdt"]
                    if approved["diff_usdt"] <= 0:
                        message = ("VIRTUAL designation below accounting resolution" if virtual else
                                   "Insufficient confirmed CASH")
                        results_map[id(action)] = {"status": "SKIPPED", "message": message}
                        continue
                    if not virtual:
                        minimum = Decimal(str((portfolio_cfg or {}).get("min_notional_usdt", 6.0)))
                        if approved["diff_usdt"] < minimum <= requested:
                            results_map[id(action)] = {
                                "status": "SKIPPED", "message": "Insufficient confirmed CASH",
                                "cash_budget": str(budget), "requested_usdt": str(requested),
                                "approved_usdt": str(approved["diff_usdt"]), "min_notional_usdt": str(minimum),
                            }
                            continue
            try:
                result = await self._execute_single_action(
                    approved, price, paper_mode, portfolio_cfg or {}, step_sizes or {},
                    batch_state, None,
                    manual_market_admission=(manual_market_admission if manual_ok else None))
            except Exception as exc:
                result = {"status": "ERROR", "message": str(exc)}
            results_map[id(action)] = result
            if result.get("cash_bound_breach"):
                batch_halt = "IOC fill exceeded its price or commission bound"
            if not paper_mode and not virtual and (
                    result.get("status") == "ERROR" or result.get("execution_pending")
                    or (result.get("status") == "SUCCESS" and result.get("financials_confirmed") is not True)):
                batch_halt = "Unconfirmed IOC execution"
            if result.get("status") not in ("SUCCESS", "SUCCESS_LIMIT", "SUCCESS_FALLBACK"):
                continue
            if virtual:
                transfer = Decimal(str(result["diff_usdt"]))
                approved_transfer = Decimal(str(approved["diff_usdt"]))
                if not transfer.is_finite() or not min(0, approved_transfer) <= transfer <= max(0, approved_transfer):
                    results_map[id(action)] = {"status": "ERROR", "message": "VIRTUAL fill exceeds its approved transfer"}
                    continue
                if transfer and profit_budget.record_fill(batch_state, result, lev, initial_build):
                    virtual_balance += transfer
                    budget -= transfer
                continue
            qty = Decimal(str(result.get("qty", 0)))
            pnl = Decimal(str(result.get("trade_pnl", 0)))
            fee = Decimal(str(result.get("commission", 0)))
            reducing = result.get("reduce_only")
            leg = result.get("type", leg)
            pos_key = result.get("symbol", f"{symbol}_{leg}")
            entry_key = f"{leg.lower()}_entry_price"
            entry = Decimal(str(batch_state.get(entry_key, 0)))
            fill_price = Decimal(str(result.get("price", price)))
            cash_delta = pnl - fee + qty * (entry if reducing else -fill_price) / lev
            if paper_state is not None and qty > 0:
                old_qty = Decimal(str(batch_state["positions"].get(pos_key, 0)))
                new_qty = old_qty - qty if reducing else old_qty + qty
                if not new_qty.is_finite() or new_qty < 0:
                    raise ValueError(f"Invalid {'PAPER' if paper_mode else 'REAL'} fill quantity")
                if paper_mode:
                    wallet_balance = Decimal(str(batch_state.get("balance", 0)))
                    next_balance = float(wallet_balance + pnl - fee)
                    next_qty = float(new_qty)
                    old_entry = entry if entry > 0 else Decimal(str(price))
                    next_entry = old_entry if reducing else (old_qty * old_entry + qty * fill_price) / new_qty
                    next_entry = float(next_entry) if next_qty else 0.0
                    # Match the persisted wallet, including float round-trips at the zero boundary.
                    cash_delta = (Decimal(str(next_balance)) - wallet_balance
                                  + old_qty * old_entry / lev
                                  - Decimal(str(next_qty)) * Decimal(str(next_entry)) / lev)
            if paper_mode and cash_budget is not None and cash_delta < 0 and budget + cash_delta < 0:
                message = "Reduction would exhaust CASH" if reducing else "Addition would exhaust CASH"
                results_map[id(action)] = {"status": "SKIPPED", "message": message}
                continue
            if not profit_budget.record_fill(batch_state, result, lev, initial_build, require_confirmed=not paper_mode):
                continue
            if paper_state is not None and qty > 0:
                if paper_mode:
                    batch_state["positions"][pos_key] = next_qty
                    batch_state[entry_key] = next_entry
                    batch_state["balance"] = next_balance
                else:
                    batch_state["positions"][pos_key] = str(new_qty)
            if not profit_budget.ledger(batch_state)["blocked"]:
                budget += cash_delta
            if cash_budget is not None and cash_delta < 0 and budget < 0:
                batch_halt = "Confirmed fill exhausted CASH"
                logger.error("Execution exhausted CASH; blocking remaining actions")

        # Dead-Leg Watchtower: detect asymmetric failures between paired legs
        ordered_results = [results_map[id(action)] for action in actions]
        self._detect_dead_legs(actions, ordered_results)
        return ordered_results

    def _detect_dead_legs(self, actions: List[Dict[str, Any]], results: List[Dict[str, Any]]) -> None:
        """Inspect paired execution outcomes and flag unhedged dead-leg states."""
        by_pair: Dict[str, Dict[str, Any]] = {}
        for action, res in zip(actions, results):
            if action.get("type") == "VIRTUAL_ORDER":
                continue
            base = action.get("base_symbol") or (action.get("symbol", "").split("_")[0])
            leg = action.get("position_side", "LONG")
            status = res.get("status")
            is_success = status in ("SUCCESS", "SUCCESS_LIMIT", "SUCCESS_FALLBACK")
            by_pair.setdefault(base, {})[leg] = {"success": is_success, "status": status, "result": res}

        for base, legs in by_pair.items():
            if "LONG" in legs and "SHORT" in legs:
                long_ok = legs["LONG"]["success"]
                short_ok = legs["SHORT"]["success"]
                if long_ok != short_ok:
                    failed_leg = "SHORT" if long_ok else "LONG"
                    success_leg = "LONG" if long_ok else "SHORT"
                    logger.critical(
                        f"🚨 [DEAD-LEG DETECTED] Asymmetric execution on {base}: "
                        f"{success_leg} succeeded but {failed_leg} failed ({legs[failed_leg]['status']}). "
                        f"Unhedged exposure risk active!"
                    )
                    legs[failed_leg]["result"]["dead_leg_detected"] = True
                    legs[success_leg]["result"]["dead_leg_detected"] = True
