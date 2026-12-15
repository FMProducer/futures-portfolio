# Offline COIN-M fork. Baseline engine SHA-256: fdab773ed524f4100e8dd0ca2a02c010f7eecbf134aad8afb4a897b9a1bf73dd; calculator SHA-256: 48b3f105edcc057241415d135b15649d06140f64c22f938776f34a2760c93577.
# Position quantity is USD face internally, in whole contracts. Balances, fees and PnL are in the margin coin.
# Legacy action field names are used only inside the shared strategy API.
import pandas as pd
import numpy as np
import numpy.typing as npt
from typing import Dict, List, Optional, Tuple, Any, Union
from dataclasses import dataclass, field
import asyncio
import time
import json
import os
import sys
import math
import copy
import logging
import argparse
import traceback
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_CEILING, ROUND_FLOOR, InvalidOperation, getcontext

try:
    from core.calculator import select_tick_actions, book_vwap
    from core.funding import FundingJournal, apply_funding_backtest
    from core import share_trail
    from core import profit_budget
    from core.capital import drawdown_threshold, funded_virtual_designation, trailing_stop_active, validate_virtual_balance
except ImportError:
    import sys
    sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core.calculator import select_tick_actions, book_vwap
    from core.funding import FundingJournal, apply_funding_backtest
    from core import share_trail
    from core import profit_budget
    from core.capital import drawdown_threshold, funded_virtual_designation, trailing_stop_active, validate_virtual_balance

# HTF 5m Indicator
# Note: HTF5MIndicator and apply_variant_targets are defined in backtest/htf_5m_indicator.py
# but we avoid importing them to prevent circular imports; the inline implementation is used instead

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("COIN-M Backtest")
from core.capital import finite_virtual_balance
from core.share_trail import FUTURES_LEGS, step as trail_step

getcontext().prec = 28
getcontext().rounding = ROUND_HALF_EVEN


COIN_M_SPECS = {
    'BTCUSD_PERP': ('BTC', 100, '0.1'),
    'ETHUSD_PERP': ('ETH', 10, '0.01'),
    'SOLUSD_PERP': ('SOL', 10, '0.01'),
    'ADAUSD_PERP': ('ADA', 10, '0.00010'),
    'BNBUSD_PERP': ('BNB', 10, '0.010'),
    'DOGEUSD_PERP': ('DOGE', 10, '0.000010'),
    'LINKUSD_PERP': ('LINK', 10, '0.001'),
    'LTCUSD_PERP': ('LTC', 10, '0.01'),
    'UNIUSD_PERP': ('UNI', 10, '0.001'),
    'XRPUSD_PERP': ('XRP', 10, '0.0001'),
}

def inverse_pnl(face: Decimal, entry: Decimal, price: Decimal, direction: int = 1) -> Decimal:
    return direction * face * (1 / entry - 1 / price) if face else Decimal(0)

def inverse_entry(old_face: Decimal, old_entry: Decimal, new_face: Decimal, price: Decimal) -> Decimal:
    if not old_face:
        return price
    return (old_face + new_face) / (old_face / old_entry + new_face / price)

def coin_fill_price(side: str, price: Decimal, slippage: Decimal, tick: Decimal) -> Decimal:
    buy = side.upper() == "BUY"
    raw = price * (1 + slippage if buy else 1 - slippage)
    return (raw / tick).to_integral_value(rounding=ROUND_CEILING if buy else ROUND_FLOOR) * tick


class CoinPortfolioCalculator:
    def __init__(self, positions: Dict[str, float], spot_price: float, real_equity: float, 
                 virt_qty: float, 
                 long_entry_price: float = 0.0, short_entry_price: float = 0.0,
                 virt_entry_price: float = 0.0, virt_debt: float = 0.0,
                 base_ticker: str = "BTCUSDT", siphoning_reserve: float = 0.0,
                 targets: Dict[str, Dict] = None, initial_capital: float = 10000.0,
                 last_rebalance_price: float = 0.0,
                  min_notional: float = 6.0, commission_pct: float = 0.0,
                  slippage_pct: float = 0.0, price_tick: Decimal = Decimal('0.01'),
                  fuse_fill: Optional[Dict[str, Any]] = None,
                  profit_budget: float = 0.0, initial_build: bool = False) -> None:
        
        # Convert all inputs to Decimal for precision
        self.positions = {k: Decimal(str(v)) for k, v in positions.items()}
        self.price = Decimal(str(spot_price))
        self.base_ticker = base_ticker
        self.siphoning_reserve = Decimal(str(siphoning_reserve))
        self.initial_capital = Decimal(str(initial_capital))
        self.real_equity = Decimal(str(real_equity)) # Wallet Balance (Cash + Margin, NO PnL)
        self.profit_budget = Decimal(str(profit_budget))
        if not self.profit_budget.is_finite():
            raise ValueError("Profit budget must be finite")
        self.initial_build = initial_build
        self.virt_qty = Decimal(str(virt_qty))
        self.raw_virtual = finite_virtual_balance(virt_debt)
        self.virt_debt = max(Decimal(0), self.raw_virtual)
        self.real_equity += self.raw_virtual - self.virt_debt
        self.targets = targets or {}
        self.last_rebalance_price = Decimal(str(last_rebalance_price)) if last_rebalance_price > 0 else self.price
        self.min_notional = Decimal(str(min_notional))
        self.commission_pct = Decimal(str(commission_pct))
        self.slippage_pct = Decimal(str(slippage_pct))
        self.price_tick = price_tick
        if fuse_fill is not None:
            raise ValueError('Live order book is unavailable in the COIN-M backtest')
        for rate in (self.commission_pct, self.slippage_pct):
            if not rate.is_finite() or not Decimal('0') <= rate < Decimal('1'):
                raise ValueError("Execution cost rates must be finite and in [0, 1)")

        # Live-mode FUSE gate: book levels + account taker rate (None => unconfirmed)
        self.fuse_fill = None
        if fuse_fill is not None:
            validated: Dict[str, Any] = {"bids": [], "asks": [], "taker": None}
            for key in ("bids", "asks"):
                converted: List[Tuple[Decimal, Decimal]] = []
                for px, q in (fuse_fill.get(key) or []):
                    px, q = Decimal(str(px)), Decimal(str(q))
                    if not (px.is_finite() and px > 0 and q.is_finite() and q >= 0):
                        raise ValueError("invalid fuse_fill level")
                    converted.append((px, q))
                validated[key] = converted
            taker = fuse_fill.get("taker")
            if taker is not None:
                taker = Decimal(str(taker))
                if not taker.is_finite() or not Decimal('0') <= taker < 1:
                    raise ValueError("invalid fuse_fill taker rate")
            validated["taker"] = taker
            self.fuse_fill = validated

        # 1. PnL contributions for Heartbeat (RELATIVE to last rebalance)
        # This ensures the sign of $ PnL always matches the sign of % deviation.
        l_qty = abs(self.positions.get(f"{self.base_ticker}_LONG", Decimal('0')))
        s_qty = abs(self.positions.get(f"{self.base_ticker}_SHORT", Decimal('0')))

        self.pnl_l = (inverse_pnl(l_qty, self.last_rebalance_price, self.price)) if l_qty > 0 else Decimal('0')
        self.pnl_s = (inverse_pnl(s_qty, self.last_rebalance_price, self.price, -1)) if s_qty > 0 else Decimal('0')

        # Real MTM PnL (for TPV) relative to entry prices for futures
        mtm_pnl_l = (inverse_pnl(l_qty, Decimal(str(long_entry_price)), self.price)) if l_qty > 0 else Decimal('0')
        mtm_pnl_s = (inverse_pnl(s_qty, Decimal(str(short_entry_price)), self.price, -1)) if s_qty > 0 else Decimal('0')
        
        # 1. VIRTUAL = чистый USDT-кэш (свободная маржа на аккаунте), а не спотовая
        #    позиция в активе. Стоимость ноги = вложенные USDT (virt_debt); она НЕ
        #    пересчитывается по цене актива. PnL чистой маржи = 0. Ребалансировка
        #    доли V к целевому значению продолжается по тому же порогу
        #    (share_virt_raw = val_virt/tpv ниже не меняется логически).
        self.virt_value = self.virt_debt
        self.pnl_v = Decimal('0')

        # Store entry prices for FUSE profitability gate
        self.long_entry_price = Decimal(str(long_entry_price))
        self.short_entry_price = Decimal(str(short_entry_price))

        # [SSOT] TPV = Доступный баланс (кэш) + PnL фьючерсов + Рыночная стоимость виртуальной ноги
        # real_equity должен передаваться как "Чистый кэш" (Wallet Balance - virt_debt)
        self.raw_tpv = self.real_equity + mtm_pnl_l + mtm_pnl_s + self.virt_value
        self.tpv = self.raw_tpv

        if self.tpv == 0:
            self.tpv = Decimal('1e-9')

        self.total_tpv = self.tpv + self.siphoning_reserve

        # Total PnL = Sum of all contributions
        self.total_pnl = self.tpv - self.initial_capital

        # Total PnL % = (TPV / initial_capital - 1) * 100
        self.total_pnl_pct = ((self.tpv / self.initial_capital) - 1) * 100 if self.initial_capital > 0 else Decimal('0')

        # 4. Calculate NAV for each leg
        l_lev = Decimal(str(self.targets.get("BASE_LONG", {}).get("leverage", 5)))
        s_lev = Decimal(str(self.targets.get("BASE_SHORT", {}).get("leverage", 5)))

        # Value = Initial Margin + MTM PnL (Actual Liquidation Equity of the position)
        self.val_long = ((l_qty / Decimal(str(long_entry_price)) / l_lev) + mtm_pnl_l) if l_qty > 0 else Decimal('0')
        self.val_short = ((s_qty / Decimal(str(short_entry_price)) / s_lev) + mtm_pnl_s) if s_qty > 0 else Decimal('0')
        self.val_virt = self.virt_value
        
        # 5. Cash is the remaining liquidity (Free Wallet Balance)
        margin_long = l_qty / self.long_entry_price / l_lev if l_qty else Decimal(0)
        margin_short = s_qty / self.short_entry_price / s_lev if s_qty else Decimal(0)
        self.raw_cash = (self.real_equity + self.virt_debt) - (margin_long + margin_short) - self.virt_debt
        self.val_cash = max(Decimal(0), self.raw_cash)

        # 6. Shares calculation (Capital weights against true TPV)
        self.share_long_raw = (self.val_long / self.tpv)
        self.share_short_raw = (self.val_short / self.tpv)
        self.share_virt_raw = self.val_virt / self.tpv if self.val_virt else Decimal(0)
        self.share_cash_raw = self.val_cash / self.tpv if self.val_cash else Decimal(0)

        # Convert to percentages for display and rebalancing logic
        self.share_long_pct = (self.share_long_raw * 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN)
        self.share_short_pct = (self.share_short_raw * 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN)
        self.share_virt_pct = (self.share_virt_raw * 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN)
        self.share_cash_pct = (self.share_cash_raw * 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN)

        # Final correction to ensure exactly 100.00%
        total_pct = self.share_long_pct + self.share_short_pct + self.share_virt_pct + self.share_cash_pct
        if self.raw_cash >= 0 and total_pct != Decimal('100.00'):
            diff = Decimal('100.00') - total_pct
            # Apply rounding to the largest weight; retain the existing zero-equity cash convention.
            legs = ("share_long_pct", "share_short_pct", "share_virt_pct", "share_cash_pct")
            largest = max(legs, key=lambda leg: abs(getattr(self, leg))) if self.raw_tpv else "share_cash_pct"
            setattr(self, largest, getattr(self, largest) + diff)

    def nav_bias_side(self, targets, threshold):
        if threshold <= 0 or self.raw_tpv <= 0:
            return None
        long_gap = self.share_long_raw - Decimal(str(targets["BASE_LONG"]["share"]))
        short_gap = self.share_short_raw - Decimal(str(targets["BASE_SHORT"]["share"]))
        if abs(long_gap - short_gap) <= Decimal(str(threshold)):
            return None
        return "BASE_LONG" if long_gap > short_gap else "BASE_SHORT"

    def calculate_rebalance(self, targets: Dict[str, Dict], threshold_surplus: float, threshold_deficit: float, current_equity: Decimal, ignore_limits: bool = False, allow_surplus_sell: bool = True, force_block: bool = False, fuse_enabled: bool = True, share_trail: Dict = None, trail_distance: float = 0.0, share_basis_scale: float = 1.0) -> Dict:
        """
        Calculate rebalance actions and return a summary of the current state.
        allow_surplus_sell: if False, surplus (profit-taking) actions are blocked.
            Used when total PnL is negative to prevent "selling winners" while "losers" accumulate.
        force_block: if True, ALL actions are blocked (Net Move Guard active).
            Used during fast unidirectional price movements (pump/dump) to prevent
            closing positions at fake profit/loss.
        share_trail: optional persistent two-sided share-trailing state
            (core.share_trail.fresh_state()); mutated in place.
        trail_distance: share-fraction pullback/rebound from the activated extremum; 0 disables trailing
            (baseline threshold behaviour, trailing state untouched).
        """
        dev_res = self.calculate_deviations(targets, threshold_surplus, threshold_deficit, current_equity, ignore_limits, allow_surplus_sell, force_block, fuse_enabled, share_trail, trail_distance, share_basis_scale)
        # calculate_deviations возвращает dict с actions, available_funds, tpv, share_*
        actions = dev_res["actions"]

        return {
            "actions": actions,
            "available_funds": dev_res["available_funds"],
            "share_long_pct": dev_res["share_long_pct"],
            "share_short_pct": dev_res["share_short_pct"],
            "share_virt_pct": dev_res["share_virt_pct"],
            "share_cash_pct": dev_res["share_cash_pct"],
            "val_long": float(self.val_long),
            "val_short": float(self.val_short),
            "val_virt": float(self.val_virt),
            "val_cash": float(self.val_cash),
            "signed_cash": float(self.raw_cash),
            "signed_virtual": float(self.raw_virtual),
            "tpv": dev_res["tpv"],
            "total_tpv": dev_res["total_tpv"],
            "siphoning_reserve": float(self.siphoning_reserve),
            "virt_current_value": float(self.val_virt),
            "pnl_l": float(self.pnl_l),
            "pnl_s": float(self.pnl_s),
            "pnl_v": float(self.pnl_v),
            "total_pnl": float(self.total_pnl),
            "total_pnl_pct": float(self.total_pnl_pct)
        }

    def calculate_deviations(self, targets: Dict[str, Dict], threshold_surplus: float, threshold_deficit: float, current_equity: Decimal, ignore_limits: bool = False, allow_surplus_sell: bool = True, force_block: bool = False, fuse_enabled: bool = True, share_trail: Dict = None, trail_distance: float = 0.0, share_basis_scale: float = 1.0) -> List[Dict]:
        """
        Rebalance based on CAPITAL (Equity) deviations. 
        This allows the portfolio to harvest volatility profit.
        allow_surplus_sell: if False, surplus actions are excluded (PnL protection mode).
        force_block: if True, ALL actions are blocked (Net Move Guard).
        share_trail / trail_distance: two-sided share trailing (see core.share_trail).
            When trail_distance > 0, futures-leg readiness comes from observed
            peak pullbacks / trough rebounds; VIRTUAL keeps fixed thresholds.
        """
        if not isinstance(fuse_enabled, bool):
            raise ValueError("fuse_enabled must be a boolean")
        scale = Decimal(str(share_basis_scale))
        if not scale.is_finite() or not 0 < scale <= 1:
            raise ValueError("share_basis_scale must be finite and in (0, 1]")
        # CASH collateral dilutes share units, but must not widen trading bands or price-based FUSE.
        share_surplus = Decimal(str(threshold_surplus)) * scale
        share_deficit = Decimal(str(threshold_deficit)) * scale
        share_distance = Decimal(str(trail_distance)) * scale
        valid_share_basis = self.raw_tpv > 0 and current_equity > 0

        # Trailing observation persists during WAIT/blocks: step before any
        # early return, readiness flags are only used by the action loop.
        # A flat leg falls back to baseline thresholds (None flag): trailing
        # governs existing positions only and must never block the build.
        trail_flags: Optional[Dict[str, Optional[Tuple[bool, bool]]]] = None
        if valid_share_basis and share_trail is not None and not ignore_limits and share_distance > 0:
            trail_flags = {}
            flat_long = abs(self.positions.get(f"{self.base_ticker}_LONG", Decimal('0'))) <= 0
            flat_short = abs(self.positions.get(f"{self.base_ticker}_SHORT", Decimal('0'))) <= 0
            for key, raw_share, flat in (("BASE_LONG", self.share_long_raw, flat_long),
                                         ("BASE_SHORT", self.share_short_raw, flat_short)):
                target_share = Decimal(str(targets[key]["share"]))
                red_ready, add_ready, _reset = trail_step(
                    share_trail, key, raw_share, target_share,
                    target_share + share_surplus, target_share - share_deficit,
                    share_distance, flat=flat,
                )
                trail_flags[key] = None if flat else (red_ready, add_ready)

        if force_block or not valid_share_basis:
            # Signed equity is valid for accounting, but cannot define allocation orders.
            return {
                "actions": [],
                "available_funds": float(max(Decimal('0'), self.val_cash)),
                "share_long_pct": float(self.share_long_pct),
                "share_short_pct": float(self.share_short_pct),
                "share_virt_pct": float(self.share_virt_pct),
                "share_cash_pct": float(self.share_cash_pct),
                "tpv": float(self.tpv),
                "total_tpv": float(self.total_tpv),
            }

        dec_threshold_surplus = Decimal(str(threshold_surplus))
        dec_threshold_deficit = Decimal(str(threshold_deficit))
        min_notional = self.min_notional
        
        # Actions split by intent
        surplus_actions: List[Dict] = []
        deficit_actions: List[Dict] = []
        
        # Use raw ratios for maximum precision
        shares: Dict[str, Decimal] = {
            "BASE_LONG": self.share_long_raw,
            "BASE_SHORT": self.share_short_raw,
            "VIRTUAL": self.share_virt_raw
        }

        # 1. Gather all legs that reached the threshold
        for key in ["BASE_LONG", "BASE_SHORT", "VIRTUAL"]:
            target_share = Decimal(str(targets[key]["share"]))
            current_share = shares[key]
            diff_share = current_share - target_share # Positive if surplus (actual > target)
            
            if not ignore_limits:
                flags = (trail_flags or {}).get(key)
                if flags is not None:
                    # Trailing gates the direction: readiness from observed extrema
                    # replaces the raw threshold test for futures legs.
                    reduce_ready, add_ready = flags
                    if diff_share > 0 and not reduce_ready:
                        continue
                    if diff_share < 0 and not add_ready:
                        continue
                else:
                    if diff_share > 0 and abs(diff_share) < share_surplus:
                        continue
                    elif diff_share < 0 and abs(diff_share) < share_deficit:
                        continue

            # Calculate theoretical diff_usdt
            # USE dynamic current_equity to ensure proportional rebalancing
            lev = Decimal(str(targets[key].get("leverage", 1)))
            diff_usdt = -diff_share * current_equity * lev
            diff_equity = -diff_share * current_equity # Real cash (margin) movement

            if key in FUTURES_LEGS and diff_share > 0 and self.tpv > 0:
                value = self.val_long if key == "BASE_LONG" else self.val_short
                qty = abs(self.positions.get(f"{self.base_ticker}_{key.replace('BASE_', '')}", Decimal('0')))
                fill_price = coin_fill_price("SELL" if key == "BASE_LONG" else "BUY", self.price, self.slippage_pct, self.price_tick)
                close_cost = qty * (abs(1 / fill_price - 1 / self.price) + self.commission_pct / fill_price)
                # Closing a fraction removes that fraction of current NAV; costs also lower the target TPV.
                denominator = value - target_share * close_cost
                if denominator <= 0:
                    continue
                fraction = (value - target_share * self.tpv) / denominator
                if fraction <= 0 or fraction > 1:
                    continue
                diff_usdt = -qty * fraction / self.price
                diff_equity = -value * fraction

            elif key in FUTURES_LEGS and diff_share < 0 and self.tpv > 0 and not self.initial_build:
                fill_price = coin_fill_price("BUY" if key == "BASE_LONG" else "SELL", self.price, self.slippage_pct, self.price_tick)
                pnl_per_qty = inverse_pnl(Decimal(1), fill_price, self.price, 1 if key == "BASE_LONG" else -1)
                cost_per_qty = abs(1 / fill_price - 1 / self.price) + self.commission_pct / fill_price
                # Added NAV and its execution costs both change the final share.
                unit_value = 1 / (fill_price * lev) + pnl_per_qty + target_share * cost_per_qty
                if unit_value <= 0:
                    continue
                value = self.val_long if key == "BASE_LONG" else self.val_short
                diff_usdt = (target_share * self.tpv - value) / unit_value / self.price

            if abs(diff_usdt) * self.price < Decimal('1.0') or diff_share * diff_usdt >= 0:
                continue

            action = {
                "key": key,
                "type": "VIRTUAL_ORDER" if key == "VIRTUAL" else "ORDER",
                "symbol": "VIRTUAL" if key == "VIRTUAL" else f"{self.base_ticker}_{key.replace('BASE_', '')}",
                "base_symbol": "VIRTUAL" if key == "VIRTUAL" else self.base_ticker,
                "position_side": "BOTH" if key == "VIRTUAL" else key.replace('BASE_', ''),
                "diff_usdt": float(diff_usdt),
                "requested_usdt": float(abs(diff_usdt)),
                "approved_usdt": float(abs(diff_usdt)),
                "diff_equity": float(diff_equity),
                "leverage": float(lev),
                "is_reduction": diff_share > 0
            }

            if action["is_reduction"]:
                surplus_actions.append(action)
            else:
                deficit_actions.append(action)

        # 2. Assemble final actions with Anti-Churn FUSE logic
        final_actions: List[Dict] = []

        # Last rebalance price for FUSE checks
        last_reb = self.last_rebalance_price
        # Cold start check: if last_reb is current price or ignore_limits is True, bypass FUSE
        bypass_fuse = ignore_limits or last_reb == self.price

        # Phase 1: Process SURPLUS (Priority 0)
        # PnL PROTECTION: If allow_surplus_sell is False, skip all surplus actions.
        # This prevents selling "winners" while the portfolio is in drawdown,
        # which would lock in profits on one side while losses accumulate on the other.
        for act in surplus_actions:
            if not allow_surplus_sell:
                logger.debug(f"🛡️ PnL GUARD: Surplus {act['key']} blocked (portfolio PnL < 0)")
                continue

            if abs(Decimal(str(act["diff_usdt"]))) < min_notional and not ignore_limits:
                continue

            act["priority"] = 0
            is_valid = True

            if fuse_enabled and not ignore_limits and act["key"] != "VIRTUAL":
                is_inverse = (act["position_side"] == "SHORT")
                if not is_inverse:
                    limit_price = last_reb * (1 + dec_threshold_surplus)
                    is_valid = bypass_fuse or self.price >= limit_price
                    # Closing proceeds must exceed entry after execution costs.
                    if is_valid and self.long_entry_price > 0:
                        if self.fuse_fill is None:
                            sell_price = coin_fill_price('SELL', self.price, self.slippage_pct, self.price_tick)
                            is_valid = inverse_pnl(Decimal(1), self.long_entry_price, sell_price) > self.commission_pct / sell_price
                        else:
                            # Live gate sized to the actual order volume; missing taker rate or
                            # insufficient depth => closing unconfirmed, block the reduction
                            sell_qty = abs(Decimal(str(act["diff_usdt"]))) / self.price
                            px = book_vwap(self.fuse_fill["bids"], sell_qty)
                            taker = self.fuse_fill["taker"]
                            is_valid = bool(
                                px is not None and taker is not None
                                and px * (Decimal('1') - taker) > self.long_entry_price)
                else:
                    limit_price = last_reb * (1 - dec_threshold_surplus)
                    is_valid = bypass_fuse or self.price <= limit_price
                    # Closing cost includes the buy-side execution costs.
                    if is_valid and self.short_entry_price > 0:
                        if self.fuse_fill is None:
                            buy_price = coin_fill_price('BUY', self.price, self.slippage_pct, self.price_tick)
                            is_valid = inverse_pnl(Decimal(1), self.short_entry_price, buy_price, -1) > self.commission_pct / buy_price
                        else:
                            # Live gate sized to the actual order volume; missing taker rate or
                            # insufficient depth => closing unconfirmed, block the reduction
                            buy_qty = abs(Decimal(str(act["diff_usdt"]))) / self.price
                            px = book_vwap(self.fuse_fill["asks"], buy_qty)
                            taker = self.fuse_fill["taker"]
                            is_valid = bool(
                                px is not None and taker is not None
                                and px * (Decimal('1') + taker) < self.short_entry_price)

            if is_valid:
                final_actions.append(act)
            else:
                logger.debug(f"🚫 FUSE (SURPLUS): {act['key']} blocked. Price {self.price:.6g} vs Limit {limit_price:.6g}")

        for act in deficit_actions:
            if abs(Decimal(str(act["diff_usdt"]))) >= min_notional or ignore_limits:
                act["priority"] = 2
                final_actions.append(act)

        return {
            "actions": final_actions,
            "available_funds": float(max(Decimal('0'), self.val_cash)),
            "tpv": float(self.tpv),
            "total_tpv": float(self.total_tpv),
            "share_long_pct": float(self.share_long_pct),
            "share_short_pct": float(self.share_short_pct),
            "share_virt_pct": float(self.share_virt_pct),
            "share_cash_pct": float(self.share_cash_pct)
        }


