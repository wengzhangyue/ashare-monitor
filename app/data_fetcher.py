"""AKShare data fetcher with multi-source fallback and local CSV TTL caching."""

from __future__ import annotations

import contextlib
import datetime as dt
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import pandas as pd

from .config import CACHE_DIR, INDICES, ensure_dirs

# Polite cache TTLs to avoid triggering upstream rate limits.
PRICE_CACHE_TTL_SECONDS = 900      # 15 minutes
META_CACHE_TTL_SECONDS = 43200     # 12 hours (PE & 10Y Treasury yield)

PE_SOURCE_MAP: dict[str, list[tuple[str, str]]] = {
    "sh000001": [("market_lg", "上证"), ("index_lg", "上证50")],
    "sh000300": [("index_lg", "沪深300")],
    "sh000905": [("index_lg", "中证500")],
    "sz399006": [("market_lg", "创业板"), ("index_lg", "创业板50")],
    # sh000688 (科创50) has no reliable Legulegu historical PE endpoint; renormalizes cleanly to 4 factors.
    "sh000688": [],
}


def _cache_fresh(path: Path, ttl_seconds: int) -> bool:
    if not path.exists():
        return False
    age = time.time() - path.stat().st_mtime
    return age < ttl_seconds


def _normalize_price_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    col_map = {
        "日期": "date",
        "开盘": "open",
        "收盘": "close",
        "最高": "high",
        "最低": "low",
        "成交量": "volume",
        "成交额": "amount",
    }
    out = df.rename(columns=col_map).copy()
    if "date" not in out.columns or "close" not in out.columns:
        return pd.DataFrame()
    for col in ("open", "high", "low", "close", "volume", "amount"):
        if col not in out.columns:
            out[col] = pd.NA
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out = out[["date", "open", "high", "low", "close", "volume", "amount"]]
    out = out.dropna(subset=["date", "close"]).sort_values("date").drop_duplicates("date")
    return out.reset_index(drop=True)


def fetch_index_history(
    code: str,
    years: int = 10,
    force_refresh: bool = False,
) -> tuple[pd.DataFrame, str]:
    """Fetch broad-based index daily OHLCV via AKShare (Tencent primary -> Sina -> EastMoney)."""
    ensure_dirs()
    cache_path = CACHE_DIR / f"index_{code}.csv"
    if not force_refresh and _cache_fresh(cache_path, PRICE_CACHE_TTL_SECONDS):
        try:
            cached = pd.read_csv(cache_path)
            if not cached.empty:
                return cached, "cache"
        except Exception:  # noqa: BLE001
            pass

    import akshare as ak  # type: ignore

    end_date = dt.date.today().strftime("%Y%m%d")
    start_date = (dt.date.today() - dt.timedelta(days=max(years, 10) * 365 + 400)).strftime("%Y%m%d")

    attempts = [
        (
            "index_zh_daily_tx",
            lambda: ak.index_zh_daily_tx(symbol=code, start_date=start_date, end_date=end_date),
        ),
        (
            "index_zh_daily_sina",
            lambda: ak.index_zh_daily_sina(symbol=code),
        ),
        (
            "index_zh_daily_em",
            lambda: ak.index_zh_daily_em(symbol=code, start_date=start_date, end_date=end_date),
        ),
    ]

    last_err = ""
    for src_name, fn in attempts:
        try:
            with contextlib.redirect_stdout(sys.stderr):
                raw = fn()
            norm = _normalize_price_df(raw)
            if not norm.empty and len(norm) >= 60:
                norm.to_csv(cache_path, index=False, encoding="utf-8")
                return norm, src_name
        except Exception as exc:  # noqa: BLE001
            last_err = f"{src_name}: {type(exc).__name__}: {exc}"

    # Fallback to stale cache if live network failed.
    if cache_path.exists():
        try:
            stale = pd.read_csv(cache_path)
            if not stale.empty:
                return stale, "stale_cache"
        except Exception:  # noqa: BLE001
            pass

    raise RuntimeError(f"无法获取指数 {code} 历史行情 ({last_err})")


