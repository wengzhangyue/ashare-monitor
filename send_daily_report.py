#!/usr/bin/env python3
"""Daily A-Share Regime Dashboard Report Sender (Feishu Webhook + SMTP Email with HTML attachment)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config, notifier, server  # noqa: E402
from export_snapshot import export_snapshot  # noqa: E402


def _ensure_utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            try:
                s.reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass


def run_daily_report(
    *,
    force_refresh: bool = True,
    channels: tuple[str, ...] = ("feishu", "email"),
    dry_run: bool = False,
) -> dict:
    config.ensure_dirs()
    reports_dir = config.DATA_DIR / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    overview = server.build_overview_payload(force_refresh=force_refresh)
    trade_date = (overview.get("market") or {}).get("trade_date") or dt.date.today().strftime("%Y-%m-%d")

    dated_report = reports_dir / f"ashare_dashboard_{trade_date}.html"
    latest_report = ROOT / "dashboard_snapshot.html"
    export_snapshot(dated_report)
    export_snapshot(latest_report)

    cfg = config.load_config()
    if dry_run:
        title, md_body, _ = notifier.build_daily_digest_messages(overview, attachment_name=dated_report.name)
        channel_results = {
            ch: {
                "ok": True,
                "dry_run": True,
                "configured": bool(
                    (cfg["notifications"].get(ch) or {}).get("webhook_url")
                    if ch != "email"
                    else (cfg["notifications"].get("email") or {}).get("username")
                ),
                "enabled": bool((cfg["notifications"].get(ch) or {}).get("enabled")),
            }
            for ch in channels
        }
        preview = {"title": title, "markdown_preview": md_body}
    else:
        channel_results = notifier.dispatch_daily_digest(
            notif_cfg=cfg["notifications"],
            overview=overview,
            attachment_path=dated_report,
            channels=channels,
        )
        preview = None

    record = {
        "sent_at": dt.datetime.now().isoformat(timespec="seconds"),
        "trade_date": trade_date,
        "market_score": overview["market"]["score"],
        "market_level": overview["market"]["level_label"],
        "report_path": str(dated_report),
        "report_size_bytes": dated_report.stat().st_size,
        "dry_run": dry_run,
        "channels": channel_results,
    }
    if preview:
        record["preview"] = preview

    log_path = config.DATA_DIR / "daily_push_log.jsonl"
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    return record


def main() -> int:
    _ensure_utf8()
    parser = argparse.ArgumentParser(description="Generate and push daily A-share regime dashboard via Feishu & Email.")
    parser.add_argument("--no-refresh", action="store_true", help="Use cached market data if fresh instead of forcing AKShare refresh.")
    parser.add_argument("--channels", default="feishu,email", help="Comma-separated channels (default: feishu,email).")
    parser.add_argument("--dry-run", action="store_true", help="Generate HTML report and preview message without sending externally.")
    args = parser.parse_args()

    ch_tuple = tuple(c.strip().lower() for c in args.channels.split(",") if c.strip())
    result = run_daily_report(
        force_refresh=not args.no_refresh,
        channels=ch_tuple,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
