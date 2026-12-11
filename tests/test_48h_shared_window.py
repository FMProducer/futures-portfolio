import numpy as np
import pandas as pd
import pytest

from reports.backtest_window import MINUTE_MS as M, choose_window, scan_shared_window, covers_window
from reports.equity_chart import EquitySeries, sum_series


def test_prefer_largest_cohort_then_duration_and_recency():
    w = choose_window({"A": [(0, 20*M)], "B": [(3*M, 10*M)], "C": [(4*M, 8*M)],
                       "D": [(30*M, 100*M)], "E": [(31*M, 99*M)]}, 366*1440)
    assert (w.tickers, w.start_ms, w.end_ms, w.bars) == (("A", "B", "C"), 4*M, 8*M, 5)
    w = choose_window({"A": [(0, 10*M), (20*M, 30*M)],
                       "B": [(0, 10*M), (20*M, 30*M)]}, 4)
    assert (w.start_ms, w.end_ms, w.bars) == (27*M, 30*M, 4)
    assert choose_window({"A": [(0, 10*M)], "B": [(15*M, 20*M)]}, 100) is None


def test_scan_treats_gaps_and_missing_timestamps_as_not_covered(tmp_path):
    base = pd.Timestamp("2026-01-01", tz="UTC")
    for ticker, steps in {"AUSDT": [0,1,2,3,4,5], "BUSDT": [1,2,4,5],
                          "CUSDT": [4,5,6,7], "DUSDT": [8,9]}.items():
        pd.DataFrame({"time": [base + pd.Timedelta(minutes=i) for i in steps]}).to_feather(tmp_path/f"{ticker}_year.feather")
    pd.DataFrame({"open": [1,2]}).to_feather(tmp_path/"EUSDT_live.feather")
    w, excluded = scan_shared_window(tmp_path, ["AUSDT","BUSDT","CUSDT","DUSDT","EUSDT"], 100)
    assert w.tickers == ("AUSDT","BUSDT","CUSDT")
    assert w.start_utc == "2026-01-01 00:04" and w.end_utc == "2026-01-01 00:05"
    assert set(excluded) == {"DUSDT","EUSDT"}
    assert "нет колонки time" in excluded["EUSDT"]
    match = dict(time_source="feather_time",start_utc=w.start_utc,end_utc=w.end_utc,bars=2)
    assert covers_window(dict(data_window=match,equity_curve=[1,2]),w)
    assert not covers_window(dict(data_window=match,equity_curve=[1]),w)


def test_shared_equity_has_no_padding_and_refuses_shifted_axis():
    a = EquitySeries("A", np.array([0,M]),np.array([100.,90.]), 50.)
    b = EquitySeries("B", np.array([0,M]),np.array([10.,30.]), 50.)
    assert sum_series([a,b], shared_only=True)[1].tolist() == [110,120]
    c = EquitySeries("C", np.array([M,2*M]), np.array([10.,30.]), 50.)
    with pytest.raises(ValueError,match="не совпадает"):
        sum_series([a,c], shared_only=True)
