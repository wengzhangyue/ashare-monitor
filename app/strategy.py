"""Multi-factor A-Share Top/Bottom Scoring Model & Historical Backtest Engine."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

LEVEL_META: dict[str, dict[str, str]] = {
    "BOTTOM_EXTREME": {"label": "极度底部 · 黄金坑", "direction": "BOTTOM", "tone": "bottom-extreme"},
    "BOTTOM_WATCH": {"label": "底部关注 · 低估区", "direction": "BOTTOM", "tone": "bottom-watch"},
    "NEUTRAL": {"label": "中性震荡 · 正常区", "direction": "NEUTRAL", "tone": "neutral"},
    "TOP_WATCH": {"label": "顶部警戒 · 过热区", "direction": "TOP", "tone": "top-watch"},
    "TOP_EXTREME": {"label": "极度顶部 · 泡沫警报", "direction": "TOP", "tone": "top-extreme"},
}


def _rolling_percentile(series: pd.Series, window: int, min_periods: int = 60) -> pd.Series:
    """Point-in-time trailing percentile rank (0..100) with zero lookahead bias."""
    vals = series.to_numpy(dtype=float)
    n = len(vals)
    out = np.full(n, np.nan, dtype=float)
    for i in range(n):
        v = vals[i]
        if np.isnan(v):
            continue
        start = max(0, i - window + 1)
        win = vals[start : i + 1]
        valid = win[~np.isnan(win)]
        if len(valid) < min_periods:
            continue
        less = np.sum(valid < v)
        equal = np.sum(valid == v)
        out[i] = ((less + 0.5 * equal) / len(valid)) * 100.0
    return pd.Series(out, index=series.index)


def _compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _classify_score(score: float, cfg: dict[str, Any]) -> str:
    b_ext = float(cfg.get("bottom_extreme", 20.0))
    b_watch = float(cfg.get("bottom_watch", 32.0))
    t_watch = float(cfg.get("top_watch", 68.0))
    t_ext = float(cfg.get("top_extreme", 80.0))
    if score <= b_ext:
        return "BOTTOM_EXTREME"
    if score <= b_watch:
        return "BOTTOM_WATCH"
    if score >= t_ext:
        return "TOP_EXTREME"
    if score >= t_watch:
        return "TOP_WATCH"
    return "NEUTRAL"


def _clean_float(v: Any, digits: int = 2) -> float | None:
    if v is None:
        return None
    try:
        fv = float(v)
        if math.isnan(fv) or math.isinf(fv):
            return None
        return round(fv, digits)
    except Exception:  # noqa: BLE001
        return None


def evaluate_index_series(
    price_df: pd.DataFrame,
    strategy_cfg: dict[str, Any],
    pe_df: pd.DataFrame | None = None,
    bond_df: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Compute all 5 orthogonal top/bottom temperature factors & composite score per trading day."""
    df = price_df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").drop_duplicates(subset=["date"]).reset_index(drop=True)

    for col in ("open", "high", "low", "close", "volume", "amount"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        else:
            df[col] = np.nan

    close = df["close"]
    df["pct_change"] = close.pct_change() * 100.0

    # --- Factor 1: Trend & MA250/MA120 Deviation ---
    df["ma20"] = close.rolling(20, min_periods=10).mean()
    df["ma60"] = close.rolling(60, min_periods=20).mean()
    df["ma120"] = close.rolling(120, min_periods=40).mean()
    df["ma250"] = close.rolling(250, min_periods=60).mean()

    df["bias120"] = (close / df["ma120"] - 1.0) * 100.0
    df["bias250"] = (close / df["ma250"] - 1.0) * 100.0
    blended_bias = 0.65 * df["bias250"] + 0.35 * df["bias120"]
    bias_pct = _rolling_percentile(blended_bias, window=750, min_periods=80)
    bias_abs = ((blended_bias + 24.0) / 52.0 * 100.0).clip(0.0, 100.0)
    df["f_trend_ma"] = (0.55 * bias_pct.fillna(bias_abs) + 0.45 * bias_abs).clip(0.0, 100.0)

    # --- Factor 2: Momentum (RSI14 + Bollinger %B + 60D Channel + MACD) ---
    df["rsi14"] = _compute_rsi(close, 14)
    rsi_score = ((df["rsi14"] - 22.0) / 56.0 * 100.0).clip(0.0, 100.0)

    std20 = close.rolling(20, min_periods=10).std()
    upper20 = df["ma20"] + 2.0 * std20
    lower20 = df["ma20"] - 2.0 * std20
    pct_b = ((close - lower20) / (upper20 - lower20).replace(0.0, np.nan)) * 100.0
    boll_score = pct_b.clip(0.0, 100.0).fillna(50.0)

    low60 = df["low"].rolling(60, min_periods=20).min()
    high60 = df["high"].rolling(60, min_periods=20).max()
    pos60 = ((close - low60) / (high60 - low60).replace(0.0, np.nan) * 100.0).clip(0.0, 100.0).fillna(50.0)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    df["macd_dif"] = ema12 - ema26
    df["macd_dea"] = df["macd_dif"].ewm(span=9, adjust=False).mean()
    df["macd_hist"] = (df["macd_dif"] - df["macd_dea"]) * 2.0

    df["f_momentum"] = (0.45 * rsi_score + 0.30 * boll_score + 0.25 * pos60).clip(0.0, 100.0)

    # --- Factor 3: Volume Heat & Crowding ---
    liq = df["amount"].where(df["amount"].notna() & (df["amount"] > 0), df["volume"])
    liq_5 = liq.rolling(5, min_periods=3).mean()
    liq_60 = liq.rolling(60, min_periods=20).mean()
    df["vol_ratio"] = liq_5 / liq_60.replace(0.0, np.nan)
    df["vol_pct_250"] = _rolling_percentile(liq_5, window=250, min_periods=40)
    vr_score = ((df["vol_ratio"] - 0.55) / 1.25 * 100.0).clip(0.0, 100.0)
    raw_vol_heat = (0.60 * df["vol_pct_250"].fillna(vr_score) + 0.40 * vr_score).clip(0.0, 100.0)

    # Prevent waterfall crash panic-selling volume from falsely elevating top score.
    ret20 = close.pct_change(20) * 100.0
    panic_selloff = (close < df["ma120"]) & (ret20 < -7.0)
    df["f_volume_heat"] = np.where(panic_selloff, np.minimum(raw_vol_heat, 38.0), raw_vol_heat)

    # --- Factor 4: 3-Year Drawdown & Price Position ---
    high_3y = close.rolling(750, min_periods=60).max()
    low_3y = close.rolling(750, min_periods=60).min()
    df["drawdown_3y"] = (close / high_3y - 1.0) * 100.0
    pos_3y = ((close - low_3y) / (high_3y - low_3y).replace(0.0, np.nan) * 100.0).clip(0.0, 100.0)
    dd_score = ((df["drawdown_3y"] + 42.0) / 42.0 * 100.0).clip(0.0, 100.0)
    df["f_drawdown_pos"] = (0.55 * pos_3y.fillna(50.0) + 0.45 * dd_score.fillna(50.0)).clip(0.0, 100.0)

    # --- Factor 5: Valuation & Equity Risk Premium (ERP, 10Y full-cycle window) ---
    df["pe_ttm"] = np.nan
    df["cn10y"] = np.nan
    df["erp"] = np.nan
    df["erp_pct_10y"] = np.nan
    df["pe_pct_10y"] = np.nan
    df["f_valuation_erp"] = np.nan

    if bond_df is not None and not bond_df.empty and "cn10y" in bond_df.columns:
        bdf = bond_df[["date", "cn10y"]].copy()
        bdf["date"] = pd.to_datetime(bdf["date"])
        bdf["cn10y"] = pd.to_numeric(bdf["cn10y"], errors="coerce")
        bdf = bdf.dropna().sort_values("date").drop_duplicates("date")
        if not bdf.empty:
            df = pd.merge_asof(df, bdf, on="date", direction="backward", suffixes=("", "_b"))
            df["cn10y"] = df["cn10y_b"]
            df.drop(columns=["cn10y_b"], inplace=True)

    if pe_df is not None and not pe_df.empty and "pe" in pe_df.columns:
        pdf = pe_df[["date", "pe"]].copy()
        pdf["date"] = pd.to_datetime(pdf["date"])
        pdf["pe"] = pd.to_numeric(pdf["pe"], errors="coerce")
        pdf = pdf[(pdf["pe"] > 1.0) & (pdf["pe"] < 300.0)].sort_values("date").drop_duplicates("date")
        if not pdf.empty:
            df = pd.merge_asof(df, pdf, on="date", direction="backward")
            df["pe_ttm"] = df["pe"]
            df.drop(columns=["pe"], inplace=True)

    has_pe = df["pe_ttm"].notna() & (df["pe_ttm"] > 1.0)
    has_both = has_pe & df["cn10y"].notna()
    df.loc[has_both, "erp"] = (100.0 / df.loc[has_both, "pe_ttm"]) - df.loc[has_both, "cn10y"]

    if has_pe.sum() >= 60:
        df["pe_pct_10y"] = _rolling_percentile(df["pe_ttm"], window=2400, min_periods=40).clip(0.0, 100.0)

    if df["erp"].notna().sum() >= 60:
        # 2400 trading days (~10 years) captures a complete A-share bull-bear valuation cycle.
        erp_pct = _rolling_percentile(df["erp"], window=2400, min_periods=40).clip(0.0, 100.0)
        df["erp_pct_10y"] = erp_pct
        # Higher ERP => cheaper equities => lower overheat temperature score.
        df["f_valuation_erp"] = (100.0 - erp_pct).clip(0.0, 100.0)
    elif has_pe.sum() >= 60:
        df["f_valuation_erp"] = df["pe_pct_10y"]

    # --- Composite Score with Dynamic Weight Renormalization ---
    weights_cfg = strategy_cfg.get("weights") or {}
    factor_map = [
        ("f_trend_ma", float(weights_cfg.get("trend_ma", 0.25))),
        ("f_momentum", float(weights_cfg.get("momentum", 0.20))),
        ("f_volume_heat", float(weights_cfg.get("volume_heat", 0.20))),
        ("f_drawdown_pos", float(weights_cfg.get("drawdown_pos", 0.15))),
        ("f_valuation_erp", float(weights_cfg.get("valuation_erp", 0.20))),
    ]

    weighted_sum = np.zeros(len(df), dtype=float)
    weight_total = np.zeros(len(df), dtype=float)
    for col, w in factor_map:
        if w <= 0:
            continue
        arr = df[col].to_numpy(dtype=float)
        mask = ~np.isnan(arr)
        weighted_sum[mask] += arr[mask] * w
        weight_total[mask] += w

    raw_score = np.where(weight_total > 0, weighted_sum / weight_total, 50.0)
    # Light 3-day EMA smoothing suppresses 1-day whipsaws while staying responsive.
    df["score"] = pd.Series(raw_score, index=df.index).ewm(span=3, adjust=False).mean().clip(0.0, 100.0)

    # --- Divergence & Structural Signal Flags ---
    recent_low20 = close.rolling(20, min_periods=10).min()
    prior_low40 = close.shift(20).rolling(40, min_periods=20).min()
    recent_rsi_low20 = df["rsi14"].rolling(20, min_periods=10).min()
    prior_rsi_low40 = df["rsi14"].shift(20).rolling(40, min_periods=20).min()
    df["bull_divergence"] = (
        (close <= recent_low20 * 1.02)
        & (recent_low20 < prior_low40 * 0.99)
        & (recent_rsi_low20 > prior_rsi_low40 + 3.0)
        & (df["rsi14"] < 45.0)
    )

    recent_high20 = close.rolling(20, min_periods=10).max()
    prior_high40 = close.shift(20).rolling(40, min_periods=20).max()
    recent_rsi_high20 = df["rsi14"].rolling(20, min_periods=10).max()
    prior_rsi_high40 = df["rsi14"].shift(20).rolling(40, min_periods=20).max()
    df["bear_divergence"] = (
        (close >= recent_high20 * 0.98)
        & (recent_high20 > prior_high40 * 1.01)
        & (recent_rsi_high20 < prior_rsi_high40 - 3.0)
        & (df["rsi14"] > 58.0)
    )

    df["level"] = [ _classify_score(s, strategy_cfg) for s in df["score"] ]
    df["direction"] = [ LEVEL_META[lv]["direction"] for lv in df["level"] ]
    return df


def extract_signal_tags(row: pd.Series) -> list[str]:
    tags: list[str] = []
    bias250 = _clean_float(row.get("bias250"))
    rsi14 = _clean_float(row.get("rsi14"))
    vol_pct = _clean_float(row.get("vol_pct_250"))
    dd = _clean_float(row.get("drawdown_3y"))
    erp = _clean_float(row.get("erp"))

    if bool(row.get("bull_divergence")):
        tags.append("底背离形成")
    if bool(row.get("bear_divergence")):
        tags.append("顶背离警戒")
    if bias250 is not None:
        if bias250 <= -12.0:
            tags.append(f"深破年线({bias250:+.1f}%)")
        elif bias250 >= 18.0:
            tags.append(f"年线高乖离({bias250:+.1f}%)")
    if vol_pct is not None:
        if vol_pct <= 18.0:
            tags.append("地量缩量")
        elif vol_pct >= 88.0:
            tags.append("天量过热")
    if rsi14 is not None:
        if rsi14 <= 30.0:
            tags.append(f"RSI超卖({rsi14:.0f})")
        elif rsi14 >= 72.0:
            tags.append(f"RSI超买({rsi14:.0f})")
    if dd is not None and dd <= -30.0:
        tags.append(f"3年深回撤({dd:.1f}%)")
    val_score = _clean_float(row.get("f_valuation_erp"))
    erp_pct = _clean_float(row.get("erp_pct_10y"))
    pe_ttm = _clean_float(row.get("pe_ttm"))
    if val_score is not None:
        if val_score <= 22.0:
            extra = f"ERP {erp:.2f}%" if erp is not None else (f"PE {pe_ttm:.1f}" if pe_ttm is not None else "")
            tags.append(f"估值偏便宜({extra})" if extra else "估值偏便宜")
        elif val_score >= 78.0:
            extra = f"ERP分位{erp_pct:.0f}%" if erp_pct is not None else (f"PE {pe_ttm:.1f}" if pe_ttm is not None else "")
            tags.append(f"估值偏贵({extra})" if extra else "估值偏贵")
    return tags[:5]


def build_summary_text(row: pd.Series, level: str) -> str:
    bias250 = _clean_float(row.get("bias250"))
    rsi14 = _clean_float(row.get("rsi14"))
    vol_pct = _clean_float(row.get("vol_pct_250"))
    erp = _clean_float(row.get("erp"))

    parts = []
    if bias250 is not None:
        parts.append(f"年线乖离 {bias250:+.1f}%")
    if rsi14 is not None:
        parts.append(f"RSI14={rsi14:.1f}")
    if vol_pct is not None:
        parts.append(f"量能1年分位 {vol_pct:.0f}%")
    if erp is not None:
        parts.append(f"ERP={erp:.2f}%")

    action_hint = {
        "BOTTOM_EXTREME": "多因子强烈底部共振，具备高赔率左侧布局特征",
        "BOTTOM_WATCH": "进入低估磨底观察区，可考虑分批定投并留意右侧放量确认",
        "NEUTRAL": "处于历史中性震荡带，建议维持常规均衡仓位",
        "TOP_WATCH": "多项指标偏热，风险收益比下降，注意分批止盈与回撤保护",
        "TOP_EXTREME": "多因子共振进入极度过热区间，高度警惕趋势见顶与剧烈回撤",
    }.get(level, "")

    detail = "，".join(parts)
    return f"{action_hint}（{detail}）" if detail else action_hint


def extract_regime_zones(
    df: pd.DataFrame,
    merge_gap_days: int = 5,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract contiguous top/bottom shaded bands (for chart markArea) and merged regime episodes."""
    if df.empty:
        return [], []

    dates = df["date"].dt.strftime("%Y-%m-%d").tolist()
    closes = df["close"].to_numpy(dtype=float)
    scores = df["score"].to_numpy(dtype=float)
    levels = df["level"].astype(str).tolist()
    directions = df["direction"].astype(str).tolist()
    n = len(df)

    # 1. Exact contiguous bands by level (for precise 2-tier green/red chart shading)
    bands: list[dict[str, Any]] = []
    i = 0
    while i < n:
        lv = levels[i]
        if lv == "NEUTRAL":
            i += 1
            continue
        j = i
        while j + 1 < n and levels[j + 1] == lv:
            j += 1
        bands.append({
            "start_date": dates[i],
            "end_date": dates[j],
            "level": lv,
            "direction": directions[i],
            "days": j - i + 1,
        })
        i = j + 1

    # 2. Merged macro episodes by direction (merges WATCH+EXTREME and brief <=merge_gap_days neutral flickers)
    raw_dir_spans: list[tuple[int, int, str]] = []
    i = 0
    while i < n:
        d = directions[i]
        if d == "NEUTRAL":
            i += 1
            continue
        j = i
        while j + 1 < n and directions[j + 1] == d:
            j += 1
        raw_dir_spans.append((i, j, d))
        i = j + 1

    merged_spans: list[tuple[int, int, str]] = []
    for s_idx, e_idx, d in raw_dir_spans:
        if merged_spans and merged_spans[-1][2] == d and (s_idx - merged_spans[-1][1] - 1) <= merge_gap_days:
            prev_s, _, _ = merged_spans[-1]
            merged_spans[-1] = (prev_s, e_idx, d)
        else:
            merged_spans.append((s_idx, e_idx, d))

    episodes: list[dict[str, Any]] = []
    for s_idx, e_idx, d in merged_spans:
        seg_scores = scores[s_idx : e_idx + 1]
        seg_closes = closes[s_idx : e_idx + 1]
        seg_levels = levels[s_idx : e_idx + 1]
        if d == "BOTTOM":
            peak_level = "BOTTOM_EXTREME" if "BOTTOM_EXTREME" in seg_levels else "BOTTOM_WATCH"
            extreme_score = float(np.min(seg_scores))
            extreme_close = float(np.min(seg_closes))
        else:
            peak_level = "TOP_EXTREME" if "TOP_EXTREME" in seg_levels else "TOP_WATCH"
            extreme_score = float(np.max(seg_scores))
            extreme_close = float(np.max(seg_closes))

        # Measure 60 trading days after the midpoint/entry of the zone
        ref_idx = s_idx
        fwd_60d = round((closes[ref_idx + 60] / closes[ref_idx] - 1.0) * 100.0, 2) if ref_idx + 60 < n else None
        fwd_after_exit = round((closes[e_idx + 60] / closes[e_idx] - 1.0) * 100.0, 2) if e_idx + 60 < n else None
        episodes.append({
            "start_date": dates[s_idx],
            "end_date": dates[e_idx],
            "ongoing": e_idx == n - 1,
            "days": e_idx - s_idx + 1,
            "direction": d,
            "peak_level": peak_level,
            "extreme_score": round(extreme_score, 1),
            "entry_close": round(float(closes[s_idx]), 2),
            "exit_close": round(float(closes[e_idx]), 2),
            "min_close": round(float(np.min(seg_closes)), 2),
            "max_close": round(float(np.max(seg_closes)), 2),
            "extreme_close": round(extreme_close, 2),
            "fwd_60d_from_entry": fwd_60d,
            "fwd_60d_from_exit": fwd_after_exit,
        })

    return bands, episodes


def run_backtest(
    eval_df: pd.DataFrame,
    strategy_cfg: dict[str, Any],
    years: int = 5,
) -> dict[str, Any]:
    """Run point-in-time historical validation of top/bottom alerts & timing equity curve."""
    if eval_df.empty or len(eval_df) < 80:
        return {"error": "历史数据不足，无法完成回测"}

    end_dt = eval_df["date"].iloc[-1]
    start_dt = end_dt - pd.Timedelta(days=int(years) * 365 + 30)
    df = eval_df[eval_df["date"] >= start_dt].reset_index(drop=True)
    if len(df) < 80:
        df = eval_df.reset_index(drop=True)

    b_ext = float(strategy_cfg.get("bottom_extreme", 20.0))
    b_watch = float(strategy_cfg.get("bottom_watch", 32.0))
    t_watch = float(strategy_cfg.get("top_watch", 68.0))
    t_ext = float(strategy_cfg.get("top_extreme", 80.0))

    closes = df["close"].to_numpy(dtype=float)
    scores = df["score"].to_numpy(dtype=float)
    dates = df["date"].dt.strftime("%Y-%m-%d").tolist()
    n = len(df)

    def _collect_signals(cond_fn, min_gap: int = 15) -> list[int]:
        idxs: list[int] = []
        last_idx = -999
        for i in range(n):
            if cond_fn(scores[i]) and (i - last_idx >= min_gap):
                idxs.append(i)
                last_idx = i
        return idxs

    bottom_watch_idxs = _collect_signals(lambda s: s <= b_watch, min_gap=15)
    bottom_ext_idxs = _collect_signals(lambda s: s <= b_ext, min_gap=15)
    top_watch_idxs = _collect_signals(lambda s: s >= t_watch, min_gap=15)
    top_ext_idxs = _collect_signals(lambda s: s >= t_ext, min_gap=15)

    def _forward_stats(idxs: list[int], direction: str) -> dict[str, Any]:
        stats: dict[str, Any] = {"count": len(idxs), "horizons": {}}
        for h in (20, 60, 120):
            rets = []
            max_excursions = []
            for idx in idxs:
                if idx + h < n:
                    ret = (closes[idx + h] / closes[idx] - 1.0) * 100.0
                    rets.append(ret)
                    window_slice = closes[idx + 1 : idx + h + 1]
                    if direction == "BOTTOM":
                        max_excursions.append((float(np.max(window_slice)) / closes[idx] - 1.0) * 100.0)
                    else:
                        max_excursions.append((float(np.min(window_slice)) / closes[idx] - 1.0) * 100.0)
            if not rets:
                stats["horizons"][f"{h}d"] = {
                    "samples": 0,
                    "win_rate": None,
                    "avg_return": None,
                    "median_return": None,
                    "avg_extreme": None,
                }
            else:
                arr = np.array(rets, dtype=float)
                if direction == "BOTTOM":
                    wins = float(np.mean(arr > 0.0) * 100.0)
                else:
                    # For top warnings, success means market fell or experienced <= -5% drawdown.
                    exc_arr = np.array(max_excursions, dtype=float)
                    wins = float(np.mean((arr < 0.0) | (exc_arr <= -5.0)) * 100.0)
                stats["horizons"][f"{h}d"] = {
                    "samples": len(rets),
                    "win_rate": round(wins, 1),
                    "avg_return": round(float(np.mean(arr)), 2),
                    "median_return": round(float(np.median(arr)), 2),
                    "avg_extreme": round(float(np.mean(max_excursions)), 2),
                }
        return stats

    # Build event markers for chart overlay.
    signal_events: list[dict[str, Any]] = []
    for idx in bottom_watch_idxs:
        lv = "BOTTOM_EXTREME" if scores[idx] <= b_ext else "BOTTOM_WATCH"
        fwd60 = round((closes[idx + 60] / closes[idx] - 1.0) * 100.0, 2) if idx + 60 < n else None
        signal_events.append({
            "date": dates[idx],
            "close": round(float(closes[idx]), 2),
            "score": round(float(scores[idx]), 1),
            "level": lv,
            "direction": "BOTTOM",
            "fwd_60d_pct": fwd60,
        })
    for idx in top_watch_idxs:
        lv = "TOP_EXTREME" if scores[idx] >= t_ext else "TOP_WATCH"
        fwd60 = round((closes[idx + 60] / closes[idx] - 1.0) * 100.0, 2) if idx + 60 < n else None
        signal_events.append({
            "date": dates[idx],
            "close": round(float(closes[idx]), 2),
            "score": round(float(scores[idx]), 1),
            "level": lv,
            "direction": "TOP",
            "fwd_60d_pct": fwd60,
        })
    signal_events.sort(key=lambda x: x["date"])

    # --- Timing Strategy Portfolio Simulation (next-day execution, 10bps fee) ---
    daily_rets = np.zeros(n, dtype=float)
    daily_rets[1:] = closes[1:] / closes[:-1] - 1.0

    pos = np.full(n, 0.60, dtype=float)
    curr_pos = 0.60
    strat_nav = np.ones(n, dtype=float)
    bench_nav = np.ones(n, dtype=float)
    trade_count = 0

    for i in range(1, n):
        # Use yesterday's closing score to set today's target exposure (no lookahead).
        prev_s = scores[i - 1]
        target = curr_pos
        if prev_s <= b_ext:
            target = 1.00
        elif prev_s <= b_watch:
            target = max(curr_pos, 0.85)
        elif prev_s >= t_ext:
            target = 0.15
        elif prev_s >= t_watch:
            target = min(curr_pos, 0.40)
        elif 45.0 <= prev_s <= 55.0:
            # Gradually normalize back toward 60% in neutral zone.
            target = 0.60

        turnover = abs(target - curr_pos)
        if turnover > 0.01:
            trade_count += 1
        cost = turnover * 0.001  # 10 bps
        curr_pos = target
        pos[i] = curr_pos

        strat_nav[i] = strat_nav[i - 1] * (1.0 + curr_pos * daily_rets[i] - cost)
        bench_nav[i] = bench_nav[i - 1] * (1.0 + daily_rets[i])

    def _perf_metrics(nav: np.ndarray) -> dict[str, Any]:
        total_ret = (nav[-1] - 1.0) * 100.0
        n_years = max(len(nav) / 242.0, 0.1)
        cagr = ((nav[-1] ** (1.0 / n_years)) - 1.0) * 100.0
        running_max = np.maximum.accumulate(nav)
        dd_series = (nav / running_max - 1.0) * 100.0
        max_dd = float(np.min(dd_series))
        r = np.diff(nav) / nav[:-1]
        vol = float(np.std(r) * np.sqrt(242.0))
        sharpe = float(((np.mean(r) * 242.0) - 0.02) / vol) if vol > 1e-8 else 0.0
        return {
            "total_return_pct": round(float(total_ret), 2),
            "cagr_pct": round(float(cagr), 2),
            "max_drawdown_pct": round(float(max_dd), 2),
            "sharpe": round(sharpe, 2),
        }

    # Downsample curves slightly only if > 1500 points to keep JSON snappy.
    step = 1 if n <= 1500 else 2
    curve = [
        {
            "date": dates[i],
            "close": round(float(closes[i]), 2),
            "score": round(float(scores[i]), 1),
            "strategy_nav": round(float(strat_nav[i]), 4),
            "benchmark_nav": round(float(bench_nav[i]), 4),
            "exposure_pct": round(float(pos[i] * 100.0), 0),
        }
        for i in range(0, n, step)
    ]
    if (n - 1) % step != 0:
        curve.append({
            "date": dates[-1],
            "close": round(float(closes[-1]), 2),
            "score": round(float(scores[-1]), 1),
            "strategy_nav": round(float(strat_nav[-1]), 4),
            "benchmark_nav": round(float(bench_nav[-1]), 4),
            "exposure_pct": round(float(pos[-1] * 100.0), 0),
        })

    bands, episodes = extract_regime_zones(df, merge_gap_days=5)

    return {
        "start_date": dates[0],
        "end_date": dates[-1],
        "trading_days": n,
        "trade_count": trade_count,
        "strategy_metrics": _perf_metrics(strat_nav),
        "benchmark_metrics": _perf_metrics(bench_nav),
        "signals": {
            "bottom_watch": _forward_stats(bottom_watch_idxs, "BOTTOM"),
            "bottom_extreme": _forward_stats(bottom_ext_idxs, "BOTTOM"),
            "top_watch": _forward_stats(top_watch_idxs, "TOP"),
            "top_extreme": _forward_stats(top_ext_idxs, "TOP"),
        },
        "zones": bands,
        "zone_episodes": episodes,
        "events": signal_events,
        "curve": curve,
    }
