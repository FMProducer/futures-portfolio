import os
import asyncio
import logging
import time
from typing import Dict, List, Callable, Any

from binance.client import Client
from binance.exceptions import BinanceAPIException
import requests.exceptions
from core.direct_network import configure_session
from core.bank_pilot_roles import SDKCapability, require_scope, AuthorityError

logger = logging.getLogger(__name__)

class BinanceConnectorMock:
    def __init__(self, *args, **kwargs):
        from unittest.mock import MagicMock
        self.client = MagicMock()
        self.futures_client = self.client
    async def get_exchange_info(self): return {"symbols": []}
    async def get_hedge_mode(self): return True
    async def set_leverage(self, *args): pass
    async def set_margin_type(self, *args): pass
    async def get_mark_prices(self, tickers): return {t: 60000.0 for t in tickers}
    async def get_positions(self): return {}
    async def get_order_book(self, symbol, limit=20):
        return {"bids": [["60000", "1"]], "asks": [["60001", "1"]], "_fetched_at": time.time()}
    async def get_commission_rates(self, symbol):
        return {"makerCommissionRate": "0.0002", "takerCommissionRate": "0.0004"}
    async def get_margin_ratio(self): return {"margin_ratio": 10.0}
    async def get_conditional_orders(self): return []
    async def verify_connection(self): pass

# Подмена URL на уровне класса для обхода блокировок в РФ (до инициализации)
Client.API_URL = 'https://api1.binance.com/api'
Client.FUTURES_URL = 'https://fapi.binance.com/fapi'

def retry_on_network_error(retries: int = 3, delay: float = 2.0):
    """Декоратор для повторных попыток при сетевых ошибках."""
    def decorator(func: Callable):
        async def wrapper(*args, **kwargs):
            last_err = None
            for attempt in range(retries):
                try:
                    return await func(*args, **kwargs)
                except (requests.exceptions.RequestException, 
                        requests.exceptions.ProxyError,
                        requests.exceptions.ConnectionError) as e:
                    last_err = e
                    if attempt < retries - 1:
                        logger.warning(f"Network error in {func.__name__} (attempt {attempt+1}/{retries}): {e}. Retrying in {delay}s...")
                        await asyncio.sleep(delay)
                    else:
                        logger.error(f"Max retries reached for {func.__name__}. Last error: {e}")
                except BinanceAPIException as e:
                    last_err = e
                    # Do not retry on client-side errors (except 429 Rate Limit and -1021 Timestamp)
                    if e.status_code and 400 <= e.status_code < 500 and e.status_code != 429 and e.code != -1021:
                        logger.error(f"Fatal Binance API Error in {func.__name__}: {e}. Aborting retry.")
                        raise e

                    if attempt < retries - 1:
                        logger.warning(f"Network error in {func.__name__} (attempt {attempt+1}/{retries}): {e}. Retrying in {delay}s...")
                        await asyncio.sleep(delay)
                    else:
                        logger.error(f"Max retries reached for {func.__name__}. Last error: {e}")
            raise last_err
        return wrapper
    return decorator

