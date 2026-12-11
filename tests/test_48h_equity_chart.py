from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from reports.equity_chart import EquitySeries, display_indices, load_series, sum_series, write_equity_chart


def test_sum_uses_actual_times_and_accounts_for_idle_capital():
    a = EquitySeries("A", np.array([10, 30, 40]), np.array([100, 80, 120]), 100)
    b = EquitySeries("B", np.array([20, 40, 50]), np.array([215, 205, 250]), 200)
    t, y = sum_series([a, b])
    assert t.tolist() == [10, 20, 30, 40, 50]
    assert y.tolist() == [300, 315, 295, 325, 370]
    assert (t[y.argmin()], t[y.argmax()]) == (30, 50)


def test_sampling_keeps_endpoints_and_extrema():
    equity = np.full(12000, 1000.)
    equity[133] = -20.
    equity[11534] = 2200.
    idx = display_indices(equity)
    assert {0, 133, 11534, len(equity)-1}.issubset(idx)
    assert len(idx) <= 3602
    assert np.all(np.diff(idx) > 0)


def fixture(data_dir):
    time = pd.to_datetime(["2026-01-02T03:00Z", "2026-01-02T03:01Z", "2026-01-02T03:04Z", "2026-01-02T03:06Z"])
    pd.DataFrame({"time": time}).to_feather(data_dir / "AUSDT_year.feather")
    return {"ticker": "AUSDT", "initial_capital": 1000, "equity_curve": [965., 1075.],
            "data_window": {"feather": "AUSDT_year.feather", "offset": 1, "bars": 2, "input_bars": 4,
                            "time_source": "feather_time", "start_utc": "2026-01-02 03:01", "end_utc": "2026-01-02 03:04"}}


def test_load_respects_offset_and_real_gaps(tmp_path):
    result = fixture(tmp_path)
    s = load_series(result, tmp_path)
    assert int(s.time[1] - s.time[0]) == 180_000
    assert s.values.tolist() == result["equity_curve"]
    result["data_window"]["offset"] = 0
    with pytest.raises(ValueError, match="времени"):
        load_series(result, tmp_path)


def test_chart_is_one_offline_html_with_all_labels(tmp_path):
    pytest.importorskip('plotly')
    result = fixture(tmp_path)
    target = write_equity_chart([result], tmp_path, tmp_path, failed=["BUSDT"])
    assert target.suffix == ".html"
    assert list(tmp_path.glob("48h_equity_*.html")) == [target]
    html = target.read_text(encoding="utf-8")
    for fragment in ("Plotly.newPlot", "AUSDT", "BUSDT", "03:01", "03:04", "965.00", "1,075.00"):
        assert fragment in html
    assert '<script src=' not in html
