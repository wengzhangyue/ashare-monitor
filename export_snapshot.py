"""Export a self-contained single-file interactive HTML dashboard snapshot (local or public GitHub Pages)."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import alert_store, config, server, strategy  # noqa: E402


def export_snapshot(
    output_path: Path | None = None,
    *,
    force_refresh: bool = False,
    public_mode: bool = False,
) -> Path:
    ov = server.build_overview_payload(force_refresh=force_refresh)
    snap = server._refresh_evaluated(force_refresh=False)
    details = {i["code"]: server.build_index_detail(i["code"], years=5) for i in ov["indices"]}
    backtests = {
        i["code"]: strategy.run_backtest(snap["evaluated"][i["code"]], snap["strategy"], years=5)
        for i in ov["indices"]
    }

    if public_mode:
        # Strictly strip all personal webhooks, emails, passwords, and private alert logs for public Pages.
        safe_cfg = copy.deepcopy(config.DEFAULT_CONFIG)
        safe_cfg["strategy"] = copy.deepcopy(snap["strategy"])
        alerts_payload = {"alerts": []}
    else:
        safe_cfg = config.load_config()
        alerts_payload = {"alerts": alert_store.list_alerts(limit=100)}

    bootstrap = {
        "public_mode": public_mode,
        "overview": ov,
        "details": details,
        "backtests": backtests,
        "config": safe_cfg,
        "alerts": alerts_payload,
    }

    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")

    # Escape closing script tags inside JSON safely
    json_blob = json.dumps(bootstrap, ensure_ascii=False).replace("</script>", "<\\/script>")
    mock_shim = (
        "<script>\n"
        f"window.__SNAPSHOT_DATA__ = {json_blob};\n"
        "(function() {\n"
        "  const realFetch = window.fetch;\n"
        "  window.fetch = async function(url, opts) {\n"
        "    const u = String(url);\n"
        "    const method = ((opts && opts.method) || 'GET').toUpperCase();\n"
        "    const okJson = (obj) => new Response(JSON.stringify(obj), { status: 200, headers: {'Content-Type': 'application/json'} });\n"
        "    if (u.startsWith('/api/overview')) {\n"
        "      if (u.includes('refresh=1') && window.__SNAPSHOT_DATA__.public_mode) {\n"
        "        setTimeout(() => typeof showToast === 'function' && showToast('当前为 GitHub Pages 托管版，数据每工作日 16:30 由 GitHub Actions 自动更新。', 4500), 100);\n"
        "      }\n"
        "      return okJson(window.__SNAPSHOT_DATA__.overview);\n"
        "    }\n"
        "    if (u.startsWith('/api/index/')) {\n"
        "      const code = u.split('/api/index/')[1].split('?')[0];\n"
        "      const yrsMatch = u.match(/years=(\\d+)/);\n"
        "      const yrs = yrsMatch ? Number(yrsMatch[1]) : 5;\n"
        "      const base = window.__SNAPSHOT_DATA__.details[code];\n"
        "      if (!base) return okJson({ error: 'Not found' });\n"
        "      if (yrs >= 5) return okJson(base);\n"
        "      const cutoffDays = yrs * 245;\n"
        "      const sliced = base.series.slice(-cutoffDays);\n"
        "      const startDate = sliced.length ? sliced[0].date : '';\n"
        "      const zones = (base.zones || []).filter(z => z.end_date >= startDate).map(z => ({ ...z, start_date: z.start_date < startDate ? startDate : z.start_date }));\n"
        "      const eps = (base.zone_episodes || []).filter(e => e.end_date >= startDate);\n"
        "      return okJson({ ...base, series: sliced, zones, zone_episodes: eps });\n"
        "    }\n"
        "    if (u.startsWith('/api/backtest')) {\n"
        "      const body = opts && opts.body ? JSON.parse(opts.body) : {};\n"
        "      const code = body.code || 'sh000300';\n"
        "      return okJson(window.__SNAPSHOT_DATA__.backtests[code] || Object.values(window.__SNAPSHOT_DATA__.backtests)[0]);\n"
        "    }\n"
        "    if (u.startsWith('/api/config')) {\n"
        "      if (method === 'POST') return okJson({ error: '静态托管版为只读展示页面；如需修改阈值或推送配置，请在仓库配置或本地运行。' });\n"
        "      return okJson(window.__SNAPSHOT_DATA__.config);\n"
        "    }\n"
        "    if (u.startsWith('/api/alerts/scan') || u.startsWith('/api/notifications/test') || u.startsWith('/api/report/daily')) {\n"
        "      return okJson({ error: '静态托管版不支持从网页直接触发后端推送，请通过 GitHub Actions 定时任务或本地看板触发。' });\n"
        "    }\n"
        "    if (u.startsWith('/api/alerts')) return okJson(window.__SNAPSHOT_DATA__.alerts);\n"
        "    return realFetch(url, opts);\n"
        "  };\n"
        "})();\n"
        "</script>"
    )

    standalone = html.replace(
        '<link rel="stylesheet" href="/static/styles.css" />',
        f"<style>\n{css}\n</style>",
    ).replace(
        '<script src="/static/app.js"></script>',
        f"{mock_shim}\n<script>\n{js}\n</script>",
    )

    out = output_path or (ROOT / "dashboard_snapshot.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(standalone, encoding="utf-8")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Export standalone interactive HTML dashboard snapshot.")
    parser.add_argument("--output", "-o", default=None, help="Output HTML path (default: ./dashboard_snapshot.html)")
    parser.add_argument("--refresh", action="store_true", help="Force live AKShare data refresh before export.")
    parser.add_argument("--public", action="store_true", help="Strip personal configs/alerts for public GitHub Pages hosting.")
    args = parser.parse_args()

    out_path = Path(args.output) if args.output else None
    out_file = export_snapshot(out_path, force_refresh=args.refresh, public_mode=args.public)
    print(f"Exported standalone dashboard snapshot: {out_file} ({out_file.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
