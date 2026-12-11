import asyncio
import re
import sys
import argparse
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from backtest.backtest_rebalance import run_backtest
from reports.equity_chart import write_equity_chart
from reports.backtest_window import covers_window, scan_shared_window

async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=str, default=str(ROOT / "config.json"))
    parser.add_argument("--days", type=float, default=4.0)
    args = parser.parse_args()

    files = (ROOT / "data").glob("*.feather")
    tickers = sorted({
        match.group(1).upper()
        for path in files
        if (match := re.match(r"^([A-Za-z0-9]+USDT)(?:_|$)", path.stem, re.I))
    })

    data_dir = ROOT / "data"
    days = 366  # existing maximum per run
    shared, excluded = scan_shared_window(data_dir, tickers, days * 1440)
    if excluded:
        print("Исключены до прогона:")
        for ticker, reason in sorted(excluded.items()):
            print(f"  {ticker}: {reason}")
    if shared is None:
        print("Нет общего непрерывного окна для двух или более тикеров; бэктесты не запущены.")
        return
    print(f"Общее окно UTC: {shared.start_utc} -> {shared.end_utc} | "
          f"{shared.bars} минутных баров | {len(shared.tickers)}/{len(tickers)} тикеров")
    print("Тикеры в окне: " + ", ".join(shared.tickers))

    results = []
    failed = []

    for ticker in shared.tickers:
        print(f"\n========== {ticker} ==========", flush=True)
        try:
            result = await run_backtest(
                config_path=args.config,
                data_dir=str(ROOT / "data"),
                ticker_override=ticker,
                live_mode=False,
                days=days,
                since_utc=shared.start_utc,
                until_utc=shared.end_utc,
                quiet=False,
            )
            if result is None:
                failed.append(ticker)
            elif not covers_window(result, shared):
                failed.append(ticker)
                print(f"ERROR {ticker}: бэктест не покрыл общее окно целиком", flush=True)
            else:
                results.append(result)
        except Exception as error:
            failed.append(ticker)
            print(f"ERROR {ticker}: {error}", flush=True)

    if not results:
        print(f"\nНет успешных результатов. Ошибки: {', '.join(failed) or 'нет файлов'}")
        return

    if failed:
        print("Сводка и график полного роя не построены: не все допущенные тикеры завершили общее окно.")
        return

    n = len(results)
    avg_profit = sum(r["profit_pct"] for r in results) / n
    avg_dd = sum(r["max_dd_pct"] for r in results) / n
    positive = sum(r["profit_pct"] > 0 for r in results)
    total = lambda key: sum(r.get(key, 0) for r in results)
    mean = lambda rows, key: (sum(r.get(key, 0) for r in rows) / len(rows)) if rows else 0.0

    profits = np.array([r["profit_pct"] for r in results], dtype=float)
    bot_dds = np.array([r["max_dd_pct"] for r in results], dtype=float)
    acct_dds = np.array([r.get("account_max_dd_pct", 0.0) for r in results], dtype=float)
    sharpes = np.array([r.get("sharpe_ratio", 0.0) for r in results], dtype=float)
    sortinos = np.array([r.get("sortino_ratio", 0.0) for r in results], dtype=float)
    best = max(results, key=lambda r: r["profit_pct"])
    worst = min(results, key=lambda r: r["profit_pct"])
    dd_worst = max(results, key=lambda r: r["max_dd_pct"])
    acct_dd_worst = max(results, key=lambda r: r.get("account_max_dd_pct", 0.0))
    winners = [r for r in results if r["profit_pct"] > 0]
    losers = [r for r in results if r["profit_pct"] < 0]
    cycles = total("cycles")
    windows = [r.get("data_window", {}) or {} for r in results]
    bars = [w.get("bars") for w in windows if w.get("bars")]

    print("\n========== ОБЩИЙ РЕЗУЛЬТАТ ==========")
    start_capital = total("initial_capital")
    # live-кошелёк не обнуляется при ликвидации: сумма = equity бэктеста + реальный баланс кошелька
    cash_after_stop = total("final_equity") + total("liquidation_loss_total")
    print(f"Денег на счёте после остановки всех ботов: {cash_after_stop:.2f} USDT "
          f"({(cash_after_stop / start_capital - 1) * 100:+.2f}%) | equity бэктеста {total('final_equity'):.2f} "
          f"| корректировка ликвидаций {total('liquidation_loss_total'):+.2f}")
    print(f"Тикеров: {n} из {len(tickers)} | В плюсе: {positive} | В минусе: {sum(r['profit_pct'] < 0 for r in results)}")
    print(f"Средний Profit: {avg_profit:+.2f}% | Средний MaxDD: {avg_dd:.2f}% | Циклы: {total('cycles')}")
    print(f"SAFE Reserve: {total('siphoning_reserve'):.2f} USDT | Комиссии: {total('commission_paid'):.2f} USDT")
    print(f"Skipped Expansions: {total('skipped_expansions')} | Stops: {total('trailing_stops')} | Liqs: {total('liquidations')}")
    print(f"Trend Guard: {total('trend_guard_blocks')} | Velocity Guard: {total('velocity_guard_blocks')} | Trend-add: {total('trend_add_blocks')}")
    print(f"Исполнений: {total('exchange_fill_count')} | Share trailing fills: {total('share_trail_consumes')}")

    print(f"Успешность: {positive}/{n} в плюсе ({positive / n * 100:.1f}%) | в минусе {len(losers)} | без изменения {n - positive - len(losers)}")
    print(f"Profit: средний {avg_profit:+.2f}% | медиана {float(np.median(profits)):+.2f}% | p25 {float(np.percentile(profits, 25)):+.2f}% | "
          f"p75 {float(np.percentile(profits, 75)):+.2f}% | лучший {best['ticker']} {best['profit_pct']:+.2f}% | худший {worst['ticker']} {worst['profit_pct']:+.2f}%")
    if winners:
        print(f"В плюсе ({len(winners)}): средний Profit {mean(winners, 'profit_pct'):+.2f}% | средний MaxDD {mean(winners, 'max_dd_pct'):.2f}% | "
              f"средний Sharpe {mean(winners, 'sharpe_ratio'):.2f}")
    if losers:
        print(f"В минусе ({len(losers)}): средний Profit {mean(losers, 'profit_pct'):+.2f}% | средний MaxDD {mean(losers, 'max_dd_pct'):.2f}% | "
              f"средний Sharpe {mean(losers, 'sharpe_ratio'):.2f}")
    print(f"Drawdown (бот): средний {avg_dd:.2f}% | медиана {float(np.median(bot_dds)):.2f}% | максимум {dd_worst['max_dd_pct']:.2f}% ({dd_worst['ticker']}) | "
          f">20%: {int((bot_dds > 20).sum())} | >50%: {int((bot_dds > 50).sum())} | >100%: {int((bot_dds > 100).sum())}")
    print(f"Drawdown (аккаунт): средний {float(acct_dds.mean()):.2f}% | медиана {float(np.median(acct_dds)):.2f}% | "
          f"максимум {acct_dd_worst.get('account_max_dd_pct', 0.0):.2f}% ({acct_dd_worst['ticker']})")
    print(f"Sharpe: средний {float(sharpes.mean()):.2f} | медиана {float(np.median(sharpes)):.2f} | >0: {int((sharpes > 0).sum())}/{n} | "
          f"Sortino raw: средний {float(sortinos.mean()):.4f} | Sortino ann: средний {float(np.mean([r.get('sortino_annualized', 0.0) for r in results])):.2f}")
    print(f"Циклы: {cycles} всего | {cycles / n:.1f} на тикер | максимум {max(r['cycles'] for r in results)} ({max(results, key=lambda r: r['cycles'])['ticker']}) | "
          f"Profit на цикл {float(profits.sum()) / max(cycles, 1):+.3f}% | тикеров без циклов: {sum(r['cycles'] == 0 for r in results)}")

    print(f"Капитал: старт {start_capital / n:.2f} USDT/тикер ({start_capital:.2f} всего) | финал {total('final_equity'):.2f} USDT | "
          f"реализовано {total('realized_pnl_total'):+.2f} | открыто (unrealized) {total('final_unrealized_pnl'):+.2f} | "
          f"средний итоговый эквити {mean(results, 'final_equity'):.2f} USDT")
    print(f"Резерв SAFE: {total('siphoning_reserve'):.2f} USDT | {total('siphoning_reserve') / n:.2f} на тикер | "
          f"максимум {max(r.get('siphoning_reserve', 0.0) for r in results):.2f} ({max(results, key=lambda r: r.get('siphoning_reserve', 0.0))['ticker']}) | "
          f"siphoning-событий {sum(len(r.get('siphoning_log', []) or []) for r in results)}")
    print(f"Актив vs бот: среднее изменение актива {mean(results, 'asset_chg_pct'):+.2f}% | средний Profit {avg_profit:+.2f}% | "
          f"alpha {avg_profit - mean(results, 'asset_chg_pct'):+.2f} п.п. | бот лучше актива у {sum(r['profit_pct'] > r.get('asset_chg_pct', 0.0) for r in results)}/{n}")
    print(f"Издержки: комиссии {total('commission_paid'):.2f} USDT ({total('commission_paid') / max(start_capital, 1) * 100:.3f}% капитала, "
          f"{total('commission_paid') / max(cycles, 1):.3f} на цикл) | проскальзывание {total('slippage_paid'):.2f} USDT | "
          f"ликвидационные потери (signed) {total('liquidation_loss_total'):.2f} USDT")
    stop_tickers = [r["ticker"] for r in results if r.get("trailing_stops", 0) > 0]
    liq_tickers = [r["ticker"] for r in results if r.get("liquidations", 0) > 0]
    print(f"Стопы/ликвидации: trailing stops {total('trailing_stops')} у {len(stop_tickers)} тикеров | "
          f"ликвидаций {total('liquidations')} у {len(liq_tickers)} тикеров ({', '.join(liq_tickers) or '—'}) | "
          f"частичных расширений {total('partial_expansions')} | пропущенных действий {total('skipped_actions')}")
    print(f"Гарды: Trend Guard {total('trend_guard_blocks')} ({total('trend_guard_blocks') / n:.1f}/тикер) | "
          f"Velocity Guard {total('velocity_guard_blocks')} ({total('velocity_guard_blocks') / n:.1f}/тикер) | "
          f"Trend-add {total('trend_add_blocks')} ({total('trend_add_blocks') / n:.1f}/тикер) | "
          f"всего заблокировано {total('trend_guard_blocks') + total('velocity_guard_blocks') + total('trend_add_blocks')}")
    print(f"Исполнения детально: биржевых {total('exchange_fill_count')} ({total('exchange_fill_count') / max(cycles, 1):.2f} на цикл) | "
          f"внутренних переводов {total('internal_transfer_count')} | всего {total('fill_count')} | "
          f"доля биржевых {total('exchange_fill_count') / max(total('fill_count'), 1) * 100:.1f}% | "
          f"Share trailing: сигналов {total('share_trail_signals')} | исполнено {total('share_trail_consumes')} "
          f"({total('share_trail_consumes') / max(total('share_trail_signals'), 1) * 100:.1f}% сигналов)")
    print(f"Funding: модель {', '.join(sorted({r.get('funding_model', 'n/a') for r in results}))} | начислено {total('funding_paid'):.2f} USDT | "
          f"событий {sum(len(r.get('funding_events', []) or []) for r in results)} | остановок по funding {sum(bool(r.get('funding_halt_active')) for r in results)} | "
          f"из резерва {total('funding_from_reserve'):.2f} | необеспечено {total('funding_reserve_shortfall'):.2f} USDT")
    print(f"Учёт: сходимость у {sum(bool(r.get('accounting_ok')) for r in results)}/{n} | "
          f"макс |residual| {max((abs(r.get('accounting_residual', 0.0)) for r in results), default=0.0):.2e} | "
          f"нарушений cash-инварианта {sum(r.get('cash_invariant_violation') is not None for r in results)} | "
          f"initial formation завершена у {sum(bool((r.get('initial_formation') or {}).get('complete')) for r in results)}/{n}")
    print(f"Позиции на конец (шт.): LONG {sum((r.get('open_positions') or {}).get('long', 0.0) for r in results):.2f} | "
          f"SHORT {sum((r.get('open_positions') or {}).get('short', 0.0) for r in results):.2f} | "
          f"тикеров с открытой позицией {sum(bool((r.get('open_positions') or {}).get('long') or (r.get('open_positions') or {}).get('short')) for r in results)}")
    htf = [r.get("htf_bias") or {} for r in results]
    print(f"HTF bias: включён {any(h.get('enabled') for h in htf)} | режим {', '.join(sorted({h.get('mode', 'n/a') for h in htf}))} | "
          f"обновлений {sum(h.get('updates', 0) for h in htf)} | переключений {sum(h.get('switches', 0) for h in htf)} | "
          f"макс |pp| {max((abs(h.get('max_abs_pp', 0.0)) for h in htf), default=0.0):.3f}")
    if bars:
        starts = sorted({w.get("start_utc") for w in windows if w.get("start_utc")})
        ends = sorted({w.get("end_utc") for w in windows if w.get("end_utc")})
        print(f"Данные: окно {starts[0]} -> {ends[-1]} | баров мин {min(bars)} / макс {max(bars)} | "
              f"источников {len({w.get('feather') for w in windows})} | файлов {', '.join(sorted({w.get('feather') for w in windows})[:3])}"
              f"{'…' if len({w.get('feather') for w in windows}) > 3 else ''}")
    print(f"Статусы: {', '.join(f'{s}={c}' for s, c in sorted({s: sum(r.get('status') == s for r in results) for s in {r.get('status') for r in results}}.items()))}")
    top = sorted(results, key=lambda r: -r["profit_pct"])[:5]
    bottom = sorted(results, key=lambda r: r["profit_pct"])[:5]
    print("ТОП-5: " + ", ".join(f"{r['ticker']} {r['profit_pct']:+.2f}% (DD {r['max_dd_pct']:.2f}%)" for r in top))
    print("АНТИТОП-5: " + ", ".join(f"{r['ticker']} {r['profit_pct']:+.2f}% (DD {r['max_dd_pct']:.2f}%)" for r in bottom))
    print(f"Ошибок: {len(failed)}" + (f" — {', '.join(failed)}" if failed else ""))
    try:
        equity_path = write_equity_chart(results, data_dir, ROOT / "reports",
                                         shared_only=True, excluded=tuple(sorted(excluded)))
        print(f"График equity (HTML): {equity_path.as_uri()}")
    except ImportError as error:
        print(f"График equity не создан: нужен Plotly (дополнение optimization): {error}")
    except (OSError, ValueError, KeyError) as error:
        print(f"График equity не создан: {error}")

asyncio.run(main())