class BinanceConnector:
    def __init__(self, api_key: str = None, secret_key: str = None, testnet: bool = True, base_ticker: str = "BTCUSDT", *, purpose="READ_ONLY"):
        if purpose not in {"READ_ONLY", "REAL", "PAPER_PUBLIC"}: raise ValueError("invalid connector purpose")
        if purpose=="PAPER_PUBLIC" and (api_key is not None or secret_key is not None):
            raise AuthorityError("PAPER public connector refuses supplied credentials")
        if purpose=="REAL": require_scope()
        self.purpose=purpose
        self.testnet = testnet
        self.base_ticker = base_ticker
        self.api_key = api_key
        self.secret_key = secret_key
        self.client = None
        self.futures_client = None

    async def verify_connection(self):
        """Явная проверка связи перед началом работы бота."""
        if self.client is None:
            if self.purpose=="PAPER_PUBLIC" and (self.api_key is not None or self.secret_key is not None):
                raise AuthorityError("PAPER public connector refuses supplied credentials")
            def _init_client():
                # Настройка сессии: отключаем доверие к системному окружению (прокси)
                requests_params = {
                    'proxies': {'http': None, 'https': None},
                    'timeout': 15
                }

                if self.testnet:
                    client = Client(self.api_key, self.secret_key, testnet=True, requests_params=requests_params, ping=False)
                else:
                    client = Client(self.api_key, self.secret_key, testnet=False, requests_params=requests_params, ping=False)
                    # Дополнительная проверка, что URL подменились
                    client.API_URL = 'https://api1.binance.com/api'
                    client.FUTURES_URL = 'https://fapi.binance.com/fapi'

                # recvWindow=30000 покрывает clock drift до ±30s
                # Отказались от timestamp_offset (14 Jul 2026) — сырой requests.get()
                # через прокси давал невалидный offset, ломая реальных ботов (-1021)
                client.REQUEST_RECVWINDOW = 30000

                # Отключаем использование системных переменных в сессии requests
                client.session.trust_env = False
                configure_session(client.session)
                return client

            # Делегируем блокирующий вызов в отдельный поток (ping=False — без spot timeout)
            # SDK is only exposed through explicit read/effect allowlist.
            if self.purpose=="REAL": require_scope()
            import hashlib
            key=hashlib.sha256((str(bool(self.testnet))+":"+self.api_key).encode()).hexdigest() if self.api_key and self.api_key!="YOUR_API_KEY" else None
            self.client = SDKCapability(await asyncio.to_thread(_init_client), key if self.purpose=="REAL" else None,
                                        public_only=self.purpose=="PAPER_PUBLIC")
            self.futures_client = self.client

        # Проверка через futures endpoint (не spot!)
        await asyncio.to_thread(self.futures_client.futures_ping)

    @retry_on_network_error(retries=5, delay=3.0)
    async def get_positions(self) -> Dict[str, Dict]:
        """Получение фьючерсных позиций с разделением на LONG и SHORT, включая цену входа."""
        positions = await asyncio.to_thread(self.futures_client.futures_position_information)
        result = {}
        for pos in positions:
            qty = float(pos["positionAmt"])
            entry_price = float(pos.get("entryPrice", 0.0))
            side = pos["positionSide"] # LONG, SHORT or BOTH
            symbol = pos["symbol"]
            
            if qty != 0:
                key = f"{symbol}_{side}" if side != "BOTH" else symbol
                result[key] = {
                    "qty": qty,
                    "entry_price": entry_price
                }
        return result

    @retry_on_network_error(retries=5, delay=3.0)
    async def get_position_risk(self) -> Dict[str, Dict]:
        """
        Получение данных о риске ликвидации для каждой позиции.
        Работает только при ISOLATED margin (Binance не даёт liquidationPrice для CROSS).
        
        Returns:
            {
                "SYMBOL_LONG": {
                    "liq_price": float,       # Цена ликвидации
                    "distance_pct": float,     # Расстояние от текущей цены до ликвидации (%)
                    "unrealized_pnl": float,   # Нереализованный PnL (USDT)
                    "margin": float           # Изолированная маржа (USDT)
                },
                ...
            }
        """
        positions = await asyncio.to_thread(self.futures_client.futures_position_information)
        mark_prices_raw = await asyncio.to_thread(self.futures_client.futures_mark_price)
        if isinstance(mark_prices_raw, dict):
            mark_prices_raw = [mark_prices_raw]
        mark_price_map = {p["symbol"]: float(p["markPrice"]) for p in mark_prices_raw}

        result = {}
        for pos in positions:
            qty = float(pos["positionAmt"])
            if qty == 0:
                continue

            symbol = pos["symbol"]
            side = pos["positionSide"]
            key = f"{symbol}_{side}" if side != "BOTH" else symbol

            entry_price = float(pos.get("entryPrice", 0.0))
            liq_price = float(pos.get("liquidationPrice", 0.0))
            unrealized_pnl = float(pos.get("unrealizedProfit", 0.0))
            margin = float(pos.get("isolatedMargin", 0.0))
            mark_price = mark_price_map.get(symbol, entry_price)

            distance_pct = 0.0
            if liq_price > 0 and mark_price > 0:
                if side == "LONG" or (side == "BOTH" and qty > 0):
                    distance_pct = (mark_price - liq_price) / mark_price * 100.0
                elif side == "SHORT" or (side == "BOTH" and qty < 0):
                    distance_pct = (liq_price - mark_price) / mark_price * 100.0

            result[key] = {
                "liq_price": liq_price,
                "distance_pct": max(distance_pct, 0.0),
                "unrealized_pnl": unrealized_pnl,
                "margin": abs(margin)
            }
        return result

    @retry_on_network_error(retries=5, delay=3.0)
    async def get_futures_prices(self, tickers: List[str] = None) -> Dict[str, float]:
        """Получение фьючерсных цен (Last Price) для заданных тикеров."""
        prices = await asyncio.to_thread(self.futures_client.futures_symbol_ticker)
        if isinstance(prices, dict):
            prices = [prices]
        
        price_map = {t["symbol"]: float(t["price"]) for t in prices}
        if tickers is None:
            return price_map
        return {sym: price_map.get(sym) for sym in tickers}

    @retry_on_network_error(retries=5, delay=3.0)
    async def get_mark_prices(self, tickers: List[str] = None) -> Dict[str, float]:
        """Получение цен маркировки (Mark Price) для заданных тикеров."""
        prices = await asyncio.to_thread(self.futures_client.futures_mark_price)
        if isinstance(prices, dict):
            prices = [prices]
        
        price_map = {t["symbol"]: float(t["markPrice"]) for t in prices}
        if tickers is None:
            return price_map
        return {sym: price_map.get(sym) for sym in tickers}

    @retry_on_network_error(retries=5, delay=3.0)
    async def get_spot_prices(self, tickers: List[str] = None) -> Dict[str, float]:
        """Получение спот-цены для заданного тикера или всех тикеров."""
        if tickers is None:
            tickers = [self.base_ticker]
        
        prices = await asyncio.to_thread(self.client.get_all_tickers)
        result = {t["symbol"]: float(t["price"]) for t in prices}
        return {sym: result.get(sym.split('_')[0]) for sym in tickers}

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_exchange_info(self) -> Dict:
        return await asyncio.to_thread(self.futures_client.futures_exchange_info)

    @retry_on_network_error(retries=5, delay=3.0)
    async def get_futures_klines(self, symbol: str, interval: str, limit: int = 100) -> List[List]:
        return await asyncio.to_thread(self.futures_client.futures_klines, symbol=symbol, interval=interval, limit=limit)

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_usdt_account(self):
        info = await asyncio.to_thread(self.futures_client.futures_account)
        if info.get('multiAssetsMargin') is not False or info.get('canTrade') is not True:
            raise ValueError('REAL allocation requires a tradable single-asset USDT account')
        asset = next((a for a in info.get('assets', []) if a.get('asset') == 'USDT'), None)
        if asset is None:
            raise ValueError('Confirmed USDT account balance missing')
        return {'wallet': asset['walletBalance'], 'available': asset['availableBalance']}

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_open_orders(self):
        return await asyncio.to_thread(self.futures_client.futures_get_open_orders)

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_conditional_orders(self):
        return await asyncio.to_thread(self.futures_client.futures_get_open_algo_orders)

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_margin_ratio(self) -> Dict[str, float]:
        """Calculates margin coverage ratio (balance/maint) and native Binance ratio (maint/balance)."""
        account_info = await asyncio.to_thread(self.futures_client.futures_account)
        t_mb = float(account_info.get("totalMarginBalance", 0))
        t_mm = float(account_info.get("totalMaintMargin", 0))
        coverage_ratio = (t_mb / t_mm) if t_mm > 0 else float('inf')
        binance_ratio = (t_mm / t_mb) if t_mb > 0 else (float('inf') if t_mm > 0 else 0.0)
        return {
            "margin_ratio": coverage_ratio,
            "binance_margin_ratio": binance_ratio,
            "available_balance": float(account_info.get("availableBalance", 0)),
            "total_maint_margin": t_mm,
            "total_margin_balance": t_mb,
            "total_wallet_balance": float(account_info.get("totalWalletBalance", 0)),
            "liquidation_price": float(account_info.get("liquidationPrice", 0)) if account_info.get("liquidationPrice") else None
        }

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_hedge_mode(self) -> bool:
        """Проверка, включен ли Hedge Mode (True - включен, False - One-Way)."""
        mode_info = await asyncio.to_thread(self.futures_client.futures_get_position_mode)
        return mode_info.get("dualSidePosition", False)

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_free_balance(self) -> float:
        if self.purpose=="PAPER_PUBLIC":
            raise AuthorityError("PAPER public connector denies account balance")
        if not self.api_key or self.api_key == "YOUR_API_KEY":
            return 10000.0
        balances = await asyncio.to_thread(self.futures_client.futures_account_balance)
        usdt_balance = next((b["balance"] for b in balances if b["asset"] == "USDT"), 0.0)
        return float(usdt_balance)

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_bnb_balance(self) -> float:
        """Получение баланса BNB на фьючерсном аккаунте."""
        if self.purpose=="PAPER_PUBLIC":
            raise AuthorityError("PAPER public connector denies account balance")
        if not self.api_key or self.api_key == "YOUR_API_KEY":
            return 0.0
        balances = await asyncio.to_thread(self.futures_client.futures_account_balance)
        bnb_balance = next((b["balance"] for b in balances if b["asset"] == "BNB"), 0.0)
        return float(bnb_balance)

    async def set_leverage(self, symbol: str, leverage: int):
        """Установка плеча для символа."""
        return await asyncio.to_thread(
            self.futures_client.futures_change_leverage,
            symbol=symbol,
            leverage=leverage
        )

    async def set_margin_type(self, symbol: str, margin_type: str):
        """Установка типа маржи (ISOLATED или CROSS)."""
        try:
            return await asyncio.to_thread(
                self.futures_client.futures_change_margin_type,
                symbol=symbol,
                marginType=margin_type
            )
        except BinanceAPIException as e:
            # Если тип маржи уже установлен, Бинанс вернет ошибку -4046 "No need to change margin type"
            if "No need to change margin type" in str(e):
                return None
            raise e

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_order_book(self, symbol: str, limit: int = 20) -> Dict:
        """Получение стакана ордеров (глубина 5-1000 уровней)."""
        result = await asyncio.to_thread(
            self.futures_client.futures_order_book,
            symbol=symbol,
            limit=limit
        )
        # snapshot age is checkable only client-side: stamp every fetch
        result["_fetched_at"] = time.time()
        return result

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_commission_rates(self, symbol: str) -> Dict:
        """Фактические maker/taker-ставки аккаунта по символу (GET /fapi/v1/commissionRate)."""
        return await asyncio.to_thread(
            self.futures_client.futures_commission_rate,
            symbol=symbol
        )

    async def place_limit_order(self, symbol: str, side: str, qty: float, price: float,
                                position_side: str = "BOTH", reduce_only: bool = False,
                                time_in_force: str = "GTC") -> Dict:
        """
        Выставление лимитного ордера (Hedge Mode).
        """
        params = {
            "symbol": symbol,
            "side": side,
            "type": "LIMIT",
            "timeInForce": time_in_force,
            "quantity": abs(qty),
            "price": price,
            "positionSide": position_side
        }
        # Исключаем reduceOnly из параметров, так как в Hedge Mode он вызывает ошибку -1106
        # В режиме хеджирования достаточно указать side и positionSide
        
        result = await asyncio.to_thread(
            self.futures_client.futures_create_order,
            **params
        )
        return result

    async def place_ioc_order(self, symbol, side, qty, price, position_side, client_order_id):
        # A timed-out order may already have executed, so submit only once.
        return await asyncio.to_thread(
            self.futures_client.futures_create_order,
            symbol=symbol, side=side, type="LIMIT", timeInForce="IOC",
            quantity=format(qty, "f"), price=format(price, "f"), positionSide=position_side,
            newOrderRespType="RESULT", newClientOrderId=client_order_id,
        )

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_order_status(self, symbol: str, order_id: int) -> Dict:
        """Проверка статуса ордера."""
        return await asyncio.to_thread(
            self.futures_client.futures_get_order,
            symbol=symbol,
            orderId=order_id
        )

    async def cancel_order(self, symbol: str, order_id: int) -> Dict:
        """Отмена ордера."""
        return await asyncio.to_thread(
            self.futures_client.futures_cancel_order,
            symbol=symbol,
            orderId=order_id
        )

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_order_by_client_id(self, symbol: str, client_order_id: str) -> Dict:
        return await asyncio.to_thread(
            self.futures_client.futures_get_order,
            symbol=symbol, origClientOrderId=client_order_id)

    async def place_limit_maker_order(self, symbol: str, side: str, qty: float, price: float,
                                       position_side: str = "BOTH", reduce_only: bool = False) -> Dict:
        """
        Выставление POST-ONLY лимитного ордера (гарантия maker-комиссии).
        Если ордер не может быть maker — будет отклонён биржей.
        """
        result = await asyncio.to_thread(
            self.futures_client.futures_create_order,
            symbol=symbol,
            side=side,
            type="LIMIT_MAKER",
            quantity=abs(qty),
            price=price,
            positionSide=position_side
        )
        return result

    async def get_funding_income(self, symbol: str, start_ms: int, end_ms: int) -> List[Dict]:
        """Read complete bounded USDT funding history without changing accounting."""
        from decimal import Decimal

        if (not symbol or type(start_ms) is not int or type(end_ms) is not int
                or start_ms < 0 or end_ms < start_ms):
            raise ValueError("Invalid funding history window")
        pending, found, calls = [(start_ms, end_ms)], {}, 0
        while pending:
            lo, hi = pending.pop()
            calls += 1
            if calls > 128:
                raise ValueError("Funding request budget exceeded; narrow the window")
            rows = await asyncio.to_thread(
                self.futures_client.futures_income_history, symbol=symbol,
                incomeType="FUNDING_FEE", startTime=lo, endTime=hi, limit=1000)
            if not isinstance(rows, list) or len(rows) > 1000:
                raise ValueError("Invalid funding response")
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("Invalid funding row")
                amount = Decimal(str(row["income"]))
                timestamp, identity = row["time"], row["tranId"]
                if (row.get("symbol") != symbol or row.get("incomeType") != "FUNDING_FEE"
                        or row.get("asset") != "USDT" or not amount.is_finite()
                        or type(timestamp) is not int or not lo <= timestamp <= hi
                        or type(identity) is not int or identity <= 0):
                    raise ValueError("Invalid funding identity, amount, asset or timestamp")
                fingerprint = (symbol, row["asset"], timestamp, amount)
                previous = found.get(identity)
                if previous and previous[0] != fingerprint:
                    raise ValueError("Conflicting funding transaction identity")
                found[identity] = (fingerprint, row.copy())
            if len(rows) == 1000:
                if lo == hi:
                    raise ValueError("Funding history truncated at a single timestamp")
                mid = (lo + hi) // 2
                pending.extend([(mid + 1, hi), (lo, mid)])
        return sorted((item[1] for item in found.values()), key=lambda row: (row["time"], row["tranId"]))

    @retry_on_network_error(retries=3, delay=2.0)
    async def get_order_trades(self, symbol: str, order_id: int) -> List[Dict]:
        """Получение списка сделок по конкретному ID ордера."""
        trades = await asyncio.to_thread(
            self.futures_client.futures_account_trades,
            symbol=symbol,
            orderId=order_id, limit=1000
        )
        if len(trades) >= 1000:
            raise ValueError("Order trade history may be truncated; reconciliation required")
        return trades