class MarketOrderSlippageSimulator:
    """Симулятор рыночных ордеров с учетом проскальзывания и Taker-комиссии."""
    def __init__(self, commission_pct: float = 0.0004, slippage_pct: float = 0.0002,
                 price_tick: Decimal = Decimal('0.01')):
        self.price_tick = price_tick
        self.commission_pct = Decimal(str(commission_pct))
        self.slippage_pct = Decimal(str(slippage_pct))
        self.stats: Dict[str, int] = {"attempted": 0, "filled": 0}

    def execution_price(self, side: str, mid_price: Decimal) -> Decimal:
        return coin_fill_price(side, mid_price, self.slippage_pct, self.price_tick)

    def simulate_market_execution(self, side: str, qty: Decimal, mid_price: Decimal) -> Tuple[Decimal, Decimal]:
        self.stats["attempted"] += 1
        dec_qty = abs(Decimal(str(qty)))
        exec_price = self.execution_price(side, mid_price)
        commission = dec_qty / exec_price * self.commission_pct
        self.stats["filled"] += 1
        return exec_price, commission

    def get_summary(self) -> Dict[str, Any]:
        return self.stats

def quantize_qty(qty: Decimal, step_size: Decimal) -> Decimal:
    if step_size <= Decimal('0'):
        return qty
    try:
        remainder = qty % step_size
    except InvalidOperation:
        # runaway qty not representable at fixed precision: skip expansion instead of crashing the backtest
        return Decimal('0')
    return qty - remainder

def validate_notional(qty: Decimal, price: Decimal, min_notional: Decimal) -> bool:
    return abs(qty) >= min_notional

def action_side(key: str, is_reduction: bool) -> str:
    if key == "BASE_LONG":
        return "SELL" if is_reduction else "BUY"
    if key == "BASE_SHORT":
        return "BUY" if is_reduction else "SELL"
    return "RELEASE" if is_reduction else "DESIGNATE"

def apply_share_bias(targets: Dict[str, Dict], bias_pp: float) -> Dict[str, Dict]:
    """Shift target weight between the futures legs by bias_pp percentage points (Variant A).

    bias_pp == 0 returns the same object so the baseline path is unchanged.
    LONG + SHORT is preserved (clamped into [0, LONG+SHORT]); VIRTUAL and the
    residual CASH weight are untouched — this moves targets, never positions.
    """
    if bias_pp == 0:
        return targets
    out = copy.deepcopy(targets)
    delta = Decimal(str(bias_pp)) / Decimal('100')
    long_share = Decimal(str(out["BASE_LONG"]["share"]))
    short_share = Decimal(str(out["BASE_SHORT"]["share"]))
    total = long_share + short_share
    long_new = long_share + delta
    if long_new < 0:
        long_new = Decimal('0')
    elif long_new > total:
        long_new = total
    out["BASE_LONG"]["share"] = float(long_new)
    out["BASE_SHORT"]["share"] = float(total - long_new)
    return out


def apply_share_bias_from_virtual(targets: Dict[str, Dict], bias_pp: float) -> Dict[str, Dict]:
    """Shift target weight from VIRTUAL to the winning leg by bias_pp percentage points (Variant B).

    bias_pp == 0 returns the same object.
    LONG signal (bias_pp > 0): BASE_LONG += bias_pp, VIRTUAL -= bias_pp
    SHORT signal (bias_pp < 0): BASE_SHORT += |bias_pp|, VIRTUAL -= |bias_pp|
    LONG+SHORT sum increases; VIRTUAL decreases.
    """
    if bias_pp == 0:
        return targets
    out = copy.deepcopy(targets)
    delta = Decimal(str(abs(bias_pp))) / Decimal('100')
    if bias_pp > 0:
        # LONG signal: increase LONG, decrease VIRTUAL
        out["BASE_LONG"]["share"] = float(Decimal(str(out["BASE_LONG"]["share"])) + delta)
        out["VIRTUAL"]["share"] = float(Decimal(str(out["VIRTUAL"]["share"])) - delta)
    else:
        # SHORT signal: increase SHORT, decrease VIRTUAL
        out["BASE_SHORT"]["share"] = float(Decimal(str(out["BASE_SHORT"]["share"])) + delta)
        out["VIRTUAL"]["share"] = float(Decimal(str(out["VIRTUAL"]["share"])) - delta)
    return out

def share_signal_bias(excess_long_pp: float, excess_short_pp: float, threshold_pp: float) -> float:
    """Stepwise LONG/SHORT/NEUTRAL bias from measured virtual-portfolio share excesses.

    Equality counts as a trigger; the step equals the threshold (no accumulation).
    Both legs >= threshold is unspecified by the contract — stop, never pick a priority.
    """
    trig_long = excess_long_pp >= threshold_pp
    trig_short = excess_short_pp >= threshold_pp
    if trig_long and trig_short:
        raise ValueError(
            f"both legs reached threshold: long={excess_long_pp} short={excess_short_pp} "
            f"threshold={threshold_pp}")
    if trig_long:
        return threshold_pp
    if trig_short:
        return -threshold_pp
    return 0.0

class AccountingMismatch(AssertionError):
    def __init__(self, details: Dict[str, Any]):
        self.details = details
        super().__init__("TPV accounting mismatch: " + json.dumps(details, sort_keys=True))

