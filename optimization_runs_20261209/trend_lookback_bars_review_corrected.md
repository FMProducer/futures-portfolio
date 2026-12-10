# Trend Lookback Bars — Corrected Review

**Date**: 2026-12-10  
**Source artifacts**: `optimization_runs_20261209/`  
**No new backtests run** — this report corrects the previous analysis using only saved logs, configs, and passport.

---

## 1. How `trend_lookback_bars` Is Converted to Integer

**File**: `C:/Python/Prosperous_Bot/futures_portfolio/backtest/backtest_rebalance.py`  
**Line**: 796  
**Code**: `tg_trend_bars = int(guards_cfg.get("trend_lookback_bars", 30))`

**File**: `C:/Python/Prosperous_Bot/futures_portfolio/core/backtest_rules.py`  
**Line**: 22  
**Code**: `window = int(safety.get("trend_lookback_bars", 30))`

The engine uses **`int()` (truncation toward zero)**, not rounding.  
For positive values this is equivalent to `math.floor()`.

---

## 2. Actual Integer Values Tested vs JSON Config Values

| Trial | JSON Config Value | Engine Value (`int()`) | In ±5% of Baseline (26)? | Notes |
|-------|-------------------|------------------------|--------------------------|-------|
| Baseline | 26 | **26** | — | Reference |
| 4a | 24.7 | **24** | **No** (−7.7%) | Outside ±5%, excluded from ranking |
| 4b | 27.3 | **27** | Yes (+3.8%) | |
| 4c | 25.35 | **25** | Yes (−3.8%) | |
| 4d | 26.65 | **26** | Yes (+2.5%) | **Duplicate of baseline** (identical metrics) |

**Correction**: Previous report grouped 4a and 4c as "≈25" — they are **different integer values** (24 vs 25). 4a is outside the ±5% band and must be excluded.

---

## 3. Baseline Trailing Stops — Corrected

**Baseline log** (`baseline_run.log`, final summary line):
```
trailing stops 2 из 2 тикеров | ликвидаций 0 из 0 тикеров
```

**Previous report stated**: "Baseline: 0 trailing stops" — **incorrect**.  
**Actual**: **2 trailing stops** (matches trial 4b and 4d).

---

## 4. Trial 3d vs Trial 4b — Different Configurations

| Parameter | Trial 3d (`trend_eff_threshold`) | Trial 4b (`trend_lookback_bars`) |
|-----------|----------------------------------|----------------------------------|
| `trend_lookback_bars` (JSON) | 26 | 27.3 |
| `trend_lookback_bars` (engine) | **26** | **27** |
| `trend_eff_threshold` (JSON) | **0.624225** | 0.609 |
| `trend_eff_threshold` (engine) | **0.624225** | 0.609 |

**IRYSUSDT MaxDD**: Both show **403.23%**.  
**Previous report claimed**: "Same lookback=27 produces identical MaxDD but different trajectories" — **incorrect**. Trial 3d uses lookback=26 (engine), trial 4b uses lookback=27 (engine). The MaxDD coincidence does **not** imply same trajectory. Logs do not contain per-bar equity curves; no evidence exists for "different entries/exits before peak."

---

## 5. BLESSUSDT and NEARUSDT — Corrected Numbers

### Baseline (from `baseline_run.log`, final ranking lines):
```
ТОП-5: BULLAUSDT +474.07% (DD 231.54%), BTWUSDT +431.85% (DD 363.29%), JCTUSDT +407.40% (DD 100.77%), AGTUSDT +400.22% (DD 131.04%), BLESSUSDT +385.64% (DD 198.34%)

ХУДШИЕ-5: BREVUSDT -263.48% (DD 242.06%), SOPHUSDT -163.91% (DD 140.89%), NEARUSDT -113.85% (DD 197.21%), PROMUSDT +29.85% (DD 272.11%), INJUSDT +59.35% (DD 57.88%)
```

| Ticker | Baseline Profit | Baseline MaxDD | Trial 4b Profit | Trial 4b MaxDD | Δ Profit | Δ MaxDD |
|--------|-----------------|----------------|-----------------|----------------|----------|---------|
| **BLESSUSDT** | **+385.64%** | **198.34%** | +384.68% | 194.77% | −0.96 pp | −3.57 pp |
| **PROMUSDT** | +29.85% | 272.11% | +30.26% | 272.57% | +0.41 pp | +0.46 pp |
| **NEARUSDT** | −113.85% | 197.21% | **−138.36%** | **221.13%** | **−24.51 pp** | **+23.92 pp** |

**Corrections**:
- **+29.85% / 272.11% belongs to PROMUSDT**, not BLESSUSDT (previous report swapped them).
- **BLESSUSDT baseline is +385.64% / 198.34%** — trial 4b is nearly identical, not a "sharp improvement."
- **NEARUSDT worsens materially** in 4b: profit drops 24.5 pp, MaxDD rises 23.9 pp. This is a real deterioration even if portfolio-level metrics improve.

---

## 6. Re-Ranking Valid Integer Values (25, 26, 27)

**Constraints** (all must pass):
- 17/17 completed ✅
- ≥14 profitable, ≤3 losing ✅
- 0 liquidations, 0 errors ✅
- Cash After Stop: **not a filter**; used only as tiebreaker when unrounded Bot MaxDD is equal

### Results from Saved Artifacts