def fetch_bond_cn10y(force_refresh: bool = False) -> tuple[pd.DataFrame, str]:
    """Fetch China 10Y Treasury yield history (%) via AKShare."""
    ensure_dirs()
    cache_path = CACHE_DIR / "bond_cn10y.csv"
    if not force_refresh and _cache_fresh(cache_path, META_CACHE_TTL_SECONDS):
        try:
            cached = pd.read_csv(cache_path)
            if not cached.empty:
                return cached, "cache"
        except Exception:  # noqa: BLE001
            pass

    import akshare as ak  # type: ignore

    # Primary: EastMoney China-US yield curve (deep 12-year history for 10Y ERP cycle).
    try:
        start_str = (dt.date.today() - dt.timedelta(days=12 * 365)).strftime("%Y%m%d")
        with contextlib.redirect_stdout(sys.stderr):
            raw = ak.bond_zh_us_yield_em(start_date=start_str)
        if raw is not None and not raw.empty and "中国国债收益率10年" in raw.columns:
            out = pd.DataFrame({
                "date": pd.to_datetime(raw["日期"]).dt.strftime("%Y-%m-%d"),
                "cn10y": pd.to_numeric(raw["中国国债收益率10年"], errors="coerce"),
            }).dropna().sort_values("date").drop_duplicates("date")
            if not out.empty:
                out.to_csv(cache_path, index=False, encoding="utf-8")
                return out.reset_index(drop=True), "bond_zh_us_yield_em"
    except Exception:  # noqa: BLE001
        pass

    # Fallback: Sina China 10Y government bond yield (fast, ~1000 trading days).
    try:
        with contextlib.redirect_stdout(sys.stderr):
            raw = ak.bond_gb_zh_sina(symbol="中国10年期国债")
        if raw is not None and not raw.empty and "close" in raw.columns:
            out = pd.DataFrame({
                "date": pd.to_datetime(raw["date"]).dt.strftime("%Y-%m-%d"),
                "cn10y": pd.to_numeric(raw["close"], errors="coerce"),
            }).dropna().sort_values("date").drop_duplicates("date")
            if not out.empty:
                out.to_csv(cache_path, index=False, encoding="utf-8")
                return out.reset_index(drop=True), "bond_gb_zh_sina"
    except Exception:  # noqa: BLE001
        pass

    if cache_path.exists():
        try:
            return pd.read_csv(cache_path), "stale_cache"
        except Exception:  # noqa: BLE001
            pass

    return pd.DataFrame(columns=["date", "cn10y"]), "unavailable"


def fetch_index_pe(code: str, force_refresh: bool = False) -> tuple[pd.DataFrame, str]:
    """Fetch historical PE (TTM/Average) for an index via Legulegu endpoints."""
    ensure_dirs()
    cache_path = CACHE_DIR / f"pe_{code}.csv"
    if not force_refresh and _cache_fresh(cache_path, META_CACHE_TTL_SECONDS):
        try:
            cached = pd.read_csv(cache_path)
            if not cached.empty:
                return cached, "cache"
        except Exception:  # noqa: BLE001
            pass

    import akshare as ak  # type: ignore

    for kind, sym in PE_SOURCE_MAP.get(code, []):
        for attempt in range(2):
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    if kind == "index_lg":
                        raw = ak.stock_index_pe_lg(symbol=sym)
                        pe_col = "滚动市盈率" if "滚动市盈率" in raw.columns else "静态市盈率"
                    else:
                        raw = ak.stock_market_pe_lg(symbol=sym)
                        pe_col = "平均市盈率"

                if raw is not None and not raw.empty and "日期" in raw.columns and pe_col in raw.columns:
                    out = pd.DataFrame({
                        "date": pd.to_datetime(raw["日期"]).dt.strftime("%Y-%m-%d"),
                        "pe": pd.to_numeric(raw[pe_col], errors="coerce"),
                    }).dropna().sort_values("date").drop_duplicates("date")
                    if not out.empty:
                        out.to_csv(cache_path, index=False, encoding="utf-8")
                        return out.reset_index(drop=True), f"{kind}:{sym}"
            except Exception:  # noqa: BLE001
                if attempt == 0:
                    time.sleep(0.5)
                    continue
            break

    if cache_path.exists():
        try:
            return pd.read_csv(cache_path), "stale_cache"
        except Exception:  # noqa: BLE001
            pass

    return pd.DataFrame(columns=["date", "pe"]), "unavailable"


def fetch_all_market_data(force_refresh: bool = False) -> dict[str, Any]:
    """Fetch all 5 broad-based indices, their PE series, and China 10Y Treasury yield."""
    bond_df, bond_src = fetch_bond_cn10y(force_refresh=force_refresh)

    prices: dict[str, pd.DataFrame] = {}
    pes: dict[str, pd.DataFrame] = {}
    sources: dict[str, str] = {"bond": bond_src}
    errors: dict[str, str] = {}

    def _load_price(item: dict[str, str]) -> tuple[str, pd.DataFrame, str]:
        code = item["code"]
        p_df, p_src = fetch_index_history(code, force_refresh=force_refresh)
        return code, p_df, p_src

    price_sources: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = {pool.submit(_load_price, item): item["code"] for item in INDICES}
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                c, p_df, p_src = fut.result()
                prices[c] = p_df
                price_sources[c] = p_src
            except Exception as exc:  # noqa: BLE001
                errors[code] = str(exc)

    # Fetch Legulegu PE sequentially with polite pacing to avoid concurrent anti-bot throttling.
    for item in INDICES:
        code = item["code"]
        if code not in prices:
            continue
        pe_df, pe_src = fetch_index_pe(code, force_refresh=force_refresh)
        pes[code] = pe_df
        sources[code] = f"{price_sources.get(code, '')} | pe:{pe_src}"
        if pe_src not in ("cache", "stale_cache", "unavailable"):
            time.sleep(0.35)

    return {
        "bond_df": bond_df,
        "prices": prices,
        "pes": pes,
        "sources": sources,
        "errors": errors,
    }