@dataclass
class BacktestState:
    """Управление состоянием портфеля и кросс-маржинального аккаунта."""
    initial_capital: Decimal
    base_ticker: str
    val_cash: Decimal
    cash_normalization_liability: Decimal = Decimal('0')
    virtual_normalization_liability: Decimal = Decimal('0')
    emergency_margin_used: Decimal = Decimal('0')
    emergency_loss_uncovered: Decimal = Decimal('0')
    account_free_margin: Decimal = Decimal('0')  # external account free margin; backs the liquidation model, excluded from portfolio TPV
    pos_long: Decimal = Decimal('0')
    pos_short: Decimal = Decimal('0')
    virt_qty: Decimal = Decimal('0')
    virt_debt: Decimal = Decimal('0')
    long_entry_price: Decimal = Decimal('0')
    short_entry_price: Decimal = Decimal('0')
    siphoning_reserve: Decimal = Decimal('0')
    external_safe_coin: Decimal = Decimal('0')
    external_safe_log: List[Dict[str, Any]] = field(default_factory=list)
    rebalance_preferred_key: Optional[str] = None
    cycles: int = 0
    skipped_expansions_counter: int = 0
    liquidations_counter: int = 0
    stops_counter: int = 0
    cooldown_until_bar: int = 0
    dormant_capital: Decimal = Decimal('0')
    
    tpv_ath: float = 0.0
    realized_ath: float = 0.0
    trailing_stop_violation_start: float = 0.0
    trailing_stop_triggered: bool = False
    last_rebalance_price: Decimal = Decimal('0')
    history: List[float] = field(default_factory=list)
    rebalance_log: List[Dict[str, Any]] = field(default_factory=list)
    fills: List[Dict[str, Any]] = field(default_factory=list)
    events: List[Dict[str, Any]] = field(default_factory=list)
    siphoning_log: List[Dict[str, Any]] = field(default_factory=list)
    fill_count: int = 0
    internal_transfer_count: int = 0
    commission_paid: Decimal = Decimal('0')
    realized_total: Decimal = Decimal('0')
    funding_paid: Decimal = Decimal('0')
    funding_from_virtual: Decimal = Decimal('0')
    funding_from_reserve: Decimal = Decimal('0')
    funding_accounting_offset: Decimal = Decimal('0')
    funding_reserve_shortfall: Decimal = Decimal('0')
    slippage_paid: Decimal = Decimal('0')
    liquidation_loss_total: Decimal = Decimal('0')
    ledger_base: Optional[Decimal] = None
    accounting_error: Optional[Dict[str, Any]] = None
    cash_invariant_violation: Optional[Dict[str, Any]] = None
    initial_formation: Optional[Dict[str, Any]] = None
    initial_build_pending: Optional[Dict[str, Any]] = None
    profit_book: Dict[str, Any] = field(default_factory=dict)
    initial_build_active: bool = True

    # Leverage values from config (added to fix hardcoded 5x in TPV calc)
    l_lev: Decimal = Decimal('5')
    s_lev: Decimal = Decimal('5')

    # B1: funding model and halt state
    funding_model: str = "legacy_constant"  # signed_actual | legacy_constant | disabled
    funding_shortfall: Decimal = Decimal('0')
    funding_halt_active: bool = False
    funding_halt_event_id: str = ""
    funding_halt_at: float = 0.0

    # Two-sided share trailing (contract 2026-10-23); None when distance <= 0
    share_trail: Optional[Dict[str, Any]] = None
    share_trail_spec: Optional[Dict[str, Any]] = None
    share_trail_signals: int = 0
    share_trail_consumes: int = 0

    def margin_long(self) -> Decimal:
        return self.pos_long / (self.long_entry_price * self.l_lev) if self.pos_long > 0 else Decimal('0')

    def margin_short(self) -> Decimal:
        return self.pos_short / (self.short_entry_price * self.s_lev) if self.pos_short > 0 else Decimal('0')

    def unrealized(self, price: Decimal) -> Decimal:
        upnl_l = inverse_pnl(self.pos_long, self.long_entry_price, price) if self.pos_long > 0 else Decimal('0')
        upnl_s = inverse_pnl(self.pos_short, self.short_entry_price, price, -1) if self.pos_short > 0 else Decimal('0')
        return upnl_l + upnl_s

    def get_tpv(self, price: Decimal) -> Decimal:
        # VIRTUAL is a separate cash bucket, so its value is added back and never revalued.
        return self.val_cash + self.margin_long() + self.margin_short() + self.unrealized(price) + self.virt_debt - self.emergency_loss_uncovered - self.cash_normalization_liability - self.virtual_normalization_liability

    def get_tpv_fast(self, price: float) -> float:
        pos_l = float(self.pos_long)
        pos_s = float(self.pos_short)
        p = float(price)
        l_entry = float(self.long_entry_price)
        s_entry = float(self.short_entry_price)
        cash = float(self.val_cash)

        upnl_l = pos_l * (1 / l_entry - 1 / p) if pos_l > 0 else 0.0
        upnl_s = pos_s * (1 / p - 1 / s_entry) if pos_s > 0 else 0.0
        m_l = pos_l / (l_entry * float(self.l_lev)) if pos_l > 0 else 0.0
        m_s = pos_s / (s_entry * float(self.s_lev)) if pos_s > 0 else 0.0
        return cash + m_l + upnl_l + m_s + upnl_s + float(self.virt_debt - self.emergency_loss_uncovered - self.cash_normalization_liability - self.virtual_normalization_liability)

    def accounting_equity(self, price: Decimal) -> Decimal:
        base = self.initial_capital if self.ledger_base is None else self.ledger_base
        return (base + self.realized_total + self.unrealized(price)
                - self.commission_paid - self.liquidation_loss_total + self.emergency_margin_used)

    def accounting_residual(self, price: Decimal) -> Decimal:
        return (self.get_tpv(price) + self.siphoning_reserve) - self.accounting_equity(price)

    def check_accounting(self, price: Decimal, bar: int, context: str = "") -> Decimal:
        for bucket, attr, liability in (
            ("CASH", "val_cash", "cash_normalization_liability"),
            ("VIRTUAL", "virt_debt", "virtual_normalization_liability"),
        ):
            raw = getattr(self, attr)
            if raw < 0:
                prior = getattr(self, liability)
                setattr(self, attr, Decimal(0))
                setattr(self, liability, prior - raw)
                if not prior:
                    logger.critical("Backtest emergency bucket normalization: bar=%s %s=%s", bar, bucket, raw)
                self.log_event(bar, "bucket_normalization", float(self.get_tpv(price)),
                               context, bucket=bucket, raw=str(raw), liability=str(prior - raw))
        expected = self.accounting_equity(price)
        actual = self.get_tpv(price) + self.siphoning_reserve
        residual = actual - expected
        tolerance = max(Decimal('1e-6'), abs(expected) * Decimal('1e-9'))
        if abs(residual) > tolerance:
            details = {
                "bar": int(bar),
                "context": context,
                "price": float(price),
                "positions_before_after": {"long": float(self.pos_long), "short": float(self.pos_short)},
                "entry_prices": {"long": float(self.long_entry_price), "short": float(self.short_entry_price)},
                "cash": float(self.val_cash),
                "virtual": float(self.virt_debt),
                "margin": {"long": float(self.margin_long()), "short": float(self.margin_short())},
                "realized": float(self.realized_total),
                "unrealized": float(self.unrealized(price)),
                "commissions": float(self.commission_paid),
                "funding": float(self.funding_paid),
                "liquidation_loss": float(self.liquidation_loss_total),
                "reserve": float(self.siphoning_reserve),
                "expected_tpv": float(expected),
                "actual_tpv": float(actual),
                "residual": float(residual),
                "tolerance": float(tolerance),
            }
            self.accounting_error = details
            self.log_event(bar, "accounting_mismatch", float(actual), json.dumps(details, sort_keys=True))
            raise AccountingMismatch(details)
        return residual

    def designate_virtual(self, amount: Decimal) -> Decimal:
        validate_virtual_balance(self.virt_debt)
        amount = min(abs(Decimal(str(amount))), max(Decimal('0'), self.val_cash))
        self.val_cash -= amount
        self.virt_debt += amount
        return amount

    def release_virtual(self, amount: Decimal) -> Decimal:
        amount = min(abs(Decimal(str(amount))), validate_virtual_balance(self.virt_debt))
        self.virt_debt -= amount
        self.val_cash += amount
        return amount

    def siphon_from_virtual(self, amount: Decimal) -> Decimal:
        """SAFE siphon: VIRTUAL leg (virt_debt) pays, CASH (val_cash) and L/S untouched.

        Clamped to available V; the amount moves into siphoning_reserve."""
        amount = min(abs(Decimal(str(amount))), validate_virtual_balance(self.virt_debt))
        if amount <= 0:
            return Decimal('0')
        self.virt_debt -= amount
        self.siphoning_reserve += amount
        return amount


    def safe_close_value(self, price: Decimal, equity: float, sim) -> float:
        net = Decimal(str(equity))
        for face, direction, side in ((self.pos_long, 1, "SELL"), (self.pos_short, -1, "BUY")):
            if face:
                fill = coin_fill_price(side, price, sim.slippage_pct, sim.price_tick)
                net += inverse_pnl(face, price, fill, direction) - face / fill * sim.commission_pct
        return float(net)

    def transfer_external_safe(self, amount: Decimal, mark: Decimal, mmr: Decimal, bar: int) -> bool:
        if not (self.pos_long and self.pos_short) or not amount.is_finite() or not 0 < amount <= self.virt_debt:
            return False
        balance, required = self.safe_margin(mark)
        maintenance = self.maintenance_margin(mark, mmr)
        if balance < required or balance <= maintenance:
            return False
        legs = self.pos_long, self.pos_short, self.long_entry_price, self.short_entry_price, self.fill_count
        self.virt_debt -= amount
        self.ledger_base = (self.initial_capital if self.ledger_base is None else self.ledger_base) - amount
        self.external_safe_coin += amount
        self.check_accounting(mark, bar, "external_safe")
        assert legs == (self.pos_long, self.pos_short, self.long_entry_price, self.short_entry_price, self.fill_count)
        after, _ = self.safe_margin(mark)
        assert abs(after - balance) < Decimal('1e-20')
        self.external_safe_log.append({
            "bar": bar, "coin": float(amount), "available_margin_coin": float(after - required),
            "long_face_usd": float(self.pos_long), "short_face_usd": float(self.pos_short),
        })
        return True

    def safe_margin(self, mark: Decimal) -> Tuple[Decimal, Decimal]:
        balance = self.get_tpv(mark) - self.virt_debt + self.funding_accounting_offset + self.account_free_margin
        required = (self.pos_long / self.l_lev + self.pos_short / self.s_lev) / mark
        return balance, required


    def bank_trailing_stop_profit(self, price: Decimal) -> Decimal:
        """Move closed-session profit out of the next session's trading capital."""
        if self.pos_long or self.pos_short:
            raise ValueError("trailing stop profit requires closed positions")
        surplus = self.get_tpv(price) - self.initial_capital
        if surplus <= 0:
            return Decimal("0")
        # Prefer VIRTUAL, as with ordinary siphoning; the session is already flat.
        taken = self.siphon_from_virtual(surplus)
        remainder = surplus - taken
        self.val_cash -= remainder
        self.siphoning_reserve += remainder
        self.account_free_margin += surplus
        return surplus

    def pay_funding(self, amount: Decimal) -> Decimal:
        from core.funding import apply_funding_backtest
        apply_funding_backtest(amount, self)
        return Decimal(str(amount))

    def pay_funding_legacy(self, amount: Decimal) -> Decimal:
        from core.funding import pay_funding_legacy
        return pay_funding_legacy(self, amount)

    def get_funding_shortfall(self) -> Decimal:
        validate_virtual_balance(self.virt_debt)
        return self.funding_reserve_shortfall

    def close_position_for_funding_shortfall(
        self, leg: str, qty: Decimal, mid_price: Decimal,
        sim, bar: int, trigger: str = "funding_shortfall",
    ) -> Dict:
        """Close a leg (possibly partial); returns fill dict.  Preserves remainder."""
        if leg == "BASE_LONG":
            side = "SELL"
            entry_price = self.long_entry_price
            lev = self.l_lev
            current_qty = self.pos_long
        else:
            side = "BUY"
            entry_price = self.short_entry_price
            lev = self.s_lev
            current_qty = self.pos_short

        close_qty = min(abs(qty), abs(current_qty))
        if close_qty <= 0:
            return {"status": "skipped", "leg": leg, "qty": 0, "qty_remaining": float(abs(current_qty))}

        exec_p, comm = sim.simulate_market_execution(side, close_qty, mid_price)
        if leg == "BASE_LONG":
            realized_pnl = inverse_pnl(close_qty, entry_price, exec_p)
            released_margin = close_qty / (entry_price * lev)

            self.pos_long -= close_qty
            if self.pos_long <= 0:
                self.pos_long = Decimal('0')
                self.long_entry_price = Decimal('0')
            remaining = self.pos_long
        else:
            realized_pnl = inverse_pnl(close_qty, entry_price, exec_p, -1)
            released_margin = close_qty / (entry_price * lev)

            self.pos_short -= close_qty
            if self.pos_short <= 0:
                self.pos_short = Decimal('0')
                self.short_entry_price = Decimal('0')
            remaining = self.pos_short

        net_cash = self.val_cash + released_margin + realized_pnl - comm
        if net_cash < 0:
            from core.funding import reserve_funding
            settlement = reserve_funding(net_cash, self.account_free_margin)
            covered = -Decimal(settlement["settled"])
            self.account_free_margin = Decimal(settlement["reserve_after"])
            self.emergency_margin_used += covered
            self.emergency_loss_uncovered += Decimal(settlement["shortfall"])
            self.val_cash = Decimal('0')
            self.log_event(bar, "emergency_loss_settlement", float(self.get_tpv(mid_price)),
                           trigger, leg=leg, covered=str(covered), uncovered=settlement["shortfall"])
        else:
            self.val_cash = net_cash

        self.log_fill(bar, side, leg, close_qty, exec_p, comm, realized_pnl,
                      float(self.get_tpv_fast(float(mid_price))),
                      mid_price=mid_price, leverage=lev,
                      trigger=trigger, cycle_id=self.cycles)
        status = "filled" if remaining <= 0 else "partial"
        return {"status": status, "leg": leg, "qty": float(close_qty),
                "qty_remaining": float(remaining),
                "price": float(exec_p), "commission": float(comm),
                "realized_pnl": float(realized_pnl)}

    def maintenance_margin(self, price: Decimal, mmr: Decimal) -> Decimal:
        return (abs(self.pos_long) + abs(self.pos_short)) / price * mmr

    def hard_liquidation_triggered(self, price: Decimal, mmr: Decimal) -> bool:
        # account-level collateral: portfolio TPV plus external free margin
        return (self.pos_long > 0 or self.pos_short > 0) and self.get_tpv(price) - self.virt_debt + self.funding_accounting_offset + self.account_free_margin <= self.maintenance_margin(price, mmr)

    def cross_margin_distance_pct(self, price: Decimal, mmr: Decimal) -> Decimal:
        # account-level collateral: portfolio TPV plus external free margin
        total_margin_balance = self.get_tpv(price) - self.virt_debt + self.funding_accounting_offset + self.account_free_margin
        if total_margin_balance <= 0:
            return Decimal('-100')
        total_mm = self.maintenance_margin(price, mmr)
        return ((total_margin_balance - total_mm) / total_margin_balance) * Decimal('100')

    # cap per-run fill log so a runaway run cannot grow the JSON unboundedly
    MAX_FILLS = 200_000

    def log_fill(self, bar: int, side: str, leg: str, qty: Decimal, price: Decimal,
                  commission: Decimal, realized_pnl: Decimal, tpv: float,
                  mid_price: Optional[Decimal] = None, leverage: Optional[Decimal] = None,
                  trigger: str = "rebalance", cycle_id: Optional[int] = None,
                  initial_build: bool = False, transfer_usdt: Decimal = Decimal('0')) -> None:
        self.fill_count += 1
        if leg == "VIRTUAL":
            self.internal_transfer_count += 1
        self.commission_paid += Decimal(str(commission))
        self.realized_total += Decimal(str(realized_pnl))
        budget_before = profit_budget.balance(self.profit_book)
        if trigger == "rebalance":
            virtual = leg == "VIRTUAL"
            profit_budget.record_fill(self.profit_book, {
                "execution_id": f"backtest:{self.base_ticker}:{self.fill_count}",
                "status": "SUCCESS", "type": "VIRTUAL_ORDER" if virtual else leg.replace("BASE_", ""),
                "symbol": self.base_ticker, "side": side,
                "qty": str(Decimal(str(qty)) / Decimal(str(price)) ** 2 if not virtual else qty), "price": str(price),
                "commission": str(commission), "trade_pnl": str(realized_pnl),
                "reduce_only": (leg == "BASE_LONG" and side == "SELL") or (leg == "BASE_SHORT" and side == "BUY"),
                "diff_usdt": str(transfer_usdt) if virtual else None,
            }, leverage or 1, initial_build)
        if mid_price is not None:
            self.slippage_paid += abs(Decimal(str(qty))) * abs(1 / Decimal(str(price)) - 1 / Decimal(str(mid_price)))
        if len(self.fills) >= self.MAX_FILLS:
            return
        self.fills.append({
            "bar": int(bar), "side": side, "leg": leg,
            "qty": float(qty), "price": float(price),
            "mid": float(mid_price) if mid_price is not None else float(price),
            "notional": float(abs(Decimal(str(qty))) / Decimal(str(price))),
            "leverage": float(leverage) if leverage is not None else None,
            "commission": float(commission), "realized_pnl": float(realized_pnl),
            "commission_cum": float(self.commission_paid),
            "realized_cum": float(self.realized_total),
            "funding_cum": float(self.funding_paid),
            "trigger": trigger,
            "rebalance_id": int(cycle_id) if cycle_id is not None else int(self.cycles),
            "tpv": float(tpv),
            "profit_budget_before": float(budget_before),
            "profit_budget_after": float(profit_budget.balance(self.profit_book)),
            "initial_build": initial_build,
        })

    def log_event(self, bar: int, kind: str, tpv: float, detail: str = "", **extra: Any) -> None:
        if len(self.events) < self.MAX_FILLS:
            event = {"bar": int(bar), "kind": kind, "tpv": float(tpv), "detail": detail}
            event.update(extra)
            self.events.append(event)