| Engine Value | Trial | Cash After Stop (USDT) | Bot MaxDD (Worst Ticker) | Account MaxDD | Profitable | Trailing Stops | Notes |
|--------------|-------|------------------------|--------------------------|---------------|------------|----------------|-------|
| **25** | 4c | 46,443.99 | **403.88%** (IRYSUSDT) | 5.01% (AKEUSDT) | 14 | 3 | |
| **26** | Baseline / 4d | 46,629.65 | **415.03%** (IRYSUSDT) | 5.03% (AKEUSDT) | 14 | 2 | 4d = duplicate |
| **27** | 4b | 46,623.19 | **403.23%** (IRYSUSDT) | 5.02% (AKEUSDT) | 14 | 2 | |

**Primary metric**: Minimum worst Bot MaxDD across all 17 tickers.

| Rank | Value | Worst Bot MaxDD | Margin vs Baseline | Cash After Stop | Verdict |
|------|-------|-----------------|-------------------|-----------------|---------|
| **1** | **27** | **403.23%** | **−11.80 pp** | 46,623.19 (−6.46) | **Best on primary metric** |
| 2 | 25 | 403.88% | −11.15 pp | 46,443.99 (−185.66) | Close 2nd |
| 3 | 26 | 415.03% | 0.00 pp | 46,629.65 | Baseline |

**Note**: All Bot MaxDD values are **rounded to 2 decimals** in logs. Unrounded values unavailable. Tiebreaker not needed (403.23% < 403.88%).

**Candidate**: `trend_lookback_bars = 27` (trial 4b) — lowest worst Bot MaxDD, meets all constraints.  
**Status**: **Approved as new baseline for further offline optimisation**. Not cleared for REAL deployment. Stability on unseen data not validated.

---

## 7. Holdout / Unused Chronological Period — Answers

### a) Does an unused chronological period exist in the feather files?

**Неиспользованное окно не подтверждено.**  
- Each feather file contains ~525,600–527,040 bars (1-minute bars ≈ 366 days).
- `48h_test.py --days 366` reads the **entire file** (see baseline log: "Window: 2025-12-02 22:00:00+00:00 -> 2026-12-03 21:59:00+00:00 (527040 bars)").
- `baseline_passport.json` records SHA-256 hashes of **full feather files**, not sub-periods.
- No per-bar equity curves or intermediate snapshots saved in artifacts.
- **Absence of date-range flags in `48h_test.py` does not prove such a window cannot exist** — but no evidence of one was found in artifacts or code.

### b) Can it be specified via existing offline interface without modifying `48h_test.py`?

**No.**  
- `48h_test.py` CLI accepts only `--days` (backtest length) and `--config`.
- No `--start-date`, `--end-date`, `--train-split`, `--walk-forward` or similar flags.
- `backtest_period_days` and `scanner_period_days` in config are **warm-up windows**, not data splits.
- No holdout mechanism exists in current code or CLI.

**Conclusion**: No chronological holdout available for validation. Stability on unseen data remains unproven.

---

## 8. Candidate Config (Only Change from Baseline)

```json
{
  "portfolios": [{
    "safety_guards": {
      "trend_lookback_bars": 27,
      "trend_eff_threshold": 0.609,
      "net_move_block_pct": 2.14,
      "toxic_cooldown_days": 0.0831
    }
  }]
}
```

**Single field changed**: `portfolios[0].safety_guards.trend_lookback_bars = 27` (was 26).

---

## 9. Artifact References

| Artifact | Path |
|----------|------|
| Baseline passport (hashes, metrics) | `optimization_runs_20261209/baseline_passport.json` |
| Baseline run log | `optimization_runs_20261209/baseline_run.log` |
| Trial 4a config | `optimization_runs_20261209/trial_4a_trend_lookback_24.7.json` |
| Trial 4a log | `optimization_runs_20261209/trial_4a.log` |
| Trial 4b config | `optimization_runs_20261209/trial_4b_trend_lookback_27.3.json` |
| Trial 4b log | `optimization_runs_20261209/trial_4b.log` |
| Trial 4c config | `optimization_runs_20261209/trial_4c_trend_lookback_25.35.json` |
| Trial 4c log | `optimization_runs_20261209/trial_4c.log` |
| Trial 4d config | `optimization_runs_20261209/trial_4d_trend_lookback_26.65.json` |
| Trial 4d log | `optimization_runs_20261209/trial_4d.log` |
| Previous summary (uncorrected) | `optimization_runs_20261209/trend_lookback_bars_summary.json` |
| Engine conversion (backtest_rebalance.py) | `backtest/backtest_rebalance.py:796` |
| Engine conversion (backtest_rules.py) | `core/backtest_rules.py:22` |

---

## 10. Short Verdict

- **trend_lookback_bars = 27** is the best candidate on the tested grid (25, 26, 27) by worst Bot MaxDD (403.23% vs 415.03% baseline).
- **All constraints met**: 17/17 complete, 14 profitable, 0 liquidations/errors, Account MaxDD 5.02%.
- **Cash After Stop**: 46,623.19 USDT (−6.46 vs baseline) — acceptable tiebreaker.
- **NEARUSDT deteriorates** (−24.5 pp profit, +23.9 pp MaxDD); BLESSUSDT unchanged; IRYSUSDT improves.
- **Неиспользованное окно не подтверждено** — stability on unseen data unproven.
- **Approved as new baseline for further offline optimisation**. Not cleared for REAL deployment. Next justified step: re-optimise `trend_eff_threshold` with lookback=27 fixed, then re-check `net_move_block_pct` and `toxic_cooldown_days` in that context.

---

**Report saved to**: `optimization_runs_20261209/trend_lookback_bars_review_corrected.md`  
**Primary artifacts unmodified**.