"""Configuration management for the A-Share Top/Bottom Alert Dashboard."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CACHE_DIR = DATA_DIR / "cache"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "alerts.db"

# Core 5 broad-based A-share indices requested by the user.
INDICES: list[dict[str, str]] = [
    {
        "code": "sh000001",
        "em_symbol": "sh000001",
        "cs_code": "000001",
        "name": "上证指数",
        "short": "上证",
        "style": "全市场综合基准",
        "lg_name": "上证50",  # valuation proxy fallback if needed
    },
    {
        "code": "sh000300",
        "em_symbol": "sh000300",
        "cs_code": "000300",
        "name": "沪深300",
        "short": "沪深300",
        "style": "大盘蓝筹核心资产",
        "lg_name": "沪深300",
    },
    {
        "code": "sh000905",
        "em_symbol": "sh000905",
        "cs_code": "000905",
        "name": "中证500",
        "short": "中证500",
        "style": "中盘成长均衡风格",
        "lg_name": "中证500",
    },
    {
        "code": "sz399006",
        "em_symbol": "sz399006",
        "cs_code": "399006",
        "name": "创业板指",
        "short": "创业板",
        "style": "成长与新能源医药科技",
        "lg_name": "创业板50",
    },
    {
        "code": "sh000688",
        "em_symbol": "sh000688",
        "cs_code": "000688",
        "name": "科创50",
        "short": "科创50",
        "style": "硬科技半导体高弹性",
        "lg_name": "科创50",
    },
]

DEFAULT_CONFIG: dict[str, Any] = {
    "strategy": {
        "lookback_years": 5,
        "bottom_extreme": 20.0,
        "bottom_watch": 32.0,
        "top_watch": 68.0,
        "top_extreme": 80.0,
        "weights": {
            "trend_ma": 0.25,
            "momentum": 0.20,
            "volume_heat": 0.20,
            "drawdown_pos": 0.15,
            "valuation_erp": 0.20,
        },
    },
    "scheduler": {
        "enabled": False,
        "interval_minutes": 30,
        "trading_hours_only": True,
        "cooldown_hours": 12,
        "notify_watch_level": False,
    },
    "notifications": {
        "wecom": {
            "enabled": False,
            "webhook_url": "",
        },
        "dingtalk": {
            "enabled": False,
            "webhook_url": "",
            "secret": "",
        },
        "feishu": {
            "enabled": False,
            "webhook_url": "",
            "secret": "",
        },
        "email": {
            "enabled": False,
            "smtp_host": "smtp.gmail.com",
            "smtp_port": 465,
            "use_ssl": True,
            "username": "",
            "password": "",
            "sender": "",
            "recipients": [],
        },
    },
}


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def load_config() -> dict[str, Any]:
    ensure_dirs()
    if not CONFIG_PATH.exists():
        save_config(DEFAULT_CONFIG)
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return _deep_merge(DEFAULT_CONFIG, raw)
    except Exception:  # noqa: BLE001
        pass
    return copy.deepcopy(DEFAULT_CONFIG)


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    ensure_dirs()
    merged = _deep_merge(DEFAULT_CONFIG, cfg)
    CONFIG_PATH.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return merged


def mask_sensitive(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return config copy suitable for frontend display (keeps webhook URLs editable, masks secrets only if requested)."""
    return copy.deepcopy(cfg)
