# Discrepancy Report

## Config Discrepancy: siphoning_threshold_pct

| Config File | siphoning_threshold_pct |
|-------------|------------------------|
| `config.json` (working) | 2.85 |
| `current_config_17t.json` (baseline for 17 tickers) | 3.0 |

**Impact**: These are NOT comparable runs. The working config uses 2.85%, the 17-ticker baseline uses 3.0%.

**Action**: Per instructions, do NOT fix the working config. Report the discrepancy and do not compare runs with different siphoning thresholds. The baseline for this optimization is `current_config_17t.json` with siphoning_threshold_pct = 3.0.

---

## Baseline Comparison

| Metric | Last Comparable Benchmark | Fresh Baseline (current_config_17t.json) | Difference |
|--------|---------------------------|------------------------------------------|------------|
| Cash after stop | 46,629.65 USDT | 44,392.01 USDT | -2,237.64 USDT |
| Return | +174.29% | +161.13% | -13.16 pp |
| Profitable tickers | 14/17 | 13/17 | -1 |
| Losing tickers | 3/17 | 4/17 | +1 |
| Worst Bot MaxDD | 415.03% (IRYSUSDT) | 450.48% (IRYSUSDT) | +35.45% |
| Max Account MaxDD | 5.03% | 5.03% (AKEUSDT) | 0% |
| Liquidations | 0 | 0 | 0 |
| Errors | 0 | 0 | 0 |
| Completion | 17/17 | 17/17 | - |

**Conclusion**: Fresh baseline differs from last comparable benchmark. Proceeding with fresh baseline (44,392.01 USDT) as the reference for all subsequent trials.

---

## Weak Tickers Identified (from fresh baseline)

1. **BREVUSDT**: -261.76% profit, 238.56% MaxDD — worst profit
2. **SOPHUSDT**: -183.33% profit, 158.70% MaxDD — 2nd worst profit
3. **NEARUSDT**: -110.03% profit, 201.73% MaxDD — 3rd worst profit
4. **ZECUSDT**: -47.76% profit, 208.37% MaxDD — 4th worst profit
5. **IRYSUSDT**: 450.48% Bot MaxDD — worst bot MaxDD (stress test)

---

## Parameter Candidates for Testing (based on prior evidence + weak ticker analysis)

### High Priority (prior evidence of improvement)
1. **toxic_cooldown_days**: 0.0831 → test 0.078945 (-5%) — prior: +79 USDT
2. **net_move_block_pct**: 2.14 → test 2.247 (+5%) — prior: +66 USDT
3. **trend_eff_threshold**: 0.609 → test 0.63945 (+5%) — prior: +24 USDT

### Medium Priority (weak ticker relevant)
4. **trend_lookback_bars**: 26 → test 24 (-7.7%) — prior: +1 USDT
5. **rebalance_share_trail_distance**: 0.0342 → test 0.03249 (-5%) / 0.03591 (+5%) — prior: worse at +5%
6. **max_price_velocity_pct**: 1.65 → test 1.5675 (-5%) / 1.7325 (+5%) — prior: worse at -5%

### Low Priority (no prior sensitivity)
- equity_trailing_stop_* (disabled at high values)
- max_drawdown_limit (100%)
- max_spread_pct (0.15%)
- net_move_window_sec (72)
- trend_add_block_* 
- trend_min_move_pct (0.347%)
- velocity_window_sec (39.8)

---

## Sequential Optimization Plan

Start with **toxic_cooldown_days** at -5% (0.078945) — strongest prior signal for cash improvement.