async def run_backtest(config_path: str, data_dir: str, live_mode: bool = False, ticker_override: Optional[str] = None,
                        days: float = 2.0, commission: float = 0.0004, slippage: float = 0.0005,
                        quiet: bool = False,
                        threshold_surplus_override: Optional[float] = None,
                        threshold_deficit_override: Optional[float] = None,
                        capital_override: Optional[float] = None,
                        since_utc: Optional[str] = None,
                        until_utc: Optional[str] = None,
                        htf_bias_pp: float = 0.0,
                        htf_mode: str = "between_legs",
                        safe_market_dir: Optional[str] = None) -> Optional[Dict[str, Any]]:
    try:
        if quiet:
            logger.setLevel(logging.WARNING)

        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
        if config.get('market') != 'BINANCE_COIN_M' or live_mode or htf_bias_pp != 0:
            raise ValueError('A separate BINANCE_COIN_M config is required; offline and HTF OFF only')
        coin_cfg = config['coin_m']
        if config.get('funding_model') != 'disabled':
            raise ValueError('The current COIN-M backtest requires funding disabled')
        
        base_ticker: str = ticker_override if ticker_override else config["base_ticker"]
        market = coin_cfg["contracts"][base_ticker]
        if base_ticker not in COIN_M_SPECS or (market["margin_asset"], market["contract_size_usd"], market["price_tick"]) != COIN_M_SPECS[base_ticker]:
            raise ValueError("COIN-M contract specification does not match the pinned exchange snapshot")
        contract_face = Decimal(str(market["contract_size_usd"]))
        tick = Decimal(market["price_tick"])

        file_path = os.path.join(data_dir, f"{base_ticker}_year.feather")
        if not os.path.isfile(file_path):
            raise FileNotFoundError(f"Expected archived COIN-M file: {file_path}")
        df: pd.DataFrame = pd.read_feather(file_path)
        if "time" not in df or not (np.diff(pd.to_datetime(df["time"], utc=True).dt.as_unit("ms").astype("int64")) == 60_000).all():
            raise ValueError("COIN-M data must be on a strictly continuous one-minute UTC axis")
        time_values = None
        if "time" in df.columns:
            # feather timestamps are the only real time axis; keep them for the dashboard
            time_values = (pd.to_datetime(df["time"], utc=True).dt.as_unit("ms").astype("int64").to_numpy())
        df = df[['open', 'high', 'low', 'close', 'volume']]
        FULL_FILE_LEN = len(df)  # anchor for --until index math (pre-trim)

        portfolio_cfg: Dict[str, Any] = config["portfolios"][0]
        fuse_enabled = portfolio_cfg.get("fuse_enabled", True)
        if not isinstance(fuse_enabled, bool):
            raise ValueError("fuse_enabled must be a boolean")
        post_factum_liquidation_check = portfolio_cfg.get("post_factum_liquidation_check", True)
        if not isinstance(post_factum_liquidation_check, bool):
            raise ValueError("post_factum_liquidation_check must be a boolean")
        
        bars_per_day = 1440
        max_bars = int(days * bars_per_day)
        head_dropped = 0
        if time_values is not None and len(time_values) >= len(df):
            # Prefer the real feather time axis over mtime so --since/--until replay the same bars.
            start_idx = 0
            end_idx = len(df)
            if since_utc is not None:
                since_ts = pd.Timestamp(since_utc, tz="UTC").floor("min")
                start_idx = int(np.searchsorted(time_values, int(since_ts.timestamp() * 1000), side="left"))
                if start_idx >= len(df):
                    data_end = pd.Timestamp(int(time_values[-1]), unit="ms", tz="UTC")
                    raise ValueError(f"--since {since_utc} is after the end of the local data ({data_end})")
            elif len(df) > max_bars:
                start_idx = len(df) - max_bars

            if until_utc is not None:
                until_ts = pd.Timestamp(until_utc, tz="UTC").floor("min")
                end_idx = int(np.searchsorted(time_values, int(until_ts.timestamp() * 1000), side="right"))
                if end_idx <= start_idx:
                    raise ValueError(f"--until {until_utc} leaves an empty window")
                if since_utc is None:
                    # --days limits the tail that ends at --until
                    start_idx = max(start_idx, end_idx - max_bars)

            head_dropped = start_idx
            window_len = end_idx - start_idx
            logger.info(
                f"Window: {pd.Timestamp(int(time_values[start_idx]), unit='ms', tz='UTC')} -> "
                f"{pd.Timestamp(int(time_values[end_idx - 1]), unit='ms', tz='UTC')} ({window_len} bars)"
            )
            if start_idx > 0 or end_idx < len(df):
                df = df.iloc[start_idx:end_idx]
        else:
            if since_utc is not None:
                # no time axis: data ends at the download time (mtime), 1 bar per minute.
                end_ts = pd.Timestamp.fromtimestamp(os.path.getmtime(file_path), tz="UTC").floor("min")
                since_ts = pd.Timestamp(since_utc, tz="UTC").floor("min")
                if since_ts > end_ts:
                    raise ValueError(f"--since {since_utc} is after the end of the local data ({end_ts})")
                min_bars_needed = int((end_ts - since_ts).total_seconds() // 60)
                keep = min(len(df), min_bars_needed + 1)
                if keep < len(df):
                    head_dropped = len(df) - keep
                    df = df.iloc[-keep:]
                logger.info(f"Window: since {since_ts} -> {end_ts} ({len(df)} bars; --days ignored in since mode)")
            elif len(df) > max_bars:
                head_dropped = len(df) - max_bars
                df = df.iloc[-max_bars:]

            if until_utc is not None:
                # hard stop: trim everything after the until boundary (UTC)
                full_len = FULL_FILE_LEN
                end_ts = pd.Timestamp.fromtimestamp(os.path.getmtime(file_path), tz="UTC").floor("min")
                until_ts = pd.Timestamp(until_utc, tz="UTC").floor("min")
                if until_ts > end_ts:
                    logger.warning(f"--until {until_utc} is after the end of the local data ({end_ts}); ignoring")
                else:
                    # full-file index of the last bar inside [.., until_ts]:
                    # file bar i starts at end_ts - (full_len - 1 - i) minutes
                    idx_last = full_len - 1 - int((end_ts - until_ts).total_seconds() // 60)
                    # df may already be head-trimmed by --since: full index of df row 0
                    keep_upto = max(0, min(len(df), idx_last + 1 - head_dropped))
                    if keep_upto < len(df):
                        df = df.iloc[:keep_upto]
                        logger.info(f"--until {until_ts}: frame trimmed to {len(df)} bars")

        time_window = (
            time_values[head_dropped:head_dropped + len(df)]
            if time_values is not None and len(time_values) >= head_dropped + len(df)
            else None
        )
        # metadata for the dashboard: where in the full feather file this window lives
        data_window = {
            "feather": os.path.basename(file_path),
            "offset": int(head_dropped),   # bars skipped before df row 0
            "bars": int(len(df)),
            "input_bars": int(FULL_FILE_LEN),
            "since_utc": since_utc,
            "until_utc": until_utc,
            "bars_per_day": 1440,
            "time_source": "feather_time" if time_window is not None else "mtime",
            "start_utc": pd.Timestamp(int(time_window[0]), unit="ms", tz="UTC").strftime("%Y-%m-%d %H:%M") if time_window is not None and len(time_window) else None,
            "end_utc": pd.Timestamp(int(time_window[-1]), unit="ms", tz="UTC").strftime("%Y-%m-%d %H:%M") if time_window is not None and len(time_window) else None,
        }


        spot_fee, spot_slippage = 0.001, 0.0005
        safe_bid_factor = (1 - spot_fee) * (1 - spot_slippage)
        aux = None
        if safe_market_dir is not None:
            cols = ["time", "spot_open", "spot_close", "mark_open", "mark_high", "mark_low",
                    "mark_close", "funding_rate", "funding_mark"]
            aux = pd.read_feather(os.path.join(safe_market_dir, f"{base_ticker}_aux.feather"), columns=cols)
            if aux["time"].duplicated().any():
                raise ValueError("Duplicate COIN-M auxiliary timestamps")
            aux = aux.set_index("time").reindex(time_window)
            prices = aux[cols[1:7]].to_numpy(dtype=float)
            rates = aux["funding_rate"].to_numpy(dtype=float)
            rate_marks = aux["funding_mark"].to_numpy(dtype=float)
            valid_rates = np.isfinite(rates)
            if (not (np.isfinite(prices) & (prices > 0)).all()
                    or not np.array_equal(np.isnan(rates), np.isnan(rate_marks))
                    or not np.all(np.isnan(rates) | (valid_rates & np.isfinite(rate_marks) & (rate_marks > 0)))):
                raise ValueError("Incomplete COIN-M auxiliary prices or invalid funding")
            aux = prices
            opening = float(df["open"].iloc[0])
            bootstrap = pd.DataFrame([[opening] * 4 + [0]], columns=df.columns)
            df = pd.concat([bootstrap, df], ignore_index=True)
            time_window = np.r_[time_window[0] - 60_000, time_window]
            aux = np.vstack([[aux[0, 0]] * 2 + [opening] * 4, aux])
            rates = np.r_[np.nan, rates]
            rate_marks = np.r_[np.nan, rate_marks]
        opening_bars = int(aux is not None)
        first_spot = float(aux[1, 0]) if opening_bars else float(df["close"].iloc[0])
        safe_funding = Decimal(0)
        safe_funding_n = 0
        safe_curve_adjustments = []
        safe_was_below = False
        safe_mmr = Decimal("0.004")
        margin_min = None
        margin_maintenance_min = None
        safe_skips = 0

        first_price = float(df["close"].iloc[0])
        if not math.isfinite(first_price) or first_price <= 0:
            raise ValueError("Invalid first-bar close")
        if opening_bars and capital_override is None and market["initial_capital_coin"] is None:
            capital_override = coin_cfg["initial_capital_usd_equivalent"] / (first_spot * (1 + spot_slippage)) * (1 - spot_fee)
        initial_capital = float(capital_override if capital_override is not None else market["initial_capital_coin"] if market["initial_capital_coin"] is not None else coin_cfg["initial_capital_usd_equivalent"] / first_price)
        if not math.isfinite(initial_capital) or initial_capital <= 0:
            raise ValueError("Initial coin capital must be finite and positive")
        
        # Инъекция параметров Кросс-Маржи из конфигурации
        paper_initial_capital: float = portfolio_cfg.get("paper_initial_capital", initial_capital)
        
        safe_floor = float(coin_cfg["initial_capital_usd_equivalent"])
        if not math.isfinite(safe_floor) or safe_floor <= 0:
            raise ValueError("COIN-M SAFE USD floor must be finite and positive")
        trading_initial_capital = initial_capital
        # cash_reserve_usdt is account-level free margin, not portfolio capital: the
        # portfolio stays accounted on trading capital; the reserve only backs the
        # cross-margin liquidation model (external collateral).
        cash_reserve_usdt = float(market["external_margin_coin"] if market["external_margin_coin"] is not None else coin_cfg["external_margin_usd_equivalent"] / first_price)
        if not math.isfinite(cash_reserve_usdt) or cash_reserve_usdt < 0:
            raise ValueError("cash_reserve_usdt must be a finite nonnegative USDT amount")
        targets = copy.deepcopy(portfolio_cfg["targets"])
        weights = [Decimal(str(targets[k]["share"])) for k in ("BASE_LONG", "BASE_SHORT", "VIRTUAL")]
        if any(not x.is_finite() or not 0 < x < 1 for x in weights) or sum(weights) != 1 or targets["VIRTUAL"]["leverage"] != 1:
            raise ValueError("Provide positive shares summing to one and leverage 1 for VIRTUAL")
        share_basis_scale = 1.0
        ticker_thresholds = portfolio_cfg.get("ticker_thresholds", {})
        
        if threshold_surplus_override is not None:
            t_surplus = threshold_surplus_override
            t_deficit = threshold_deficit_override if threshold_deficit_override is not None else threshold_surplus_override
        else:
            t_surplus = portfolio_cfg.get("rebalance_threshold_surplus", portfolio_cfg.get("rebalance_threshold", 0.02))
            t_deficit = portfolio_cfg.get("rebalance_threshold_deficit", t_surplus)
        
        t_cfg = ticker_thresholds.get(base_ticker)
        if isinstance(t_cfg, dict):
            threshold_surplus = float(t_cfg.get("surplus", t_surplus))
            threshold_deficit = float(t_cfg.get("deficit", t_deficit))
        elif isinstance(t_cfg, (float, int)):
            threshold_surplus = threshold_deficit = float(t_cfg)
        else:
            threshold_surplus = float(t_surplus)
            threshold_deficit = float(t_deficit)
            
        trail_distance: float = float(config.get("rebalance_share_trail_distance", 0.0))
        if not math.isfinite(trail_distance) or trail_distance < 0:
            raise ValueError("rebalance_share_trail_distance must be a finite non-negative share fraction")
        trailing_stop_reinvest = config.get("equity_trailing_stop_reinvest", True)
        if not isinstance(trailing_stop_reinvest, bool):
            raise ValueError("equity_trailing_stop_reinvest must be a JSON boolean")
        trailing_stop_pct: float = config.get("equity_trailing_stop_pct", 0.0)
        trailing_stop_activation_pct: float = config.get("equity_trailing_stop_activation_pct", 0.0)
        trailing_stop_timeout_sec: int = int(config.get("equity_trailing_stop_timeout_sec", 0))
        min_notional_usdt = contract_face
        toxic_cooldown_days: float = config.get("toxic_cooldown_days", 0.02)
        cooldown_bars_duration: int = int(toxic_cooldown_days * 1440)
        max_drawdown_cooldown_days = float(config.get("max_drawdown_cooldown_days", 0.1))
        if not math.isfinite(max_drawdown_cooldown_days) or max_drawdown_cooldown_days < 0:
            raise ValueError("max_drawdown_cooldown_days must be finite and non-negative")
        max_drawdown_cooldown_bars = max(1, int(max_drawdown_cooldown_days * 1440))
        max_drawdown_limit_pct = float(config.get("max_drawdown_limit", 100.0))
        drawdown_threshold(initial_capital, initial_capital, max_drawdown_limit_pct)
        max_dd_ath = float(initial_capital)

        open_prices = df["open"].to_numpy(dtype=float)
        close_prices: npt.NDArray[np.float64] = df['close'].values.astype(np.float64)
        # adverse-side extremes: exchanges mark liquidation continuously, not only at close
        high_prices: npt.NDArray[np.float64] = df['high'].values.astype(np.float64)
        low_prices: npt.NDArray[np.float64] = df['low'].values.astype(np.float64)
        step_sizes = {base_ticker: contract_face}

        sim = MarketOrderSlippageSimulator(commission_pct=commission, slippage_pct=slippage, price_tick=tick)

        daily_funding_rate = Decimal('0.0002')
        bars_per_day = Decimal('1440')
        funding_drag_step = daily_funding_rate / bars_per_day
        l_lev = Decimal(str(targets["BASE_LONG"]["leverage"]))
        s_lev = Decimal(str(targets["BASE_SHORT"]["leverage"]))

        # B1: funding model — legacy_constant (default) or signed_actual.
        funding_model = config.get("funding_model", "legacy_constant")
        if funding_model not in ("legacy_constant", "signed_actual", "disabled"):
            raise ValueError("funding_model must be legacy_constant, signed_actual or disabled")
        if funding_model == "disabled":
            logger.info("Funding disabled: no funding events, rate charges or reserve settlements")
        funding_journal = None
        if funding_model == "signed_actual":
            scenario_path = config.get("funding_scenario")
            if isinstance(scenario_path, dict):
                scenario_path = scenario_path.get(base_ticker, scenario_path.get("default"))
            if scenario_path:
                scenario_path = scenario_path.format(ticker=base_ticker)
            if not scenario_path or not os.path.exists(scenario_path):
                logger.error(
                    f"funding_model=signed_actual but funding_scenario is missing "
                    f"or not found: {scenario_path}.  Provide an explicit scenario "
                    f"journal or use funding_model=legacy_constant."
                )
                return None
            with open(scenario_path, "r", encoding="utf-8") as fj:
                funding_journal = FundingJournal.from_list(json.load(fj))
            logger.info(f"Loaded funding scenario: {len(funding_journal)} events from {scenario_path}")

        state = BacktestState(
            initial_capital=Decimal(str(initial_capital)),
            val_cash=Decimal(str(initial_capital)),
            base_ticker=base_ticker,
            l_lev=l_lev,
            s_lev=s_lev,
            funding_model=funding_model,
            ledger_base=Decimal(str(initial_capital)),
            account_free_margin=Decimal(str(cash_reserve_usdt)),
            realized_ath=float(initial_capital),
        )

        if trail_distance > 0:
            state.share_trail = share_trail.fresh_state()
            state.share_trail_spec = share_trail.spec_fingerprint(
                trail_distance * share_basis_scale, targets,
                threshold_surplus * share_basis_scale, threshold_deficit * share_basis_scale)

        start_price = Decimal(str(close_prices[0]))
        state.last_rebalance_price = start_price
        target_v_share = Decimal(str(targets["VIRTUAL"]["share"]))
        virt_cost = target_v_share * state.initial_capital
        # VIRTUAL is a separate cash bucket: move it out of free cash exactly once.
        state.val_cash -= virt_cost
        state.virt_qty = Decimal('0')
        state.virt_debt = virt_cost
        state.check_accounting(start_price, 0, "init")

        trend_guard_cfg = config.get("trend_guard", {})
        guards_cfg = portfolio_cfg.get("safety_guards", {})
        tg_min_move_pct = trend_guard_cfg.get("min_move_pct", guards_cfg.get("trend_min_move_pct", 0.5)) / 100.0
        tg_eff_threshold = trend_guard_cfg.get("eff_threshold", guards_cfg.get("trend_eff_threshold", 0.85))
        tg_nmg_pct = trend_guard_cfg.get("net_move_block_pct", guards_cfg.get("net_move_block_pct", 1.5)) / 100.0
        tg_nmg_window = trend_guard_cfg.get("net_move_window_sec", guards_cfg.get("net_move_window_sec", 30))
        tg_nmg_bars = max(1, tg_nmg_window // 60)
        tg_trend_bars = int(guards_cfg.get("trend_lookback_bars", 30))
        if tg_trend_bars <= 0:
            raise ValueError("trend_lookback_bars must be positive")
        tg_blocked_count = 0

        # --- Velocity Guard / Net Move Guard (из safety_guards) ---
        vg_velocity_pct = guards_cfg.get("max_price_velocity_pct", 2.0) / 100.0
        vg_window_sec = guards_cfg.get("velocity_window_sec", 60)
        vg_window_bars = max(1, vg_window_sec // 60)
        vg_blocked_count = 0
        trend_add_blocks = 0

        # --- HTF share-skew indicator (experiment): virtual 5m portfolio, not trend_guard ---
        htf_pp_cfg = float(htf_bias_pp)  # threshold AND step in percentage points
        if not math.isfinite(htf_pp_cfg) or htf_pp_cfg < 0:
            raise ValueError("htf_bias_pp must be finite and >= 0; 0 disables the indicator")
        if htf_pp_cfg > 0:
            if time_window is None:
                raise ValueError("htf_bias_pp > 0 requires a real time axis (feather with 'time' column)")
            if int(time_window[0]) % 300_000 != 0:
                raise ValueError("htf_bias_pp > 0 requires a 5m-aligned window start")
        htf_bias_pp = 0.0        # signed current bias, percentage points
        htf_updates = 0
        htf_switches = 0
        htf_nonzero_bars = 0
        htf_max_abs_pp = 0.0
        htf_signal_counts = {"LONG": 0, "SHORT": 0, "NEUTRAL": 0}
        if htf_pp_cfg > 0:
            # Fixed USDT scale independent of the 1m bot; the signal uses only value ratios.
            htf_lev_long = float(targets["BASE_LONG"]["leverage"])
            htf_lev_short = float(targets["BASE_SHORT"]["leverage"])
            htf_T = float(initial_capital)
            htf_price = float(close_prices[0])
            htf_qty_long = 0.25 * htf_T * htf_lev_long / htf_price
            htf_qty_short = 0.25 * htf_T * htf_lev_short / htf_price
            htf_virt = 0.5 * htf_T
            htf_entry_long = htf_price
            htf_entry_short = htf_price

        vg_cooldown_bars = 0  # оставшиеся бары блокировки от Velocity Guard
        status = "completed"
        stopped_bar = None

        for i in range(len(df)):
            if i:
                j = i - 1
                spot_close = float(aux[j, 1]) if opening_bars else float(close_prices[j])
                spot_open = float(aux[i, 0]) if opening_bars else float(open_prices[i])
                previous_mark = Decimal(str(aux[j, 5] if opening_bars else close_prices[j]))
                open_mark = Decimal(str(aux[i, 2] if opening_bars else open_prices[i]))
                prior = float(state.history[-1]) + float(safe_funding)
                if state.pos_long or state.pos_short:
                    balance, required = state.safe_margin(previous_mark)
                    available = float(balance - required)
                    maintenance = float(balance - state.maintenance_margin(previous_mark, safe_mmr))
                    if margin_min is None or available < margin_min:
                        margin_min = available
                    if margin_maintenance_min is None or maintenance < margin_maintenance_min:
                        margin_maintenance_min = maintenance
                if opening_bars and i >= 2 and np.isfinite(rates[i]):
                    delta = (state.pos_short - state.pos_long) / Decimal(str(rate_marks[i])) * Decimal(str(rates[i]))
                    state.account_free_margin += delta
                    safe_funding += delta
                    safe_funding_n += 1
                marked_usd = prior * spot_close
                if marked_usd < safe_floor - 1e-8:
                    safe_was_below = True
                if (safe_was_below and i >= 1 + opening_bars and marked_usd > safe_floor
                        and prior > initial_capital and state.pos_long and state.pos_short
                        and not state.liquidations_counter):
                    close_trade = Decimal(str(close_prices[j]))
                    net_at_close = state.safe_close_value(close_trade, prior, sim)
                    if net_at_close > initial_capital and net_at_close * spot_close * safe_bid_factor > safe_floor:
                        trade_open = Decimal(str(open_prices[i]))
                        expected = float(state.get_tpv(trade_open) + state.siphoning_reserve + safe_funding)
                        net_at_open = state.safe_close_value(trade_open, expected, sim)
                        amount = net_at_open - safe_floor / (spot_open * safe_bid_factor)
                        if amount > 1e-8 and net_at_open > initial_capital:
                            if state.transfer_external_safe(Decimal(str(amount)), open_mark, safe_mmr, i):
                                safe_was_below = False
                                event = state.external_safe_log[-1]
                                event["utc_ms"] = int(time_window[i])
                                event["virtual_coin_after"] = float(state.virt_debt)
                                event["available_without_starting_external_coin"] = event["available_margin_coin"] - cash_reserve_usdt
                            else:
                                safe_skips += 1
            safe_curve_adjustments.append(float(state.external_safe_coin + safe_funding))
            mid_price = Decimal(str(close_prices[i]))

            # --- HTF share signal: revalue -> measure -> publish -> reset (bar timestamps are opens) ---
            if htf_pp_cfg > 0:
                if int(time_window[i]) % 300_000 == 0 and i >= 5:
                    p_start = float(close_prices[i - 5])
                    p_end = float(close_prices[i - 1])  # last closed minute of [i-5, i)
                    val_long = htf_qty_long * (htf_entry_long / htf_lev_long + p_end - htf_entry_long)
                    val_short = htf_qty_short * (htf_entry_short / htf_lev_short + htf_entry_short - p_end)
                    val_virt = htf_virt
                    total = val_long + val_short + val_virt
                    if total <= 0 or val_long <= 0 or val_short <= 0:
                        raise RuntimeError(
                            f"virtual 5m portfolio non-positive at bar {i}: "
                            f"long={val_long} short={val_short} total={total}")
                    w_long = val_long / total
                    w_short = val_short / total
                    excess_l = 100.0 * (w_long - 0.25)
                    excess_s = 100.0 * (w_short - 0.25)
                    try:
                        new_pp = share_signal_bias(excess_l, excess_s, htf_pp_cfg)
                    except ValueError as exc:
                        state.log_event(
                            i, "htf_share_both_triggered",
                            float(state.get_tpv_fast(float(mid_price))), str(exc),
                            excess_long_pp=excess_l, excess_short_pp=excess_s,
                            threshold_pp=htf_pp_cfg,
                        )
                        logger.error(f"HTF share indicator stopped at bar {i}: {exc}")
                        raise
                    signal = "LONG" if new_pp > 0 else "SHORT" if new_pp < 0 else "NEUTRAL"
                    prev_pp = htf_bias_pp
                    if new_pp != prev_pp:
                        htf_bias_pp = new_pp
                        htf_switches += 1
                    htf_updates += 1
                    htf_signal_counts[signal] += 1
                    # Apply bias function based on mode
                    if htf_mode == "from_virtual":
                        prev_t = apply_share_bias_from_virtual(targets, prev_pp)
                        next_t = apply_share_bias_from_virtual(targets, new_pp)
                    else:  # "between_legs" (default)
                        prev_t = apply_share_bias(targets, prev_pp)
                        next_t = apply_share_bias(targets, new_pp)
                    state.log_event(
                        i, "htf_share_signal", float(state.get_tpv_fast(float(mid_price))),
                        f"{signal} excess_long={excess_l:+.4f}pp excess_short={excess_s:+.4f}pp "
                        f"bias={prev_pp:+g}->{new_pp:+g}pp mode={htf_mode}",
                        interval_start=int(time_window[i]) - 300_000,
                        interval_end=int(time_window[i]),
                        signal_available_at=int(time_window[i]),
                        price_start=p_start, price_end=p_end,
                        val_long=val_long, val_short=val_short, val_virt=val_virt, total=total,
                        w_long=w_long, w_short=w_short,
                        excess_long_pp=excess_l, excess_short_pp=excess_s,
                        threshold_pp=htf_pp_cfg, signal=signal,
                        bias_pp=new_pp, prev_bias_pp=prev_pp, changed=new_pp != prev_pp,
                        targets_long=float(next_t["BASE_LONG"]["share"]),
                        targets_short=float(next_t["BASE_SHORT"]["share"]),
                        prev_long=float(prev_t["BASE_LONG"]["share"]),
                        prev_short=float(prev_t["BASE_SHORT"]["share"]),
                        shares_after_long=0.25, shares_after_short=0.25, shares_after_virt=0.5,
                        first_decision_bar=i,
                    )
                    # Reset: preserve current total value, redistribute to 25/25/50 without costs.
                    htf_qty_long = 0.25 * total * htf_lev_long / p_end
                    htf_qty_short = 0.25 * total * htf_lev_short / p_end
                    htf_virt = 0.5 * total
                    htf_entry_long = p_end
                    htf_entry_short = p_end
                if htf_bias_pp != 0:
                    htf_nonzero_bars += 1
                    htf_max_abs_pp = max(htf_max_abs_pp, abs(htf_bias_pp))

            # --- 1.0 B1: Funding (EVERY bar, even during cooldown/halt) ---
            # Funding accounting continues regardless of trading state.
            if state.funding_model == "legacy_constant":
                long_notional = state.pos_long * mid_price
                short_notional = state.pos_short * mid_price
                total_drag = (long_notional + short_notional) * funding_drag_step
                state.pay_funding_legacy(total_drag)
            elif state.funding_model == "signed_actual" and funding_journal is not None:
                if time_window is None:
                    logger.error("funding_model=signed_actual requires a real time axis (feather with 'time' column)")
                    return None
                bar_ts = float(time_window[i]) / 1000.0
                for event in funding_journal.get_received():
                    if event.event_time > bar_ts:
                        continue
                    if event.symbol and event.symbol != base_ticker:
                        raise ValueError("Funding event symbol does not match backtest ticker")
                    apply_funding_backtest(event.signed_amount, state)
                    funding_journal.mark_applied(event.event_id)
                    state.log_event(i, "funding", float(state.get_tpv_fast(float(mid_price))),
                                    f"{event.event_id} amount={float(event.signed_amount)}",
                                    funding_amount=float(event.signed_amount))
                    # Check shortfall after EACH event (subsequent credit must not hide it).
                    if state.get_funding_shortfall() > 0 and not state.funding_halt_active:
                        state.funding_halt_active = True
                        state.funding_halt_at = float(i)
                        state.funding_shortfall = state.get_funding_shortfall()
                        logger.warning(f"Bar {i}: Funding shortfall after {event.event_id}. Halt; closing.")
                        if state.pos_long > 0:
                            state.close_position_for_funding_shortfall(
                                "BASE_LONG", state.pos_long, mid_price, sim, i)
                        if state.pos_short > 0:
                            state.close_position_for_funding_shortfall(
                                "BASE_SHORT", state.pos_short, mid_price, sim, i)
                        state.check_accounting(mid_price, i, "funding_shortfall_close")
                        state.dormant_capital = Decimal(str(
                            state.get_tpv_fast(float(mid_price)) + float(state.siphoning_reserve)))
                        state.cooldown_until_bar = i + cooldown_bars_duration
                        state.log_event(i, "funding_shortfall", float(state.dormant_capital),
                                        f"event={event.event_id}")
                        if state.share_trail is not None:
                            share_trail.reset_all(state.share_trail)
                            state.log_event(i, "share_trail_reset_all", float(state.dormant_capital), "funding halt close")
                        break  # stop processing events this bar
            # Both rate models halt on unpaid reserve funding, even before initial positions exist.
            if state.funding_model != "disabled" and state.get_funding_shortfall() > 0 and not state.funding_halt_active:
                state.funding_halt_active = True
                state.funding_halt_at = float(i)
                state.funding_shortfall = state.get_funding_shortfall()
                if state.pos_long > 0:
                    state.close_position_for_funding_shortfall(
                        "BASE_LONG", state.pos_long, mid_price, sim, i)
                if state.pos_short > 0:
                    state.close_position_for_funding_shortfall(
                        "BASE_SHORT", state.pos_short, mid_price, sim, i)
                state.check_accounting(mid_price, i, "funding_shortfall_close")
                state.dormant_capital = Decimal(str(
                    state.get_tpv_fast(float(mid_price)) + float(state.siphoning_reserve)))
                state.cooldown_until_bar = i + cooldown_bars_duration
                state.log_event(i, "funding_shortfall", float(state.dormant_capital),
                                f"shortfall={float(state.get_funding_shortfall()):.4f}")
                if state.share_trail is not None:
                    share_trail.reset_all(state.share_trail)
                    state.log_event(i, "share_trail_reset_all", float(state.dormant_capital), "funding halt close")
                logger.warning(f"Bar {i}: Funding halt — positions closed.")
                state.history.append(float(state.dormant_capital))
                continue

            # --- 1.5 Cooldown & Rebase Logic ---
            if state.cooldown_until_bar > 0:
                state.dormant_capital = state.get_tpv(mid_price) + state.siphoning_reserve
            if i < state.cooldown_until_bar:
                state.history.append(float(state.dormant_capital))
                continue
            # B1: funding halt — persistent block; no timer, no auto-clear.
            # Funding events (credits/debits) are still processed above;
            # reflect them in the equity curve while preserving the trading ban.
            if state.funding_halt_active:
                state.dormant_capital = Decimal(str(
                    state.get_tpv_fast(float(mid_price)) + float(state.siphoning_reserve)))
                state.history.append(float(state.dormant_capital))
                continue

            if i == state.cooldown_until_bar and state.cooldown_until_bar > 0:
                active_restart_capital = state.dormant_capital - state.siphoning_reserve
                if active_restart_capital < Decimal('5.0') / mid_price or state.emergency_loss_uncovered:
                    reason = "uncovered emergency loss" if state.emergency_loss_uncovered else "capital below 5 USDT"
                    logger.critical("Bar %s: Cannot restart: %s", i, reason)
                    state.log_event(i, "cooldown_dead", float(state.dormant_capital), reason)
                    state.cooldown_until_bar = len(df) + 1  # Dead forever
                    state.history.append(float(state.dormant_capital))
                    continue

                logger.info(f"Bar {i}: Cooldown finished. Reviving bot. Rebased capital: {active_restart_capital:.2f}")
                state.log_event(i, "cooldown_end", float(state.dormant_capital),
                                f"rebased {state.dormant_capital:.2f}",
                                rebased=float(active_restart_capital),
                                reserve_retained=float(state.siphoning_reserve))
                state.initial_capital = active_restart_capital
                state.realized_ath = float(active_restart_capital)
                state.pos_long = Decimal('0')
                state.pos_short = Decimal('0')
                state.virt_qty = Decimal('0')
                state.long_entry_price = Decimal('0')
                state.short_entry_price = Decimal('0')
                state.tpv_ath = float(active_restart_capital)
                state.trailing_stop_violation_start = 0.0
                state.trailing_stop_triggered = False
                state.profit_book = {}
                state.initial_build_active = True
                state.last_rebalance_price = mid_price

                # Re-init virtual leg
                target_v_share = Decimal(str(targets["VIRTUAL"]["share"]))
                virt_cost = target_v_share * state.initial_capital
                state.virt_qty = Decimal('0')
                state.virt_debt = virt_cost
                state.val_cash = state.initial_capital - virt_cost
                state.cash_normalization_liability = Decimal(0)
                state.virtual_normalization_liability = Decimal(0)
                state.ledger_base = (
                    state.initial_capital - state.realized_total + state.commission_paid
                    + state.liquidation_loss_total + state.siphoning_reserve - state.emergency_margin_used
                )
                state.cooldown_until_bar = 0
                if state.share_trail is not None:
                    share_trail.reset_all(state.share_trail)
                    state.log_event(i, "share_trail_reset_all", float(state.get_tpv_fast(float(mid_price))),
                                    "cooldown rebase: new session")
                state.check_accounting(mid_price, i, "cooldown_rebase")

            # Stop before rebalance can increase exposure on an already breached equity limit.
            dd_equity = float(state.get_tpv(mid_price) + state.siphoning_reserve)
            max_dd_ath = max(max_dd_ath, dd_equity)
            dd_threshold = drawdown_threshold(max_dd_ath, trading_initial_capital, max_drawdown_limit_pct)
            if dd_equity <= dd_threshold:
                logger.warning(f"Bar {i}: MAX DRAWDOWN LIMIT reached! equity={dd_equity:.2f}, peak={max_dd_ath:.2f}, threshold={dd_threshold:.2f}. Entering {max_drawdown_cooldown_days}d cooldown.")
                state.trailing_stop_triggered = True
                state.stops_counter += 1
                # Закрыть все позиции по текущей цене
                for leg, qty in (("BASE_LONG", state.pos_long), ("BASE_SHORT", state.pos_short)):
                    state.close_position_for_funding_shortfall(leg, qty, mid_price, sim, i, trigger="max_dd_stop")
                state.check_accounting(mid_price, i, "max_dd_stop")
                if state.share_trail is not None:
                    share_trail.reset_all(state.share_trail)
                    state.log_event(i, "share_trail_reset_all", float(state.get_tpv_fast(float(mid_price))),
                                    "max dd stop close")
                state.dormant_capital = Decimal(str(state.get_tpv_fast(float(mid_price)) + float(state.siphoning_reserve)))
                max_dd_ath = float(state.dormant_capital)
                state.cooldown_until_bar = i + max_drawdown_cooldown_bars
                state.log_event(i, "max_dd_stop", float(state.dormant_capital),
                                f"max drawdown limit {max_drawdown_limit_pct}%")
                state.log_event(i, "cooldown_start", float(state.dormant_capital),
                                "max drawdown limit", until_bar=int(state.cooldown_until_bar),
                                reason="max_dd_stop")
                state.history.append(float(state.dormant_capital))
                continue

            # --- 2. Portfolio Calculation ---
            wallet_balance = state.val_cash + state.margin_long() + state.margin_short()
            # VIRTUAL is already excluded from val_cash, so real_equity is the net futures wallet.
            simulated_real_equity = (wallet_balance - state.cash_normalization_liability
                                     - state.virtual_normalization_liability - state.emergency_loss_uncovered)

            if htf_pp_cfg > 0:
                if htf_mode == "from_virtual":
                    eff_targets = apply_share_bias_from_virtual(targets, htf_bias_pp)
                else:  # "between_legs"
                    eff_targets = apply_share_bias(targets, htf_bias_pp)
            else:
                eff_targets = targets

            calculator = CoinPortfolioCalculator(
                price_tick=tick, min_notional=contract_face / mid_price,
                positions={f"{base_ticker}_LONG": float(state.pos_long), f"{base_ticker}_SHORT": float(state.pos_short)},
                spot_price=float(mid_price),
                real_equity=float(simulated_real_equity),
                virt_qty=float(state.virt_qty),
                virt_debt=state.virt_debt,
                long_entry_price=float(state.long_entry_price),
                short_entry_price=float(state.short_entry_price),
                base_ticker=base_ticker,
                targets=eff_targets,
                initial_capital=float(state.initial_capital),
                last_rebalance_price=float(state.last_rebalance_price),
                commission_pct=float(sim.commission_pct),
                slippage_pct=float(sim.slippage_pct),
                profit_budget=profit_budget.balance(state.profit_book),
                initial_build=state.initial_build_active,
            )

            # Trailing diagnostics: arm/reset events and generated signals
            if state.share_trail is not None:
                trail_prev = {key: [state.share_trail[key]["peak"], state.share_trail[key]["trough"]]
                              for key in ("BASE_LONG", "BASE_SHORT")}
            calc_res = calculator.calculate_rebalance(
                eff_targets,
                threshold_surplus=threshold_surplus,
                threshold_deficit=threshold_deficit,
                current_equity=state.get_tpv(mid_price),
                fuse_enabled=fuse_enabled,
                share_trail=state.share_trail,
                trail_distance=trail_distance,
                share_basis_scale=share_basis_scale,
            )
            actions = calc_res["actions"]

            # Trailing diagnostics: arm/reset events and generated signals
            if state.share_trail is not None:
                for key in ("BASE_LONG", "BASE_SHORT"):
                    prev_peak, prev_trough = trail_prev[key]
                    peak, trough = state.share_trail[key]["peak"], state.share_trail[key]["trough"]
                    for field, prev_v, cur_v in (("peak", prev_peak, peak), ("trough", prev_trough, trough)):
                        if prev_v is None and cur_v is not None:
                            state.log_event(i, "share_trail_observe", float(state.get_tpv_fast(float(mid_price))),
                                            f"{key} {field}={cur_v}", key=key, field=field)
                        elif prev_v is not None and cur_v is None:
                            state.log_event(i, "share_trail_reset", float(state.get_tpv_fast(float(mid_price))),
                                            f"{key} {field} cleared (flat leg)", key=key, field=field)
                    for act in calc_res["actions"]:
                        if act.get("key") != key:
                            continue
                        direction = "REDUCE" if act.get("is_reduction") else "ADD"
                        # a trailing signal only when the extremum was armed pre-bar
                        if trail_prev[key][0 if direction == "REDUCE" else 1] is None:
                            continue
                        state.share_trail_signals += 1
                        state.log_event(i, "share_trail_signal", float(state.get_tpv_fast(float(mid_price))),
                                        f"{key} {direction} req={abs(act.get('diff_usdt', 0.0)):.4f}",
                                        key=key, direction=direction,
                                        requested_usdt=float(abs(act.get("diff_usdt", 0.0))))

            if actions and i >= tg_trend_bars:
                lookback_prices = close_prices[max(0, i - tg_trend_bars):i + 1]
                if len(lookback_prices) >= 2:
                    p_start = lookback_prices[0]
                    p_end = lookback_prices[-1]
                    net_move = abs(p_end - p_start)
                    total_path = sum(abs(lookback_prices[j] - lookback_prices[j-1]) for j in range(1, len(lookback_prices)))
                    trend_eff = (net_move / total_path) if total_path > 0 else 0
                    net_move_pct = net_move / p_start if p_start > 0 else 0
                    if net_move_pct > tg_min_move_pct and trend_eff > tg_eff_threshold:
                        blocked = [a["key"] for a in actions]
                        actions = []
                        tg_blocked_count += 1
                        state.log_event(i, "trend_guard_block", float(state.get_tpv_fast(float(mid_price))),
                                        f"trend move {net_move_pct*100:.2f}% eff {trend_eff:.2f}", keys=blocked)
                
                if actions and i >= tg_nmg_bars:
                    nmg_prices = close_prices[max(0, i - tg_nmg_bars):i + 1]
                    if len(nmg_prices) >= 2:
                        nmg_old = nmg_prices[0]
                        nmg_move = abs(close_prices[i] - nmg_old) / nmg_old if nmg_old > 0 else 0
                        if tg_nmg_pct > 0 and nmg_move > tg_nmg_pct:
                            blocked = [a["key"] for a in actions]
                            actions = []
                            tg_blocked_count += 1
                            state.log_event(i, "trend_guard_block", float(state.get_tpv_fast(float(mid_price))),
                                            f"net move {nmg_move*100:.2f}%", keys=blocked)

            # --- Velocity Guard: блокировка при быстром движении цены ---
            if actions and vg_cooldown_bars > 0:
                blocked = [a["key"] for a in actions]
                vg_cooldown_bars -= 1
                actions = []
                vg_blocked_count += 1
                state.log_event(i, "velocity_guard_block", float(state.get_tpv_fast(float(mid_price))),
                                f"cooldown {vg_cooldown_bars} bars left", keys=blocked)
            elif actions and i >= vg_window_bars:
                vg_prices = close_prices[max(0, i - vg_window_bars):i + 1]
                if len(vg_prices) >= 2:
                    vg_old = vg_prices[0]
                    vg_move = abs(close_prices[i] - vg_old) / vg_old if vg_old > 0 else 0
                    if vg_move > vg_velocity_pct:
                        blocked = [a["key"] for a in actions]
                        actions = []
                        vg_blocked_count += 1
                        vg_cooldown_bars = vg_window_bars  # блокируем на окно
                        state.log_event(i, "velocity_guard_block", float(state.get_tpv_fast(float(mid_price))),
                                        f"velocity {vg_move*100:.2f}%", keys=blocked)

            # --- Trend regime: block additions opposite a one-way window move ---
            if actions:
                t_cfg = portfolio_cfg.get("trend_add_block") or {}
                t_pct, t_win = t_cfg.get("pct"), int(t_cfg.get("window_bars", 120))
                if t_pct and i >= t_win:
                    move = (close_prices[i] - close_prices[i - t_win]) / close_prices[i - t_win]
                    if abs(move) >= float(t_pct):
                        opposite = "BASE_SHORT" if move > 0 else "BASE_LONG"
                        blocked = [a for a in actions if a.get("key") == opposite and not a.get("is_reduction", False)]
                        if blocked:
                            trend_add_blocks += 1
                            actions = [a for a in actions if a not in blocked]
                            if state.initial_build_active and state.pos_long == 0 and state.pos_short == 0:
                                actions = [a for a in actions if a['key'] == 'VIRTUAL']
                            state.log_event(i, "trend_add_block", float(state.get_tpv_fast(float(mid_price))),
                                            f"move {move*100:.2f}% over {t_win} bars; adds on {opposite} blocked",
                                            keys=[a["key"] for a in blocked])

            if state.cash_invariant_violation:
                actions = [a for a in actions if a.get("is_reduction", False)]

            if state.initial_build_pending:
                missing = set(state.initial_build_pending.get("missing", []))
                actions = [
                    a for a in actions
                    if a.get("key") in missing and not a.get("is_reduction", False)
                ]

            delta_threshold = float(portfolio_cfg.get("delta_limit_threshold", 0.0) or 0.0)
            delta_bias = calculator.nav_bias_side(eff_targets, delta_threshold)
            actions = select_tick_actions(actions, state.initial_build_active, state.rebalance_preferred_key, delta_bias_side=delta_bias)

            if actions:
                is_initial_formation = (
                    state.initial_build_active
                    and state.pos_long == 0
                    and state.pos_short == 0
                )
                was_initial_pending = bool(state.initial_build_pending)
                fills_before = state.fill_count
                tpv_before = state.get_tpv(mid_price)
                reductions = [a for a in actions if a.get("is_reduction", False)]
                expansions = [a for a in actions if not a.get("is_reduction", False)]
                execution_records: List[Dict[str, Any]] = []
                step_size = Decimal(str(step_sizes.get(base_ticker, 0.001)))

                def record(act: Dict[str, Any], status: str, executed_usdt: Decimal = Decimal('0'),
                           reason: str = "") -> None:
                    requested = abs(Decimal(str(act.get("requested_usdt", act["diff_usdt"]))))
                    approved = abs(Decimal(str(act.get("approved_usdt", act["diff_usdt"]))))
                    if status == "filled" and approved < requested - Decimal('1e-9'):
                        status = "partial"
                    if status == "partial" and approved < requested - Decimal('1e-9'):
                        reason = "capped_by_available_funds" + (f"+{reason}" if reason else "")
                    execution_records.append({
                        "key": act["key"],
                        "side": action_side(act["key"], bool(act.get("is_reduction", False))),
                        "requested_usdt": float(requested),
                        "approved_usdt": float(approved),
                        "executed_usdt": float(executed_usdt),
                        "status": status,
                        "reason": reason,
                        "leverage": float(act.get("leverage", 1)),
                        "is_reduction": bool(act.get("is_reduction", False)),
                    })

                for act in reductions:
                    key = act["key"]
                    requested_usdt = abs(Decimal(str(act["diff_usdt"])))
                    lev = Decimal(str(act.get("leverage", 1)))

                    if key == "VIRTUAL":
                        released = state.release_virtual(requested_usdt)
                        if released <= Decimal('0'):
                            record(act, "skipped", reason="no_virtual_balance")
                            state.log_event(i, "skipped_action", float(state.get_tpv_fast(float(mid_price))),
                                            "no VIRTUAL balance to release", key=key,
                                            requested_usdt=float(requested_usdt))
                            continue
                        state.log_fill(i, "RELEASE", "VIRTUAL", Decimal('0'), mid_price, Decimal('0'),
                                       Decimal('0'), float(state.get_tpv_fast(float(mid_price))),
                                       mid_price=mid_price, leverage=Decimal('1'), trigger="rebalance",
                                       cycle_id=state.cycles + 1, transfer_usdt=-released)
                        record(act, "filled" if released >= requested_usdt else "partial", released,
                               "capped_by_virtual_balance" if released < requested_usdt else "")
                        state.check_accounting(mid_price, i, "release_virtual")
                        continue

                    raw_qty = requested_usdt * mid_price
                    qty = quantize_qty(raw_qty, step_size)
                    capped_by = ""
                    if key == "BASE_LONG" and qty > state.pos_long:
                        qty = state.pos_long
                        capped_by = "capped_by_position"
                    elif key == "BASE_SHORT" and qty > state.pos_short:
                        qty = state.pos_short
                        capped_by = "capped_by_position"

                    if qty <= Decimal('0'):
                        record(act, "skipped", reason=capped_by or "zero_qty_after_step")
                        state.log_event(i, "skipped_action", float(state.get_tpv_fast(float(mid_price))),
                                        capped_by or "zero qty after step rounding", key=key,
                                        requested_usdt=float(requested_usdt))
                        continue
                    if not validate_notional(qty, mid_price, min_notional_usdt):
                        record(act, "skipped", reason="below_min_notional")
                        state.log_event(i, "skipped_action", float(state.get_tpv_fast(float(mid_price))),
                                        "below min notional", key=key,
                                        requested_usdt=float(requested_usdt))
                        continue

                    long_leg = key == "BASE_LONG"
                    entry = state.long_entry_price if long_leg else state.short_entry_price
                    exec_price, commission = sim.simulate_market_execution("SELL" if long_leg else "BUY", qty, mid_price)
                    realized_pnl = inverse_pnl(qty, entry, exec_price, 1 if long_leg else -1)
                    released_margin = qty / (entry * (state.l_lev if long_leg else state.s_lev))
                    proceeds = released_margin + realized_pnl - commission
                    if state.val_cash + proceeds < 0:
                        record(act, "skipped", reason="reduction_would_exhaust_cash")
                        continue
                    if long_leg:
                        state.pos_long -= qty
                        state.val_cash += proceeds
                        if state.pos_long == Decimal('0'):
                            state.long_entry_price = Decimal('0')
                        state.log_fill(i, "SELL", "BASE_LONG", qty, exec_price, commission, realized_pnl,
                                       float(state.get_tpv_fast(float(mid_price))), mid_price=mid_price,
                                       leverage=lev, trigger="rebalance", cycle_id=state.cycles + 1)
                    else:
                        state.pos_short -= qty
                        state.val_cash += proceeds
                        if state.pos_short == Decimal('0'):
                            state.short_entry_price = Decimal('0')
                        state.log_fill(i, "BUY", "BASE_SHORT", qty, exec_price, commission, realized_pnl,
                                       float(state.get_tpv_fast(float(mid_price))), mid_price=mid_price,
                                       leverage=lev, trigger="rebalance", cycle_id=state.cycles + 1)
                    state.rebalance_preferred_key = "BASE_SHORT" if key == "BASE_LONG" else "BASE_LONG"
                    record(act, "partial" if capped_by else "filled", qty / exec_price, capped_by)
                    if state.share_trail is not None:
                        # confirmed fill (full or partial) consumes the REDUCE signal
                        share_trail.consume(state.share_trail, key, "REDUCE")
                        state.share_trail_consumes += 1
                        state.log_event(i, "share_trail_consume", float(state.get_tpv_fast(float(mid_price))),
                                        f"{key} REDUCE {capped_by or 'full'}", key=key)
                        if capped_by == "capped_by_position":
                            share_trail.reset_leg(state.share_trail, key)
                    state.check_accounting(mid_price, i, f"reduce_{key}")

                expansions.sort(key=lambda x: x["key"] == "VIRTUAL")
                remaining_funds = (state.val_cash - state.cash_normalization_liability
                                   - state.virtual_normalization_liability - state.emergency_loss_uncovered)
                building = is_initial_formation or was_initial_pending
                if profit_budget.ledger(state.profit_book)["blocked"]:
                    remaining_funds = Decimal('0')

                for act in expansions:
                    key = act["key"]
                    requested_usdt = abs(Decimal(str(act["diff_usdt"])))
                    lev = Decimal(str(act.get("leverage", 1)))

                    if remaining_funds <= Decimal('0'):
                        state.skipped_expansions_counter += 1
                        record(act, "skipped", reason="no_remaining_funds")
                        state.log_event(i, "skipped_expansion", float(state.get_tpv_fast(float(mid_price))),
                                        "no remaining funds", key=key,
                                        requested_usdt=float(requested_usdt))
                        continue

                    if key == "VIRTUAL":
                        act["approved_usdt"] = funded_virtual_designation(requested_usdt, remaining_funds)
                        designated = state.designate_virtual(act["approved_usdt"]) if act["approved_usdt"] else Decimal(0)
                        if designated <= Decimal('0'):
                            state.skipped_expansions_counter += 1
                            record(act, "skipped", reason="no_free_cash")
                            state.log_event(i, "skipped_expansion", float(state.get_tpv_fast(float(mid_price))),
                                            "no free cash", key=key,
                                            requested_usdt=float(requested_usdt))
                            continue
                        state.log_fill(i, "DESIGNATE", "VIRTUAL", Decimal('0'), mid_price, Decimal('0'),
                                       Decimal('0'), float(state.get_tpv_fast(float(mid_price))),
                                       mid_price=mid_price, leverage=Decimal('1'), trigger="rebalance",
                                       cycle_id=state.cycles + 1, transfer_usdt=designated,
                                       initial_build=building)
                        remaining_funds -= designated
                        record(act, "filled" if designated >= requested_usdt else "partial", designated,
                               "capped_by_free_cash" if designated < requested_usdt else "")
                        state.check_accounting(mid_price, i, "designate_virtual")
                        continue

                    side = action_side(key, False)
                    position_lev = state.l_lev if key == "BASE_LONG" else state.s_lev
                    exec_price = sim.execution_price(side, mid_price)
                    unit_cost = (1 / position_lev + sim.commission_pct) / exec_price
                    affordable_qty = remaining_funds / unit_cost if unit_cost > 0 else Decimal('0')
                    raw_qty = requested_usdt * mid_price
                    act["approved_usdt"] = min(raw_qty, affordable_qty) / mid_price
                    qty = quantize_qty(min(raw_qty, affordable_qty), step_size)
                    capped_by = "capped_by_free_cash" if affordable_qty < raw_qty else ""

                    if qty <= Decimal('0'):
                        if capped_by:
                            state.skipped_expansions_counter += 1
                        record(act, "skipped", reason=capped_by or "zero_qty_after_step")
                        state.log_event(i, "skipped_expansion" if capped_by else "skipped_action",
                                        float(state.get_tpv_fast(float(mid_price))),
                                        capped_by or "zero qty after step rounding", key=key,
                                        requested_usdt=float(requested_usdt))
                        continue
                    if not validate_notional(qty, mid_price, min_notional_usdt):
                        record(act, "skipped", reason="below_min_notional")
                        state.log_event(i, "skipped_action", float(state.get_tpv_fast(float(mid_price))),
                                        "below min notional", key=key,
                                        requested_usdt=float(requested_usdt))
                        continue

                    exec_price, commission = sim.simulate_market_execution(side, qty, mid_price)
                    margin_required = qty / (exec_price * position_lev)
                    required_cash = margin_required + commission
                    if required_cash > remaining_funds:
                        state.skipped_expansions_counter += 1
                        record(act, "skipped", reason="cash_check")
                        state.log_event(i, "skipped_expansion", float(state.get_tpv_fast(float(mid_price))),
                                        "cash check failed", key=key,
                                        requested_usdt=float(requested_usdt),
                                        required=float(required_cash), available=float(remaining_funds))
                        continue

                    if key == "BASE_LONG":
                        state.long_entry_price = inverse_entry(state.pos_long, state.long_entry_price, qty, exec_price)
                        state.pos_long += qty
                    else:
                        state.short_entry_price = inverse_entry(state.pos_short, state.short_entry_price, qty, exec_price)
                        state.pos_short += qty
                    state.val_cash -= required_cash
                    remaining_funds -= required_cash
                    state.log_fill(i, side, key, qty, exec_price, commission, Decimal('0'),
                                   float(state.get_tpv_fast(float(mid_price))), mid_price=mid_price,
                                   leverage=lev, trigger="rebalance", cycle_id=state.cycles + 1,
                                   initial_build=building)
                    state.rebalance_preferred_key = "BASE_SHORT" if key == "BASE_LONG" else "BASE_LONG"
                    record(act, "partial" if capped_by else "filled", qty / exec_price, capped_by)
                    if state.share_trail is not None:
                        # confirmed fill (full or partial) consumes the ADD signal
                        share_trail.consume(state.share_trail, key, "ADD")
                        state.share_trail_consumes += 1
                        state.log_event(i, "share_trail_consume", float(state.get_tpv_fast(float(mid_price))),
                                        f"{key} ADD {capped_by or 'full'}", key=key)
                    state.check_accounting(mid_price, i, f"expand_{key}")

                if is_initial_formation or was_initial_pending:
                    missing = [
                        key for key, pos in (("BASE_LONG", state.pos_long), ("BASE_SHORT", state.pos_short))
                        if Decimal(str(targets.get(key, {}).get("share", 0))) > 0 and pos == 0
                    ]
                    residual = state.val_cash
                    if residual < 0:
                        state.initial_build_pending = None
                        state.cash_invariant_violation = {
                            "bar": int(i),
                            "cash": float(residual),
                            "virtual": float(state.virt_debt),
                            "positions": {"long": float(state.pos_long), "short": float(state.pos_short)},
                            "fills": list(state.fills),
                        }
                        state.log_event(i, "cash_invariant_violation",
                                        float(state.get_tpv(mid_price)),
                                        f"CASH={float(residual):.8f} after initial formation")
                    elif missing:
                        state.initial_build_pending = {
                            "missing": missing,
                            "attempts": int((state.initial_build_pending or {}).get("attempts", 0)) + 1,
                        }
                        state.log_event(i, "initial_build_pending",
                                        float(state.get_tpv(mid_price)),
                                        f"missing {','.join(missing)}; residual CASH={float(residual):.8f}",
                                        missing=missing)
                    else:
                        state.initial_build_pending = None
                        state.initial_build_active = False
                        # reserve is external account margin: a portfolio residual always
                        # goes to VIRTUAL so CASH ends the initial build at zero.
                        if residual > 0:
                            moved = state.designate_virtual(residual)
                            state.log_event(i, "initial_residual_to_virtual",
                                            float(state.get_tpv(mid_price)),
                                            f"moved {float(moved):.8f} to VIRTUAL",
                                            amount=float(moved))
                    state.initial_formation = {
                        "bar": int(i),
                        "complete": not missing,
                        "cash": float(state.val_cash),
                        "virtual": float(state.virt_debt),
                        "long_position": float(state.pos_long),
                        "short_position": float(state.pos_short),
                        "long_margin": float(state.margin_long()),
                        "short_margin": float(state.margin_short()),
                        "tpv": float(state.get_tpv(mid_price)),
                        "commission_paid": float(state.commission_paid),
                        "fills": list(state.fills),
                    }
                    state.check_accounting(mid_price, i, "initial_formation")

                if state.fill_count > fills_before:
                    state.cycles += 1
                    state.last_rebalance_price = mid_price
                    exchange_records = [r for r in execution_records if r["key"] != "VIRTUAL"]
                    state.rebalance_log.append({
                        "step": i, "cycle_id": state.cycles, "price": float(mid_price),
                        "tpv_before": float(tpv_before), "tpv": float(state.get_tpv(mid_price)),
                        "tpv_basis": "after", "shares_basis": "before",
                        "shares": {"L": calc_res["share_long_pct"], "S": calc_res["share_short_pct"],
                                   "V": calc_res["share_virt_pct"], "C": calc_res["share_cash_pct"]},
                        "targets": {k: float(v.get("share", 0.0)) for k, v in eff_targets.items()},
                        "target_bias_pp": float(htf_bias_pp),
                        "thresholds": {"surplus": float(threshold_surplus), "deficit": float(threshold_deficit)},
                        "actions": [
                            f'{r["key"]} {r["side"]} req={r["requested_usdt"]:.2f}'
                            + (f' appr={r["approved_usdt"]:.2f}'
                               if abs(r["approved_usdt"] - r["requested_usdt"]) > 1e-9 else "")
                            + f' exec={r["executed_usdt"]:.2f} {r["status"]}'
                            + (f' ({r["reason"]})' if r["reason"] else "")
                            for r in execution_records
                        ],
                        "actions_detail": execution_records,
                        "requested_volume_usdt": float(sum(
                            (Decimal(str(r["requested_usdt"])) for r in exchange_records), Decimal('0'))),
                        "volume_usdt": float(sum(
                            (Decimal(str(r["executed_usdt"])) for r in exchange_records), Decimal('0'))),
                        "internal_transfer_usdt": float(sum(
                            (Decimal(str(r["executed_usdt"])) for r in execution_records if r["key"] == "VIRTUAL"),
                            Decimal('0'))),
                    })

            # --- 2.5 Unified Predictive Cross-Margin Liquidation Guard ---
            # Расчет метрик Кросс-Маржи согласно спецификации Binance Futures
            mmr = Decimal('0.004')  # Maintenance Margin Rate для плеча <= 5x
            
            m_long = state.margin_long()
            m_short = state.margin_short()

            if state.pos_long > 0 or state.pos_short > 0:
                cross_liq_dist_pct = state.cross_margin_distance_pct(Decimal(str(aux[i, 5])) if opening_bars else mid_price, mmr)

                liq_distance_warn_pct = Decimal(str(portfolio_cfg.get("liquidation_distance_warn_pct", 15.0)))
                liq_distance_crit_pct = Decimal(str(portfolio_cfg.get("liquidation_distance_crit_pct", 8.0)))

                if liq_distance_crit_pct != 0 and cross_liq_dist_pct <= liq_distance_crit_pct:
                    logger.warning(f"Bar {i}: Predictive CROSS Liquidation Guard triggered! Distance={float(cross_liq_dist_pct):.1f}%. Экстренное закрытие фьючерсных позиций.")
                    
                    # Закрытие Long
                    for leg, qty in (("BASE_LONG", state.pos_long), ("BASE_SHORT", state.pos_short)):
                        state.close_position_for_funding_shortfall(leg, qty, mid_price, sim, i, trigger="liquidation")
                    state.liquidations_counter += 1
                    state.check_accounting(mid_price, i, "predictive_liquidation")
                    if state.share_trail is not None:
                        share_trail.reset_all(state.share_trail)
                        state.log_event(i, "share_trail_reset_all", float(state.get_tpv_fast(float(mid_price))),
                                        "predictive liquidation close")
                    state.dormant_capital = Decimal(str(state.get_tpv_fast(float(mid_price)) + float(state.siphoning_reserve)))
                    state.cooldown_until_bar = i + cooldown_bars_duration
                    state.log_event(i, "liquidation", float(state.dormant_capital),
                                    f"predictive cross distance {float(cross_liq_dist_pct):.2f}%")
                    state.log_event(i, "cooldown_start", float(state.dormant_capital),
                                    "predictive liquidation", until_bar=int(state.cooldown_until_bar),
                                    reason="liquidation")
                    logger.warning(f"Bar {i}: Entering {toxic_cooldown_days}d cooldown after Predictive Liquidation.")
                    state.history.append(float(state.dormant_capital))
                    continue
                elif liq_distance_warn_pct != 0 and cross_liq_dist_pct <= liq_distance_warn_pct:
                    logger.debug(f"Bar {i}: CROSS Liquidation Warning! Distance={float(cross_liq_dist_pct):.1f}%")

            # --- 3. Post-Factum Cross-Margin Liquidation Check (Абсолютный Фоллбэк) ---
            if state.pos_long > 0 or state.pos_short > 0:
                # Exchanges mark liquidation continuously: the adverse bar extreme
                # (high for net-short, low for net-long) is the worst TPV/MM point of the bar.
                if state.pos_short >= state.pos_long:
                    adverse_price = Decimal(str(aux[i, 3] if opening_bars else max(high_prices[i], close_prices[i])))
                else:
                    adverse_price = Decimal(str(aux[i, 4] if opening_bars else min(low_prices[i], close_prices[i])))
                if post_factum_liquidation_check and state.hard_liquidation_triggered(adverse_price, mmr):
                    liq_price = adverse_price
                    upnl_l = inverse_pnl(state.pos_long, state.long_entry_price, liq_price) if state.pos_long > 0 else Decimal('0')
                    upnl_s = inverse_pnl(state.pos_short, state.short_entry_price, liq_price, -1) if state.pos_short > 0 else Decimal('0')
                    logger.warning(f"Bar {i}: HARD CROSS LIQUIDATION at {float(liq_price)}! Весь баланс суб-аккаунта уничтожен.")

                    # The futures account is wiped; VIRTUAL remains outside its collateral.
                    wiped_tpv = state.get_tpv(liq_price) - state.virt_debt + state.siphoning_reserve
                    state.realized_total += upnl_l + upnl_s
                    state.val_cash = Decimal('0')
                    state.account_free_margin = Decimal('0')
                    state.funding_accounting_offset = Decimal('0')
                    state.siphoning_reserve = Decimal('0')
                    state.pos_long = Decimal('0')
                    state.long_entry_price = Decimal('0')
                    state.pos_short = Decimal('0')
                    state.short_entry_price = Decimal('0')
                    state.liquidation_loss_total += wiped_tpv
                    state.liquidations_counter += 1
                    state.check_accounting(liq_price, i, "hard_liquidation")
                    if state.share_trail is not None:
                        share_trail.reset_all(state.share_trail)
                        state.log_event(i, "share_trail_reset_all", float(state.get_tpv_fast(float(liq_price))),
                                        "hard liquidation wipe")
                    state.dormant_capital = state.virt_debt + state.siphoning_reserve
                    state.cooldown_until_bar = i + cooldown_bars_duration
                    state.log_event(i, "liquidation", float(state.dormant_capital), "HARD CROSS LIQUIDATION",
                                    price=float(liq_price))
                    state.log_event(i, "cooldown_start", float(state.dormant_capital),
                                    "hard liquidation", until_bar=int(state.cooldown_until_bar),
                                    reason="liquidation")
                    logger.warning(f"Bar {i}: Entering {toxic_cooldown_days}d cooldown after HARD Liquidation.")
                    state.history.append(float(state.dormant_capital))
                    continue

            tpv_f = state.get_tpv_fast(float(mid_price))
            total_tpv_with_reserve = tpv_f + float(state.siphoning_reserve)
            initial_capital_f = float(state.initial_capital)

            # --- 4c. Trailing Stop ---
            if tpv_f > state.tpv_ath:
                state.tpv_ath = tpv_f
                # Floor: tpv_ath cannot be below initial_capital
                if state.tpv_ath < initial_capital_f:
                    state.tpv_ath = initial_capital_f
                state.trailing_stop_violation_start = 0.0

            if trailing_stop_activation_pct != 0 and tpv_f < initial_capital:
                state.trailing_stop_violation_start = 0.0
            elif (trailing_stop_pct > 0
                    and trailing_stop_active(state.tpv_ath, initial_capital_f, trailing_stop_activation_pct)):
                drawdown_from_ath = (1 - tpv_f / state.tpv_ath) * 100.0
                if drawdown_from_ath >= trailing_stop_pct:
                    if state.trailing_stop_violation_start == 0:
                        state.trailing_stop_violation_start = float(i)
                        logger.warning(f"Bar {i}: Trailing Stop threshold breached (DD {drawdown_from_ath:.2f}% from ATH).")
                    else:
                        elapsed_bars = i - int(state.trailing_stop_violation_start)
                        timeout_bars = max(1, trailing_stop_timeout_sec // 60)
                        if elapsed_bars >= timeout_bars:
                            logger.warning(f"Bar {i}: Trailing Stop triggered. Entering {toxic_cooldown_days}d cooldown.")
                            state.trailing_stop_triggered = True
                            state.stops_counter += 1
                            for leg, qty in (("BASE_LONG", state.pos_long), ("BASE_SHORT", state.pos_short)):
                                state.close_position_for_funding_shortfall(
                                    leg, qty, mid_price, sim, i, trigger="equity_trailing_stop")
                            if not trailing_stop_reinvest:
                                banked = state.bank_trailing_stop_profit(mid_price)
                                if banked > 0:
                                    active_tpv = state.get_tpv(mid_price)
                                    logger.info(
                                        "Bar %s: Trailing stop profit to SAFE: %.4f; active TPV=%.4f, SAFE=%.4f",
                                        i, banked, active_tpv, state.siphoning_reserve,
                                    )
                                    state.log_event(
                                        i, "trailing_stop_profit_to_safe",
                                        float(active_tpv + state.siphoning_reserve),
                                        "reinvestment disabled", amount=float(banked),
                                        active_tpv=float(active_tpv), reserve=float(state.siphoning_reserve),
                                    )
                            state.check_accounting(mid_price, i, "equity_trailing_stop")
                            if state.share_trail is not None:
                                share_trail.reset_all(state.share_trail)
                            total_tpv_with_reserve = float(state.get_tpv(mid_price) + state.siphoning_reserve)
                            state.log_event(i, "trailing_stop", total_tpv_with_reserve, f"DD {drawdown_from_ath:.2f}% from ATH")
                            state.dormant_capital = Decimal(str(total_tpv_with_reserve))
                            state.cooldown_until_bar = i + cooldown_bars_duration
                            state.log_event(i, "cooldown_start", float(state.dormant_capital),
                                            f"trailing stop DD {drawdown_from_ath:.2f}%",
                                            until_bar=int(state.cooldown_until_bar),
                                            reason="trailing_stop")
                            state.history.append(float(state.dormant_capital))
                            continue

            # --- 5. Bar-boundary accounting invariant ---
            current_tpv = state.get_tpv(mid_price)
            state.check_accounting(mid_price, i, "bar_close")
            state.history.append(float(current_tpv + state.siphoning_reserve))
            # Account default is account-level: external free margin keeps the account
            # solvent while the 1000-portfolio book can run negative on MTM losses.
            if current_tpv - state.virt_debt + state.funding_accounting_offset + state.account_free_margin <= 0:
                status = "portfolio_default"
                stopped_bar = i
                state.log_event(i, status, float(current_tpv), "TPV <= 0")
                logger.warning(f"Bar {i}: Portfolio default: TPV={current_tpv}. Backtest stopped.")
                close_prices = close_prices[:i + 1]
                data_window["requested_bars"] = data_window["bars"]
                data_window["bars"] = i + 1 - opening_bars
                if time_window is not None:
                    data_window["end_utc"] = pd.Timestamp(int(time_window[i]), unit="ms", tz="UTC").strftime("%Y-%m-%d %H:%M")
                break

        equity_curve: npt.NDArray[np.float64] = (np.array(state.history) + np.asarray(safe_curve_adjustments))[opening_bars:]
        valuation_prices = (aux[:, 1] if opening_bars else close_prices)[:len(state.history)][opening_bars:]
        usd_curve = equity_curve * valuation_prices
        usd_peak = np.maximum(np.maximum.accumulate(usd_curve), safe_floor if opening_bars else initial_capital * first_price)
        max_dd_usd_pct = float(np.max((usd_peak - usd_curve) / usd_peak) * 100)
        profit_pct: float = (equity_curve[-1] / (initial_capital + 1e-9) - 1) * 100
        max_eq: npt.NDArray[np.float64] = np.maximum(np.maximum.accumulate(equity_curve), initial_capital)
        dd: npt.NDArray[np.float64] = (max_eq - equity_curve) / (max_eq + 1e-9)
        max_dd_pct: float = np.max(dd) * 100 if len(dd) > 0 else 0.0
        # Account MaxDD: normalized to total collateral (bot trading capital + external cash reserve)
        acc_reserve = float(cash_reserve_usdt)
        acc_curve = equity_curve + acc_reserve
        acc_init = initial_capital + acc_reserve
        max_acc_eq = np.maximum(np.maximum.accumulate(acc_curve), acc_init)
        acc_dd = (max_acc_eq - acc_curve) / (max_acc_eq + 1e-9)
        account_max_dd_pct: float = np.max(acc_dd) * 100 if len(acc_dd) > 0 else 0.0
        asset_chg_pct: float = (close_prices[-1] / (close_prices[0] + 1e-9) - 1) * 100

        # --- Sortino & Sharpe Ratios ---
        # Средняя доходность за бар / downside deviation & total std dev
        annual_bars = float(bars_per_day) * 365.0
        ann_factor = math.sqrt(annual_bars)
        if len(equity_curve) > 1:
            bar_returns = np.diff(equity_curve) / (equity_curve[:-1] + 1e-9)
            mean_return = np.mean(bar_returns)
            std_return = np.std(bar_returns)
            sharpe_ratio = float(mean_return / (std_return + 1e-9) * ann_factor) if std_return > 0 else 0.0
            # Downside deviation: только отрицательные доходности
            negative_returns = bar_returns[bar_returns < 0]
            if len(negative_returns) > 0:
                downside_dev = np.sqrt(np.mean(negative_returns ** 2))
                sortino_ratio = mean_return / (downside_dev + 1e-9)
            else:
                sortino_ratio = mean_return / 1e-9  # нет отрицательных — идеально
            sortino_annualized = float(sortino_ratio * ann_factor)
        else:
            sortino_ratio = 0.0
            sortino_annualized = 0.0
            sharpe_ratio = 0.0

        if not quiet:
            logger.info(f"Refactored Cross-Margin Backtest for {base_ticker}:")
            logger.info(f"Profit: {profit_pct:+.2f}% | Bot MaxDD: {max_dd_pct:.2f}% | Account MaxDD: {account_max_dd_pct:.2f}% | Cycles: {state.cycles}")
            logger.info(f"Sortino (ann/raw): {sortino_annualized:.4f} / {sortino_ratio:.6f} | Sharpe (ann): {sharpe_ratio:.4f}")
            logger.info(f"Asset Change: {asset_chg_pct:+.2f}% | SAFE Reserve: {state.siphoning_reserve:.2f} USDT")
            logger.info(f"Skipped Expansions: {state.skipped_expansions_counter} | Stops: {state.stops_counter} | Liqs: {state.liquidations_counter}")
            logger.info(f"Trend Guard blocks: {tg_blocked_count} | Velocity Guard blocks: {vg_blocked_count} | Trend-add blocks: {trend_add_blocks}")
            logger.info(f"Share trailing LONG/SHORT: distance={trail_distance:g} | model=pullback_rebound | consumed fills={state.share_trail_consumes}")
            if sim:
                s = sim.get_summary()
                logger.info(f"Market Orders: {s['filled']}/{s['attempted']} filled")

        final_price = Decimal(str(close_prices[-1])) if len(close_prices) else Decimal('0')
        final_unrealized = Decimal('0')
        if state.pos_long > 0:
            final_unrealized += inverse_pnl(state.pos_long, state.long_entry_price, final_price)
        if state.pos_short > 0:
            final_unrealized += inverse_pnl(state.pos_short, state.short_entry_price, final_price, -1)
        final_tpv = state.get_tpv(final_price)
        final_tpv_with_reserve = final_tpv + state.siphoning_reserve
        expected_tpv = state.accounting_equity(final_price)
        residual = final_tpv_with_reserve - expected_tpv
        tolerance = max(Decimal('1e-6'), abs(expected_tpv) * Decimal('1e-9'))

        return {
            "market": "BINANCE_COIN_M",
            "currency": market["margin_asset"],
            "contract_size_usd": float(contract_face),
            "virtual_coin": float(state.virt_debt),
            "initial_usd_equivalent": safe_floor if opening_bars else initial_capital * first_price,
            "final_usd_equivalent": float(usd_curve[-1]),
            "external_margin_initial_coin": cash_reserve_usdt,
            "external_margin_end_coin": float(state.account_free_margin),
            "maintenance_price_basis": "historical mark OHLC" if opening_bars else "COIN-M trade OHLC proxy",
            "valuation_price_basis": "spot USD via USDT" if opening_bars else "COIN-M trade price proxy",
            "historical_funding_events": safe_funding_n,
            "historical_funding_coin": float(safe_funding),
            "external_safe_coin": float(state.external_safe_coin),
            "external_safe_usd": float(state.external_safe_coin) * valuation_prices[-1],
            "external_safe_transfers": state.external_safe_log,
            "external_safe_blocked_bars": safe_skips,
            "min_available_margin_coin": margin_min,
            "min_available_ex_starting_external_coin": None if margin_min is None else margin_min - cash_reserve_usdt,
            "min_over_maintenance_ex_starting_external_coin": None if margin_maintenance_min is None else margin_maintenance_min - cash_reserve_usdt,
            "max_dd_usd_pct": max_dd_usd_pct,
            "status": status,
            "stopped_bar": stopped_bar,
            "profit_pct": float(profit_pct),
            "max_dd_pct": float(max_dd_pct),
            "account_max_dd_pct": float(account_max_dd_pct),
            "cycles": int(state.cycles),
            "asset_chg_pct": float(asset_chg_pct),
            "siphoning_reserve": float(state.siphoning_reserve),
            "skipped_expansions": int(state.skipped_expansions_counter),
            "partial_expansions": sum(
                1 for rb in state.rebalance_log for a in rb.get("actions_detail", [])
                if a.get("status") == "partial" and not a.get("is_reduction")
            ),
            "skipped_actions": sum(
                1 for rb in state.rebalance_log for a in rb.get("actions_detail", [])
                if a.get("status") == "skipped"
            ),
            "liquidations": int(state.liquidations_counter),
            "trailing_stops": int(state.stops_counter),
            "trailing_stop_triggered": state.stops_counter > 0,
            "trend_guard_blocks": int(tg_blocked_count),
            "velocity_guard_blocks": int(vg_blocked_count),
            "trend_add_blocks": int(trend_add_blocks),
            "htf_bias": {
                "enabled": bool(htf_pp_cfg > 0),
                "pp": float(htf_pp_cfg),
                "mode": htf_mode,
                "signal_source": "virtual_5m_portfolio",
                "interval_minutes": 5,
                "base_shares": {"long": 0.25, "short": 0.25, "virt": 0.5},
                "final_pp": float(htf_bias_pp),
                "max_abs_pp": float(htf_max_abs_pp),
                "updates": int(htf_updates),
                "switches": int(htf_switches),
                "nonzero_bars": int(htf_nonzero_bars),
                "signal_counts": dict(htf_signal_counts),
            },
            "sortino_ratio": float(sortino_ratio),
            "sortino_annualized": float(sortino_annualized),
            "sharpe_ratio": float(sharpe_ratio),
            "equity_curve": equity_curve.tolist(),
            "equity_usd_curve": usd_curve.tolist(),
            "fills": state.fills,
            "fill_count": state.fill_count,
            "exchange_fill_count": int(state.fill_count - state.internal_transfer_count),
            "internal_transfer_count": int(state.internal_transfer_count),
            "accounting": {
                "expected_tpv": float(expected_tpv),
                "actual_tpv": float(final_tpv_with_reserve),
                "residual": float(residual),
                "tolerance": float(tolerance),
                "ok": abs(residual) <= tolerance,
            },
            "accounting_ok": bool(abs(residual) <= tolerance),
            "accounting_residual": float(residual),
            "cash_invariant_violation": state.cash_invariant_violation,
            "initial_formation": state.initial_formation,
            "initial_build_pending": state.initial_build_pending,
            "events": state.events,
            "rebalances": state.rebalance_log,
            "siphoning_log": state.siphoning_log,
            "initial_capital": float(initial_capital),
            "trading_initial_capital": float(trading_initial_capital),
            "cash_reserve_usdt": float(state.account_free_margin),
            "profit_budget": state.profit_book.get("profit_budget"),
            "final_equity": float(equity_curve[-1]),
            "final_tpv": float(final_tpv_with_reserve),
            "final_unrealized_pnl": float(final_unrealized),
            "realized_pnl_total": float(state.realized_total),
            "commission_paid": float(state.commission_paid),
            "funding_model": state.funding_model,
            "funding_paid": float(state.funding_paid),
            "normalization_liabilities": {"cash": str(state.cash_normalization_liability),
                                            "virtual": str(state.virtual_normalization_liability)},
            "emergency_margin_used": float(state.emergency_margin_used),
            "emergency_loss_uncovered": float(state.emergency_loss_uncovered),
            "funding_from_virtual": float(state.funding_from_virtual),
            "funding_from_reserve": float(state.funding_from_reserve),
            "funding_accounting_offset": float(state.funding_accounting_offset),
            "actual_portfolio_equity": float(final_tpv_with_reserve + state.funding_accounting_offset),
            "funding_reserve_shortfall": float(state.funding_reserve_shortfall),
            "funding_source": "none" if funding_model == "disabled" else "cash_reserve_usdt",
            "funding_strategy_accounting": "external_reserve_only",
            "funding_amount_basis": ("disabled" if funding_model == "disabled" else "signed_amount" if funding_model == "signed_actual" else "legacy_rate"),
            "portfolio_profit_after_funding": float(final_tpv_with_reserve - Decimal(str(initial_capital)) - state.funding_paid),
            "funding_events": [f for f in state.fills if f.get("trigger") == "funding_shortfall"],
            "funding_halt_active": state.funding_halt_active,
            "slippage_paid": float(state.slippage_paid),
            "liquidation_loss_total": float(state.liquidation_loss_total),
            "open_positions_contracts": {"long": int(state.pos_long / contract_face), "short": int(state.pos_short / contract_face)},
            "ticker": base_ticker,
            "share_trail": state.share_trail,
            "share_trail_spec": state.share_trail_spec,
            "share_trail_signals": int(state.share_trail_signals),
            "share_trail_consumes": int(state.share_trail_consumes),
            "settings": {
                "fuse_enabled": fuse_enabled,
                "liquidation_distance_warn_pct": float(portfolio_cfg.get("liquidation_distance_warn_pct", 15.0)),
                "liquidation_distance_crit_pct": float(portfolio_cfg.get("liquidation_distance_crit_pct", 8.0)),
                "post_factum_liquidation_check": post_factum_liquidation_check,
                "commission_pct": float(sim.commission_pct),
                "slippage_pct": float(slippage),
                "targets": {k: {"share": float(v.get("share", 0.0)), "leverage": float(v.get("leverage", 1))}
                            for k, v in targets.items()},
                "thresholds": {"surplus": float(threshold_surplus), "deficit": float(threshold_deficit)},
                "share_basis_scale": share_basis_scale,
                "effective_share_thresholds": {"surplus": threshold_surplus * share_basis_scale,
                                               "deficit": threshold_deficit * share_basis_scale},
                "external_safe_floor_usd": safe_floor,
                "external_safe_source": "unpledged_virtual",
                "funding_rate_per_day": float(daily_funding_rate),
                "bars_per_day": int(bars_per_day),
                "trailing_stop_pct": float(trailing_stop_pct),
                "trailing_stop_activation_pct": float(trailing_stop_activation_pct),
                "trailing_stop_timeout_sec": int(trailing_stop_timeout_sec),
                "max_drawdown_limit_pct": float(max_drawdown_limit_pct),
                "max_drawdown_basis": "portfolio_equity_peak",
                "max_drawdown_cooldown_days": max_drawdown_cooldown_days,
                "max_drawdown_cooldown_bars": max_drawdown_cooldown_bars,
                "cooldown_bars": int(cooldown_bars_duration),
                "min_notional_usdt": float(min_notional_usdt),
                "share_trail_distance": float(trail_distance),
                "htf_bias_pp": float(htf_pp_cfg),
                "htf_mode": htf_mode,
                "trend_add_block": portfolio_cfg.get("trend_add_block"),
                "account_free_margin": float(cash_reserve_usdt),
            },
            "data_window": data_window
        }
    except Exception as e:
        logger.error(f"Backtest failed: {e}")
        traceback.print_exc()
        return None


def self_test_coin_m() -> None:
    d = Decimal
    assert abs(inverse_pnl(d(1000), d(10000), d(20000)) - d("0.05")) < d("1e-24")
    assert abs(inverse_pnl(d(1000), d(10000), d(20000), -1) + d("0.05")) < d("1e-24")
    assert abs(inverse_entry(d(100), d(10000), d(100), d(20000)) - d(200) / d("0.015")) < d("1e-22")
    assert quantize_qty(d(749), d(100)) == d(700)
    assert quantize_qty(d(749), d(10)) == d(740)
    assert coin_fill_price("BUY", d("100.01"), d("0"), d("0.1")) == d("100.1")
    assert coin_fill_price("SELL", d("100.01"), d("0"), d("0.1")) == d("100.0")
    sim = MarketOrderSlippageSimulator(commission_pct=0.001, slippage_pct=0)
    assert sim.simulate_market_execution("BUY", d(1000), d(10000))[1] == d("0.0001")
    state = BacktestState(initial_capital=d(1), base_ticker="BTCUSD_PERP", val_cash=d("0.5"), virt_debt=d("0.5"))
    state.account_free_margin = d("0.1")
    state.pos_long = d(1000)
    state.long_entry_price = d(10000)
    state.val_cash -= state.margin_long()
    assert abs(state.get_tpv(d(20000)) - d("1.05")) < d("1e-24")
    assert state.check_accounting(d(20000), 0) == 0
    before = state.cross_margin_distance_pct(d(20000), d("0.004"))
    state.virt_debt += d(1)
    assert state.cross_margin_distance_pct(d(20000), d("0.004")) == before
    state.account_free_margin += d("0.1")
    assert state.cross_margin_distance_pct(d(20000), d("0.004")) > before
    c = CoinPortfolioCalculator({"BTCUSD_PERP_LONG": 1000}, 20000, 0.5, 0, long_entry_price=10000,
        virt_debt=0.5, base_ticker="BTCUSD_PERP", targets={"BASE_LONG": {"leverage": 3}})
    assert abs(c.tpv - d("1.05")) < d("1e-24")
    state = BacktestState(initial_capital=d(2), base_ticker="BTCUSD_PERP", val_cash=d("1.16"),
                          virt_debt=d(".8"), pos_long=d(1000), pos_short=d(1000),
                          long_entry_price=d(10000), short_entry_price=d(10000))
    balance, required = state.safe_margin(d(10000))
    assert not state.transfer_external_safe(d(".9"), d(10000), d(".004"), 1)
    assert state.transfer_external_safe(d(".1"), d(10000), d(".004"), 1)
    assert state.safe_margin(d(10000)) == (balance, required)
    assert state.external_safe_coin == d(".1") and state.virt_debt == d(".7")
    assert state.check_accounting(d(10000), 1) == 0
    state.val_cash = d("-.1")
    assert not state.transfer_external_safe(d(".1"), d(10000), d(".004"), 2)
    assert len(state.external_safe_log) == 1
    print("PASS: inverse contracts, ledger, separate collateral and external SAFE gates")


def coin_report(value):
    # Legacy action keys are kept inside the strategy contract, not in exported files.
    if isinstance(value, dict):
        return {key.replace("_usdt", "_coin") if key not in {"initial_usd_equivalent", "final_usd_equivalent", "contract_size_usd", "min_notional_usdt"} else ("min_contract_notional_usd" if key == "min_notional_usdt" else key): coin_report(item) for key, item in value.items()}
    if isinstance(value, list):
        return [coin_report(item) for item in value]
    return value


def write_equity_html(result, data_dir, path):
    import plotly.graph_objects as go

    window = result["data_window"]
    equity = np.asarray(result["equity_curve"], dtype=float)
    start, stop = window["offset"], window["offset"] + len(equity)
    candles = pd.read_feather(data_dir / window["feather"], columns=["time", "close"]).iloc[start:stop]
    times = pd.to_datetime(candles["time"], utc=True)
    prices = candles["close"].to_numpy(dtype=float)
    if (not len(equity) or len(prices) != len(equity) or len(equity) != window["bars"]
            or times.iloc[0].strftime("%Y-%m-%d %H:%M") != window["start_utc"]
            or times.iloc[-1].strftime("%Y-%m-%d %H:%M") != window["end_utc"]
            or not np.isfinite(equity).all() or not (np.isfinite(prices) & (prices > 0)).all()):
        raise ValueError("Equity and archived close prices must cover the same valid minute window")
    usd = np.asarray(result["equity_usd_curve"], dtype=float)
    if not np.isclose(usd[-1], result["final_usd_equivalent"], rtol=1e-10, atol=1e-8):
        raise ValueError("Last USD point does not match the backtest report")

    # Retain both curves' local extremes without loading half a million points into a mobile chart.
    selected = {0, len(equity) - 1}
    if len(equity) > 7200:
        step = math.ceil(len(equity) / 1800)
        for low in range(0, len(equity), step):
            for values in (equity, usd):
                block = values[low:low + step]
                selected.update((low + int(block.argmin()), low + int(block.argmax())))
        indices = sorted(selected)
    else:
        indices = slice(None)

    x = times.iloc[indices].dt.strftime("%Y-%m-%d %H:%M").tolist()
    currency = result["currency"]
    ticker = result["ticker"]
    fig = go.Figure([
        go.Scatter(x=x, y=equity[indices], name=f"Equity ({currency})", yaxis="y",
                   line={"color": "#2b6cb0", "width": 2}, hovertemplate=f"%{{y:.8f}} {currency}<extra></extra>"),
        go.Scatter(x=x, y=usd[indices], name="Equity (USD)", yaxis="y2",
                   line={"color": "#b45309", "width": 2, "dash": "dot"},
                   hovertemplate="%{y:,.2f} USD<extra></extra>"),
    ])
    fig.update_layout(
        title=f"{ticker} · COIN-M portfolio equity",
        xaxis={"title": "Time (UTC)", "type": "date"},
        yaxis={"title": f"Portfolio equity ({currency})", "side": "left"},
        yaxis2={"title": "Portfolio equity (USD)", "overlaying": "y", "side": "right", "showgrid": False},
        hovermode="x unified", template="plotly_white",
        legend={"orientation": "h", "y": 1.12}, margin={"l": 70, "r": 75, "t": 95, "b": 65},
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        fig.write_html(handle, include_plotlyjs=True, full_html=True, auto_open=False,
                       config={"responsive": True, "displaylogo": False})


def main():
    from datetime import UTC, datetime
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Offline Binance COIN-M backtest (inverse contracts)")
    parser.add_argument("--config", type=Path, default=root / "config_coinm.json")
    parser.add_argument("--data-dir", type=Path, default=root / "data" / "coinm")
    parser.add_argument("--ticker", choices=tuple(COIN_M_SPECS), default="BTCUSD_PERP",
                        type=lambda value: value.strip().upper().removesuffix("_PERP") + "_PERP")
    parser.add_argument("--days", type=float, default=365)
    parser.add_argument("--safe-market-dir", type=Path, help="Aligned auxiliary spot/mark/funding Feather files; otherwise use futures-price proxies and no funding")
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--out", type=Path, help="Optional new JSON output; never overwrites")
    parser.add_argument("--html", type=Path, help="Override the standalone HTML chart path; never overwrites")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test_coin_m()
        return 0
    if not math.isfinite(args.days) or args.days <= 0:
        parser.error("--days must be finite and positive")
    if args.out and args.out.exists():
        parser.error("--out already exists")
    if args.html and (args.html.suffix.lower() != ".html" or args.html.exists()
                      or (args.out and args.html.resolve() == args.out.resolve())):
        parser.error("--html must be a new .html path distinct from --out")
    result = asyncio.run(run_backtest(str(args.config), str(args.data_dir), ticker_override=args.ticker,
                                     days=args.days, since_utc=args.since, until_utc=args.until, quiet=True,
                                     safe_market_dir=str(args.safe_market_dir) if args.safe_market_dir else None))
    if result is None:
        return 1
    keys = ('market', 'ticker', 'currency', 'status', 'contract_size_usd', 'initial_capital', 'final_equity',
            'initial_usd_equivalent', 'final_usd_equivalent', 'virtual_coin', 'external_margin_initial_coin',
            'external_margin_end_coin', 'profit_pct', 'max_dd_pct', 'account_max_dd_pct', 'cycles',
            'liquidations', 'accounting_ok', 'commission_paid', 'siphoning_reserve', 'initial_build_pending',
            'maintenance_price_basis', 'valuation_price_basis', 'max_dd_usd_pct', 'external_safe_coin',
            'external_safe_usd', 'external_safe_transfers', 'historical_funding_events', 'data_window')
    print(json.dumps({key: result[key] for key in keys}, indent=2))
    if args.out:
        with args.out.open('x', encoding='utf-8') as f:
            json.dump(coin_report(result), f, ensure_ascii=False)
    if result["status"] != "completed" or not result["accounting_ok"] or result["initial_build_pending"]:
        return 2
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    chart = args.html or root / "reports" / "coinm" / f"{args.ticker}_equity_{stamp}.html"
    write_equity_html(result, args.data_dir, chart)
    print(f"Equity chart (HTML): {chart.resolve().as_uri()}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
