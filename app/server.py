"""HTTP API Server & Background Alert Scheduler for A-Share Top/Bottom Monitor."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import mimetypes
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pandas as pd

from . import alert_store, config, data_fetcher, notifier, strategy

STATIC_DIR = Path(__file__).resolve().parent / "static"

# In-memory snapshot cache of evaluated DataFrames so detail/backtest calls are instant.
_STATE_LOCK = threading.Lock()
_EVAL_CACHE: dict[str, Any] = {
    "updated_at": None,
    "bond_df": None,
    "prices": {},
    "pes": {},
    "evaluated": {},
    "sources": {},
}


def _is_a_share_trading_window(now: dt.datetime | None = None) -> bool:
    now = now or dt.datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.hour * 100 + now.minute
    return 925 <= hm <= 1515


def _refresh_evaluated(force_refresh: bool = False, strategy_override: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = config.load_config()
    strat_cfg = strategy_override or cfg["strategy"]

    with _STATE_LOCK:
        need_fetch = force_refresh or not _EVAL_CACHE["prices"]

    if need_fetch:
        bundle = data_fetcher.fetch_all_market_data(force_refresh=force_refresh)
    else:
        with _STATE_LOCK:
            bundle = {
                "bond_df": _EVAL_CACHE["bond_df"],
                "prices": _EVAL_CACHE["prices"],
                "pes": _EVAL_CACHE["pes"],
                "sources": _EVAL_CACHE["sources"],
                "errors": {},
            }

    evaluated: dict[str, pd.DataFrame] = {}
    for item in config.INDICES:
        code = item["code"]
        p_df = bundle["prices"].get(code)
        if p_df is None or p_df.empty:
            continue
        pe_df = bundle["pes"].get(code)
        evaluated[code] = strategy.evaluate_index_series(
            price_df=p_df,
            strategy_cfg=strat_cfg,
            pe_df=pe_df,
            bond_df=bundle["bond_df"],
        )

    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if strategy_override is None:
        with _STATE_LOCK:
            _EVAL_CACHE["updated_at"] = now_str
            _EVAL_CACHE["bond_df"] = bundle["bond_df"]
            _EVAL_CACHE["prices"] = bundle["prices"]
            _EVAL_CACHE["pes"] = bundle["pes"]
            _EVAL_CACHE["evaluated"] = evaluated
            _EVAL_CACHE["sources"] = bundle["sources"]

    return {
        "updated_at": now_str,
        "bond_df": bundle["bond_df"],
        "evaluated": evaluated,
        "sources": bundle["sources"],
        "strategy": strat_cfg,
    }


def build_overview_payload(force_refresh: bool = False) -> dict[str, Any]:
    snap = _refresh_evaluated(force_refresh=force_refresh)
    evaluated = snap["evaluated"]
    strat_cfg = snap["strategy"]

    indices_out: list[dict[str, Any]] = []
    scores_for_market: list[float] = []
    latest_trade_date = ""
    latest_cn10y = None

    bond_df = snap.get("bond_df")
    if bond_df is not None and not bond_df.empty:
        latest_cn10y = strategy._clean_float(bond_df["cn10y"].iloc[-1], 3)

    for item in config.INDICES:
        code = item["code"]
        df = evaluated.get(code)
        if df is None or df.empty:
            continue
        last = df.iloc[-1]
        trade_date = pd.Timestamp(last["date"]).strftime("%Y-%m-%d")
        if trade_date > latest_trade_date:
            latest_trade_date = trade_date

        score = float(last["score"])
        level = str(last["level"])
        lv_meta = strategy.LEVEL_META[level]
        scores_for_market.append(score)

        raw_weights = strat_cfg.get("weights") or {}
        factor_vals = {
            "trend_ma": strategy._clean_float(last["f_trend_ma"], 1),
            "momentum": strategy._clean_float(last["f_momentum"], 1),
            "volume_heat": strategy._clean_float(last["f_volume_heat"], 1),
            "drawdown_pos": strategy._clean_float(last["f_drawdown_pos"], 1),
            "valuation_erp": strategy._clean_float(last["f_valuation_erp"], 1),
        }
        active_w_sum = sum(
            float(raw_weights.get(k, 0.0))
            for k, v in factor_vals.items()
            if v is not None and float(raw_weights.get(k, 0.0)) > 0
        )
        eff_weights = {
            k: round((float(raw_weights.get(k, 0.0)) / active_w_sum) * 100.0, 1)
            if (v is not None and active_w_sum > 0 and float(raw_weights.get(k, 0.0)) > 0)
            else 0.0
            for k, v in factor_vals.items()
        }

        indices_out.append({
            "code": code,
            "name": item["name"],
            "short": item["short"],
            "style": item["style"],
            "trade_date": trade_date,
            "close": strategy._clean_float(last["close"], 2),
            "pct_change": strategy._clean_float(last["pct_change"], 2),
            "score": round(score, 1),
            "level": level,
            "level_label": lv_meta["label"],
            "direction": lv_meta["direction"],
            "tone": lv_meta["tone"],
            "tags": strategy.extract_signal_tags(last),
            "summary": strategy.build_summary_text(last, level),
            "factors": factor_vals,
            "effective_weights": eff_weights,
            "metrics": {
                "bias250": strategy._clean_float(last["bias250"], 2),
                "bias120": strategy._clean_float(last["bias120"], 2),
                "rsi14": strategy._clean_float(last["rsi14"], 1),
                "macd_hist": strategy._clean_float(last["macd_hist"], 2),
                "vol_pct_250": strategy._clean_float(last["vol_pct_250"], 1),
                "vol_ratio": strategy._clean_float(last["vol_ratio"], 2),
                "drawdown_3y": strategy._clean_float(last["drawdown_3y"], 2),
                "pe_ttm": strategy._clean_float(last["pe_ttm"], 2),
                "pe_pct_10y": strategy._clean_float(last.get("pe_pct_10y"), 1),
                "cn10y": strategy._clean_float(last["cn10y"], 2),
                "erp": strategy._clean_float(last["erp"], 2),
                "erp_pct_10y": strategy._clean_float(last.get("erp_pct_10y"), 1),
            },
            "source": snap["sources"].get(code, ""),
        })

    market_score = round(sum(scores_for_market) / len(scores_for_market), 1) if scores_for_market else 50.0
    m_level = strategy._classify_score(market_score, strat_cfg)
    m_meta = strategy.LEVEL_META[m_level]

    breadth_counts = {
        "bottom_extreme": sum(1 for i in indices_out if i["level"] == "BOTTOM_EXTREME"),
        "bottom_watch": sum(1 for i in indices_out if i["level"] == "BOTTOM_WATCH"),
        "neutral": sum(1 for i in indices_out if i["level"] == "NEUTRAL"),
        "top_watch": sum(1 for i in indices_out if i["level"] == "TOP_WATCH"),
        "top_extreme": sum(1 for i in indices_out if i["level"] == "TOP_EXTREME"),
    }
    bottom_total = breadth_counts["bottom_extreme"] + breadth_counts["bottom_watch"]
    top_total = breadth_counts["top_extreme"] + breadth_counts["top_watch"]
    if bottom_total >= 4:
        breadth_note = f"{len(indices_out)}大宽基中有 {bottom_total} 个进入底部区（{breadth_counts['bottom_extreme']}个黄金坑），呈现全面冰点共振"
    elif top_total >= 4:
        breadth_note = f"{len(indices_out)}大宽基中有 {top_total} 个进入顶部警戒区（{breadth_counts['top_extreme']}个极度过热），注意全面止盈风控"
    elif bottom_total >= 2 and breadth_counts["neutral"] >= 1:
        breadth_note = f"{bottom_total}个宽基处于底部区、{breadth_counts['neutral']}个中性震荡，市场呈明显结构分化"
    elif top_total >= 2 and breadth_counts["neutral"] >= 1:
        breadth_note = f"{top_total}个宽基偏热、{breadth_counts['neutral']}个中性，局部过热需防轮动回撤"
    else:
        breadth_note = "五大核心宽基整体处于常规震荡带，未见极端共振信号"

    src_vals = list({s.split(" | ")[0] for k, s in snap["sources"].items() if k != "bond" and s})
    return {
        "updated_at": snap["updated_at"],
        "data_source_summary": ", ".join(src_vals) or "AKShare",
        "market": {
            "score": market_score,
            "level": m_level,
            "level_label": m_meta["label"],
            "direction": m_meta["direction"],
            "tone": m_meta["tone"],
            "trade_date": latest_trade_date,
            "cn10y": latest_cn10y,
            "breadth": breadth_counts,
            "breadth_note": breadth_note,
        },
        "indices": indices_out,
        "strategy": strat_cfg,
    }


def build_index_detail(code: str, years: int = 5) -> dict[str, Any]:
    with _STATE_LOCK:
        df = _EVAL_CACHE["evaluated"].get(code)
    if df is None or df.empty:
        snap = _refresh_evaluated(force_refresh=False)
        df = snap["evaluated"].get(code)
    if df is None or df.empty:
        raise ValueError(f"未找到指数 {code} 的数据")

    cfg = config.load_config()
    strat_cfg = cfg["strategy"]
    idx_meta = next((i for i in config.INDICES if i["code"] == code), {"code": code, "name": code})

    end_dt = df["date"].iloc[-1]
    start_dt = end_dt - pd.Timedelta(days=max(1, int(years)) * 365 + 15)
    sub = df[df["date"] >= start_dt].reset_index(drop=True)
    if sub.empty:
        sub = df.reset_index(drop=True)

    bands, episodes = strategy.extract_regime_zones(sub, merge_gap_days=5)
    series = [
        {
            "date": pd.Timestamp(r["date"]).strftime("%Y-%m-%d"),
            "close": strategy._clean_float(r["close"], 2),
            "ma250": strategy._clean_float(r["ma250"], 2),
            "score": strategy._clean_float(r["score"], 1),
            "level": str(r["level"]),
        }
        for _, r in sub.iterrows()
    ]
    return {
        "index": idx_meta,
        "strategy": strat_cfg,
        "series": series,
        "zones": bands,
        "zone_episodes": episodes,
    }


def run_alert_scan(force_refresh: bool = False) -> dict[str, Any]:
    """Scan all 5 indices, persist new alerts with cooldown, and dispatch enabled notifications."""
    cfg = config.load_config()
    sch = cfg["scheduler"]
    notif_cfg = cfg["notifications"]
    overview = build_overview_payload(force_refresh=force_refresh)

    cooldown = float(sch.get("cooldown_hours", 12))
    notify_watch = bool(sch.get("notify_watch_level", False))

    to_record: list[dict[str, Any]] = []
    to_push: list[dict[str, Any]] = []

    for item in overview["indices"]:
        level = item["level"]
        if level == "NEUTRAL":
            continue
        if not alert_store.should_emit_alert(
            index_code=item["code"],
            level=level,
            trade_date=item["trade_date"],
            cooldown_hours=cooldown,
        ):
            continue
        to_record.append(item)
        if level in ("BOTTOM_EXTREME", "TOP_EXTREME") or notify_watch:
            to_push.append(item)

    channel_results: dict[str, Any] = {}
    if to_push:
        channel_results = notifier.dispatch_notifications(
            notif_cfg=notif_cfg,
            alert_items=[
                {
                    "index_code": it["code"],
                    "index_name": it["name"],
                    "level": it["level"],
                    "level_label": it["level_label"],
                    "direction": it["direction"],
                    "score": it["score"],
                    "close_price": it["close"],
                    "pct_change": it["pct_change"],
                    "tags": it["tags"],
                    "summary": it["summary"],
                }
                for it in to_push
            ],
            market_score=overview["market"]["score"],
        )

    saved_alerts = []
    for it in to_record:
        pushed_here = channel_results if it in to_push else {}
        rec = alert_store.record_alert(
            trade_date=it["trade_date"],
            index_code=it["code"],
            index_name=it["name"],
            level=it["level"],
            direction=it["direction"],
            score=it["score"],
            close_price=it["close"],
            pct_change=it["pct_change"],
            summary=it["summary"],
            tags=it["tags"],
            channel_results=pushed_here,
        )
        saved_alerts.append(rec)

    return {
        "scanned_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "market_score": overview["market"]["score"],
        "triggered_count": len(saved_alerts),
        "alerts": saved_alerts,
        "channel_results": channel_results,
    }


def _scheduler_loop(stop_event: threading.Event) -> None:
    last_run = 0.0
    while not stop_event.is_set():
        try:
            cfg = config.load_config()
            sch = cfg.get("scheduler") or {}
            if sch.get("enabled"):
                interval_sec = max(300, int(sch.get("interval_minutes", 30)) * 60)
                if time.time() - last_run >= interval_sec:
                    if not sch.get("trading_hours_only", True) or _is_a_share_trading_window():
                        run_alert_scan(force_refresh=True)
                        last_run = time.time()
        except Exception as exc:  # noqa: BLE001
            print(f"[scheduler] error: {exc}", file=sys.stderr)
        stop_event.wait(30.0)


def _validate_strategy_cfg(strat: dict[str, Any] | None) -> None:
    if not isinstance(strat, dict):
        return
    be = float(strat.get("bottom_extreme", 20.0))
    bw = float(strat.get("bottom_watch", 32.0))
    tw = float(strat.get("top_watch", 68.0))
    te = float(strat.get("top_extreme", 80.0))
    if not (0 <= be < bw < tw < te <= 100):
        raise ValueError("阈值必须满足：0 ≤ 极度底部 < 底部关注 < 顶部警戒 < 极度顶部 ≤ 100")
    weights = strat.get("weights")
    if isinstance(weights, dict):
        w_vals = [float(v) for v in weights.values()]
        if any(v < 0 for v in w_vals) or sum(w_vals) <= 0:
            raise ValueError("五维因子权重不能为负数，且总和必须大于 0")


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        sys.stderr.write(f"[http] {self.address_string()} - {format % args}\n")

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}

    def _serve_static(self, rel_path: str) -> None:
        target = (STATIC_DIR / rel_path.lstrip("/")).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif target.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        raw = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        try:
            if path == "/" or path == "/index.html":
                self._serve_static("index.html")
                return
            if path.startswith("/static/"):
                self._serve_static(path[len("/static/"):])
                return
            if path == "/api/health":
                self._send_json({"ok": True, "time": dt.datetime.now().isoformat(timespec="seconds")})
                return
            if path == "/api/overview":
                force = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
                self._send_json(build_overview_payload(force_refresh=force))
                return
            if path.startswith("/api/index/"):
                code = path[len("/api/index/"):].strip("/")
                years = int(qs.get("years", ["5"])[0])
                self._send_json(build_index_detail(code, years=years))
                return
            if path == "/api/config":
                self._send_json(config.mask_sensitive(config.load_config()))
                return
            if path == "/api/alerts":
                limit = int(qs.get("limit", ["100"])[0])
                direction = qs.get("direction", [None])[0]
                code = qs.get("code", [None])[0]
                self._send_json({"alerts": alert_store.list_alerts(limit=limit, direction=direction, index_code=code)})
                return

            self._send_json({"error": f"Unknown endpoint: {path}"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()

            if path == "/api/config":
                if "strategy" in body:
                    _validate_strategy_cfg(body.get("strategy"))
                saved = config.save_config(body)
                # Re-evaluate cached raw series immediately if strategy changed.
                if "strategy" in body:
                    _refresh_evaluated(force_refresh=False)
                self._send_json({"ok": True, "config": saved})
                return

            if path == "/api/backtest":
                code = str(body.get("code") or "sh000300")
                years = int(body.get("years") or 5)
                strat_override = body.get("strategy")
                _validate_strategy_cfg(strat_override)
                snap = _refresh_evaluated(force_refresh=False, strategy_override=strat_override)
                df = snap["evaluated"].get(code)
                if df is None or df.empty:
                    self._send_json({"error": f"无指数 {code} 数据"}, status=HTTPStatus.BAD_REQUEST)
                    return
                res = strategy.run_backtest(df, snap["strategy"], years=years)
                res["code"] = code
                self._send_json(res)
                return

            if path == "/api/alerts/scan":
                force = bool(body.get("force", False))
                self._send_json(run_alert_scan(force_refresh=force))
                return

            if path == "/api/report/daily":
                from export_snapshot import export_snapshot
                force = bool(body.get("force_refresh", False))
                overview = build_overview_payload(force_refresh=force)
                trade_date = (overview.get("market") or {}).get("trade_date") or dt.date.today().strftime("%Y-%m-%d")
                reports_dir = config.DATA_DIR / "reports"
                reports_dir.mkdir(parents=True, exist_ok=True)
                dated_path = reports_dir / f"ashare_dashboard_{trade_date}.html"
                export_snapshot(dated_path)
                cfg = config.load_config()
                channels = tuple(body.get("channels") or ["feishu", "email"])
                res = notifier.dispatch_daily_digest(
                    notif_cfg=cfg["notifications"],
                    overview=overview,
                    attachment_path=dated_path,
                    channels=channels,
                )
                self._send_json({
                    "ok": True,
                    "trade_date": trade_date,
                    "market_score": overview["market"]["score"],
                    "report_path": str(dated_path),
                    "channels": res,
                })
                return

            if path == "/api/notifications/test":
                channel = str(body.get("channel") or "").strip()
                cfg = config.load_config()
                sample = [{
                    "index_code": "sh000300",
                    "index_name": "沪深300（测试预警）",
                    "level": "BOTTOM_EXTREME",
                    "level_label": "极度底部 · 黄金坑（测试）",
                    "direction": "BOTTOM",
                    "score": 16.8,
                    "close_price": 3912.01,
                    "pct_change": -0.65,
                    "tags": ["测试连通性", "高股债性价比", "地量缩量"],
                    "summary": "这是一条来自 A股顶底预警监控看板 的测试推送消息，收到即说明通知通道配置成功。",
                }]
                result = notifier.dispatch_notifications(
                    notif_cfg=cfg["notifications"],
                    alert_items=sample,
                    market_score=18.5,
                    only_channel=channel or None,
                )
                self._send_json({"ok": True, "result": result})
                return

            self._send_json({"error": f"Unknown endpoint: {path}"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/alerts":
            deleted = alert_store.clear_alerts()
            self._send_json({"ok": True, "deleted": deleted})
            return
        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)


class StrictThreadingHTTPServer(ThreadingHTTPServer):
    # Prevent Windows SO_REUSEADDR from silently binding onto an already-occupied port.
    allow_reuse_address = False


def run_server(host: str = "127.0.0.1", port: int = 8866) -> None:
    config.ensure_dirs()
    alert_store.init_db()
    stop_event = threading.Event()
    t = threading.Thread(target=_scheduler_loop, args=(stop_event,), daemon=True)
    t.start()

    server = StrictThreadingHTTPServer((host, port), DashboardHandler)
    print(f"A股顶底预警监控看板已启动: http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="A-Share Top/Bottom Alert Dashboard Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8866)
    args = parser.parse_args()
    run_server(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
