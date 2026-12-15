"""Исполнение ордеров на Binance Futures (Hedge Mode)."""
import logging
import asyncio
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
            
            result = await asyncio.to_thread(
                self.connector.futures_client.futures_create_order,
                **params
            )

            # Извлекаем реальный исполненный объем из ответа биржи
            order_id = result.get("orderId")
            executed_qty = Decimal(str(result.get("executedQty", "0.0")))
            avg_price = Decimal(str(result.get("avgPrice", "0.0")))
            
            # [POLLING] Если Бинанс вернул 0 (бывает при задержках в ядре)
            if executed_qty == 0 and order_id:
                logger.info(f"Market order {order_id} initial fill is 0. Polling status...")
                for _ in range(5):
                    await asyncio.sleep(0.3)
                    status = await self.connector.get_order_status(symbol, order_id)
                    result.update(status)
                    executed_qty = Decimal(str(status.get("executedQty", "0.0")))
                    avg_price = Decimal(str(status.get("avgPrice", "0.0")))
                    if executed_qty > 0: break

            if avg_price == 0 and executed_qty > 0:
                avg_price = price

            logger.info(f"Order EXECUTED on Binance: {side} {str_qty} {symbol} ({position_side}) | Fact Qty: {executed_qty}")

            if executed_qty == 0:
                return {"status": "ERROR", "message": f"Binance executed 0.0 contracts for order {order_id}", "result": result, "trade_pnl": 0.0, "commission": 0.0}

            # --- REAL TRADE DATA SYNC ---
            # Fetch actual trades to get real realized PnL and commission
            real_pnl = Decimal('0.0')
            real_commission = Decimal('0.0')
            trades = []
            try:
                # Даем бирже время на расчет трейдов
                await asyncio.sleep(0.5)
                trades = await self.connector.get_order_trades(symbol, order_id)
                for t in trades:
                    real_pnl += Decimal(str(t.get("realizedPnl", "0.0")))
                    real_commission += Decimal(str(t.get("commission", "0.0")))
                logger.info(f"Realized data for {symbol} Order {order_id}: PnL={float(real_pnl):+.4f}, Commission={float(real_commission):.4f}")
            except Exception as e:
                logger.warning(f"Could not fetch trade details for {symbol} {order_id}: {e}")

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
            
            order = await self.connector.place_limit_maker_order(**params)

            order_id = order["orderId"]
            logger.info(f"Limit order placed: {order_id}")

            # 4. Ждём исполнения
            filled_qty = Decimal('0.0')
            avg_fill_price = Decimal('0.0')

            for _ in range(timeout_sec):
                await asyncio.sleep(1)
                status = await self.connector.get_order_status(symbol, order_id)
                filled_qty = Decimal(str(status.get("executedQty", 0)))
                avg_fill_price = Decimal(str(status.get("avgPrice", 0))) if status.get("avgPrice") else avg_fill_price

                if status["status"] == "FILLED":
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
                    except: pass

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

            # 5. Timeout — отменяем и добиваем market
            logger.warning(f"Limit order timeout ({timeout_sec}s). Cancelling and fallback to market.")
            await self.connector.cancel_order(symbol, order_id)

            # Добиваем остаток market-ордером
            remaining_qty = qty - filled_qty
            if remaining_qty > 0 and fuse_gate and reduce_only:
                # Mandatory live re-confirmation before crossing the spread: a reduction reaches
                # the market fallback only when closing is confirmed profitable at taker prices;
                # missing rate/book/depth => unconfirmed => remainder skipped, filled limit part kept
                entry = Decimal(str(fuse_gate.get("entry_price", 0)))
                raw_fee = fuse_gate.get("taker_fee")
                taker_fee = Decimal(str(raw_fee)) if raw_fee is not None else None
                px = None
                try:
                    fresh = await self.connector.get_order_book(symbol, limit=5)
                    book_side = "bids" if side == "SELL" else "asks"
                    px = book_vwap([(Decimal(str(p)), Decimal(str(q))) for p, q in fresh.get(book_side, [])],
                                   remaining_qty)
                except Exception:
                    px = None
                # shortcut: book re-fetched inside this call, so snapshot age is structurally ~0
                confirmed = entry > 0 and taker_fee is not None and Decimal('0') <= taker_fee < 1 and px is not None
                if side == "SELL":
                    profitable = confirmed and px * (Decimal('1') - taker_fee) > entry
                else:
                    profitable = confirmed and px * (Decimal('1') + taker_fee) < entry
                if not profitable:
                    logger.warning(f"FUSE pre-fallback gate: {side} {symbol} close unconfirmed or unprofitable; market remainder skipped")
                    remaining_qty = Decimal('0')
            market_pnl = Decimal('0.0')
            market_comm = Decimal('0.0')
            market_financials_confirmed = True
            total_executed = filled_qty
            
            if remaining_qty > 0:
                if (abs(remaining_qty) * mid_price) >= min_notional:
                    market_result = await self.execute_market_order(
                        symbol=symbol, qty=remaining_qty, side=side, step_size=Decimal('0'),
                        position_side=position_side, min_notional=min_notional, price=mid_price
                    )
                    if market_result["status"] == "SUCCESS":
                        market_financials_confirmed = market_result.get("financials_confirmed") is True
                        total_executed += Decimal(str(market_result["executed_qty"]))
                        market_pnl = Decimal(str(market_result["realized_pnl"]))
                        market_comm = Decimal(str(market_result["commission"]))

            limit_pnl = Decimal('0.0')
            limit_comm = Decimal('0.0')
            trades = []
            if filled_qty > 0:
                try:
                    await asyncio.sleep(0.3)
                    trades = await self.connector.get_order_trades(symbol, order_id)
                    for t in trades:
                        limit_pnl += Decimal(str(t.get("realizedPnl", "0.0")))
                        limit_comm += Decimal(str(t.get("commission", "0.0")))
                except: pass

            return {
                "status": "SUCCESS_FALLBACK",
                "executed_qty": total_executed,
                "realized_pnl": limit_pnl + market_pnl,
                "commission": limit_comm + market_comm,
                "financials_confirmed": (market_financials_confirmed and
                    (filled_qty == 0 or financials_confirmed(trades, filled_qty))),
                # orderId: stable execution identity for the fill-receipt journal
                "result": order
            }

        except Exception as e:
            logger.error(f"Limit+Fallback FAILED: {e}")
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

    async def _execute_single_action(self, action: Dict[str, Any], price: float, paper_mode: bool, portfolio_cfg: Dict[str, Any], step_sizes: Dict[str, float], paper_state: Optional[Dict] = None, mid_prices: Optional[Dict[str, Decimal]] = None) -> Dict[str, Any]:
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
            async with self.semaphore:
                if "cash_budget" in action:
                    return await self._execute_cash_ioc(
                        action, base_symbol, pos_side, side, reduce_only, order_qty,
                        portfolio_cfg, paper_state, min_notional,
                    )

                # Обеспечиваем инициализацию коннектора
                if self.connector.client is None:
                    await self.connector.verify_connection()

                # Обеспечиваем, что используем настройки из актуального конфига
                limit_enabled, limit_offset, limit_timeout = self.get_limit_order_params(portfolio_cfg)
                if limit_enabled:
                    res = await self.execute_limit_with_fallback(
                        symbol=base_symbol, qty=order_qty, side=side, step_size=step_size,
                        reduce_only=reduce_only, position_side=pos_side, offset_pct=limit_offset,
                        timeout_sec=limit_timeout, min_notional=min_notional, price=qty_price,
                        fuse_gate=portfolio_cfg.get("fuse_gate", {}).get(pos_side)
                    )
                else:
                    # Передаем Decimal напрямую без кастинга во float!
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

                    return {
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

    async def execute_actions(self, actions: List[Dict[str, Any]], price: float, paper_mode: bool = True, portfolio_cfg: Optional[Dict[str, Any]] = None, step_sizes: Optional[Dict[str, float]] = None, paper_state: Optional[Dict] = None, cash_budget: Optional[Decimal] = None, initial_build: bool = False, virtual_balance: Decimal = Decimal("0")) -> List[Dict[str, Any]]:
        """
        Execute reductions first, then use confirmed net proceeds for additions.
        """
        if not actions:
            return []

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

        if portfolio_cfg:
            portfolio_cfg["limit_order_enabled"] = False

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
            if not paper_mode and not virtual:
                if cash_budget is None:
                    results_map[id(action)] = {"status": "SKIPPED", "message": "Missing REAL CASH budget"}
                    continue
                approved["cash_budget"] = budget
            leg = action.get("position_side", "LONG")
            symbol = action.get("base_symbol") or action.get("symbol", "").split("_")[0]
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
                result = await self._execute_single_action(approved, price, paper_mode, portfolio_cfg or {}, step_sizes or {}, batch_state, None)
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
