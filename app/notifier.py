"""Multi-channel notification dispatcher: WeCom, DingTalk, Feishu Webhooks & SMTP/Gmail Email."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib
import time
import urllib.parse
import urllib.request
from email import encoders
from email.header import Header
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any


def _http_post_json(url: str, payload: dict[str, Any], timeout: int = 12) -> tuple[bool, str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return (200 <= resp.status < 300), body[:300]
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def send_wecom(cfg: dict[str, Any], title: str, markdown_body: str) -> dict[str, Any]:
    url = (cfg.get("webhook_url") or "").strip()
    if not url:
        return {"ok": False, "detail": "未配置企业微信 Webhook URL"}
    payload = {
        "msgtype": "markdown",
        "markdown": {
            "content": f"### {title}\n{markdown_body}",
        },
    }
    ok, detail = _http_post_json(url, payload)
    if ok:
        try:
            j = json.loads(detail)
            if j.get("errcode", 0) != 0:
                ok = False
        except Exception:  # noqa: BLE001
            pass
    return {"ok": ok, "detail": detail}


def send_dingtalk(cfg: dict[str, Any], title: str, markdown_body: str) -> dict[str, Any]:
    url = (cfg.get("webhook_url") or "").strip()
    if not url:
        return {"ok": False, "detail": "未配置钉钉 Webhook URL"}
    secret = (cfg.get("secret") or "").strip()
    if secret:
        ts = str(round(time.time() * 1000))
        string_to_sign = f"{ts}\n{secret}".encode("utf-8")
        hmac_code = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}timestamp={ts}&sign={sign}"

    payload = {
        "msgtype": "markdown",
        "markdown": {
            "title": title,
            "text": f"### {title}\n\n{markdown_body}",
        },
    }
    ok, detail = _http_post_json(url, payload)
    if ok:
        try:
            j = json.loads(detail)
            if j.get("errcode", 0) != 0:
                ok = False
        except Exception:  # noqa: BLE001
            pass
    return {"ok": ok, "detail": detail}


def send_feishu(cfg: dict[str, Any], title: str, markdown_body: str) -> dict[str, Any]:
    url = (cfg.get("webhook_url") or "").strip()
    if not url:
        return {"ok": False, "detail": "未配置飞书 Webhook URL"}

    payload: dict[str, Any] = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": "red" if "顶" in title else ("green" if "底" in title else "blue"),
            },
            "elements": [
                {
                    "tag": "markdown",
                    "content": markdown_body,
                }
            ],
        },
    }
    secret = (cfg.get("secret") or "").strip()
    if secret:
        ts = str(int(time.time()))
        string_to_sign = f"{ts}\n{secret}".encode("utf-8")
        hmac_code = hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()
        payload["timestamp"] = ts
        payload["sign"] = base64.b64encode(hmac_code).decode("utf-8")

    ok, detail = _http_post_json(url, payload)
    if ok:
        try:
            j = json.loads(detail)
            if j.get("code", 0) != 0 and j.get("StatusCode", 0) != 0:
                ok = False
        except Exception:  # noqa: BLE001
            pass
    return {"ok": ok, "detail": detail}


def send_email(
    cfg: dict[str, Any],
    title: str,
    plain_body: str,
    html_body: str,
    attachments: list[str | Path] | None = None,
) -> dict[str, Any]:
    host = (cfg.get("smtp_host") or "").strip()
    port = int(cfg.get("smtp_port") or 465)
    use_ssl = bool(cfg.get("use_ssl", True))
    username = (cfg.get("username") or "").strip()
    password = (cfg.get("password") or "").strip()
    sender = (cfg.get("sender") or username).strip()
    recipients_raw = cfg.get("recipients") or []
    if isinstance(recipients_raw, str):
        recipients = [r.strip() for r in recipients_raw.split(",") if r.strip()]
    else:
        recipients = [str(r).strip() for r in recipients_raw if str(r).strip()]

    if not host or not sender or not recipients:
        return {"ok": False, "detail": "SMTP 主机、发件人或收件人未完整配置"}

    if attachments:
        msg = MIMEMultipart("mixed")
        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(plain_body, "plain", "utf-8"))
        alt.attach(MIMEText(html_body, "html", "utf-8"))
        msg.attach(alt)
        for att in attachments:
            p = Path(att)
            if not p.is_file():
                continue
            part = MIMEBase("application", "octet-stream")
            part.set_payload(p.read_bytes())
            encoders.encode_base64(part)
            part.add_header("Content-Disposition", "attachment", filename=("utf-8", "", p.name))
            msg.attach(part)
    else:
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(plain_body, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))

    msg["Subject"] = Header(title, "utf-8")
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)

    try:
        if use_ssl:
            with smtplib.SMTP_SSL(host, port, timeout=15) as server:
                if username and password:
                    server.login(username, password)
                server.sendmail(sender, recipients, msg.as_string())
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                server.ehlo()
                server.starttls()
                if username and password:
                    server.login(username, password)
                server.sendmail(sender, recipients, msg.as_string())
        return {"ok": True, "detail": f"已发送至 {', '.join(recipients)}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def build_alert_messages(alert_items: list[dict[str, Any]], market_score: float) -> tuple[str, str, str]:
    """Build (title, markdown_body, html_body) for one or more triggered alerts."""
    has_top = any(a.get("direction") == "TOP" for a in alert_items)
    has_bottom = any(a.get("direction") == "BOTTOM" for a in alert_items)
    if has_bottom and not has_top:
        prefix = "【A股底部预警】"
    elif has_top and not has_bottom:
        prefix = "【A股顶部预警】"
    else:
        prefix = "【A股顶底监控预警】"

    names = "、".join(a["index_name"] for a in alert_items[:3])
    if len(alert_items) > 3:
        names += f" 等{len(alert_items)}个指数"
    title = f"{prefix}{names} | 全市场温度 {market_score:.1f}"

    md_lines = [
        f"> 全市场综合温度：**{market_score:.1f} / 100**（<20 极度底部，>80 极度顶部）",
        "",
    ]
    html_rows = []
    for item in alert_items:
        tags_str = " / ".join(item.get("tags") or []) or "多因子共振"
        pct = item.get("pct_change")
        pct_str = f"{pct:+.2f}%" if isinstance(pct, (int, float)) else "-"
        md_lines.append(
            f"- **{item['index_name']} ({item['index_code']})** — `{item['level_label']}` | "
            f"温度 **{item['score']:.1f}** | 收盘 `{item['close_price']:.2f}` ({pct_str})\n"
            f"  - 信号特征：{tags_str}\n"
            f"  - 策略摘要：{item['summary']}"
        )
        color = "#10b981" if item.get("direction") == "BOTTOM" else "#ef4444"
        html_rows.append(
            f"<tr>"
            f"<td style='padding:8px;border:1px solid #e2e8f0;'><b>{item['index_name']}</b><br><small>{item['index_code']}</small></td>"
            f"<td style='padding:8px;border:1px solid #e2e8f0;color:{color};font-weight:700;'>{item['level_label']}</td>"
            f"<td style='padding:8px;border:1px solid #e2e8f0;text-align:right;'><b>{item['score']:.1f}</b></td>"
            f"<td style='padding:8px;border:1px solid #e2e8f0;text-align:right;'>{item['close_price']:.2f} ({pct_str})</td>"
            f"<td style='padding:8px;border:1px solid #e2e8f0;'>{tags_str}<br><small>{item['summary']}</small></td>"
            f"</tr>"
        )

    md_lines.append("")
    md_lines.append("*数据来源：AKShare | 仅供参考，不构成投资建议*")
    markdown_body = "\n".join(md_lines)

    html_body = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; color: #0f172a; max-width: 720px;">
      <h2 style="margin-bottom:8px;">{title}</h2>
      <p style="color:#475569;margin-top:0;">全市场综合温度：<b>{market_score:.1f} / 100</b>（低于20为极度底部机会区，高于80为极度顶部风险区）</p>
      <table style="border-collapse:collapse;width:100%;font-size:14px;">
        <thead>
          <tr style="background:#f8fafc;">
            <th style="padding:8px;border:1px solid #e2e8f0;text-align:left;">指数</th>
            <th style="padding:8px;border:1px solid #e2e8f0;text-align:left;">预警级别</th>
            <th style="padding:8px;border:1px solid #e2e8f0;text-align:right;">温度</th>
            <th style="padding:8px;border:1px solid #e2e8f0;text-align:right;">收盘/涨跌</th>
            <th style="padding:8px;border:1px solid #e2e8f0;text-align:left;">核心触发因子</th>
          </tr>
        </thead>
        <tbody>{''.join(html_rows)}</tbody>
      </table>
      <p style="font-size:12px;color:#94a3b8;margin-top:14px;">数据来源：AKShare 开源财经接口库。本预警为量化模型输出，仅供参考，不构成投资建议。</p>
    </div>
    """
    return title, markdown_body, html_body


def dispatch_notifications(
    notif_cfg: dict[str, Any],
    alert_items: list[dict[str, Any]],
    market_score: float,
    only_channel: str | None = None,
) -> dict[str, Any]:
    """Send alerts across all enabled channels (or a single named channel for testing)."""
    title, md_body, html_body = build_alert_messages(alert_items, market_score)
    results: dict[str, Any] = {}

    def _should(name: str) -> bool:
        if only_channel:
            return name == only_channel
        return bool((notif_cfg.get(name) or {}).get("enabled"))

    if _should("wecom"):
        results["wecom"] = send_wecom(notif_cfg.get("wecom") or {}, title, md_body)
    if _should("dingtalk"):
        results["dingtalk"] = send_dingtalk(notif_cfg.get("dingtalk") or {}, title, md_body)
    if _should("feishu"):
        results["feishu"] = send_feishu(notif_cfg.get("feishu") or {}, title, md_body)
    if _should("email"):
        results["email"] = send_email(notif_cfg.get("email") or {}, title, md_body, html_body)

    return results


def build_daily_digest_messages(
    overview: dict[str, Any],
    attachment_name: str | None = None,
) -> tuple[str, str, str]:
    """Build (title, markdown_body, html_body) for the daily 5-index A-share regime report."""
    market = overview.get("market") or {}
    indices = overview.get("indices") or []
    trade_date = market.get("trade_date") or "-"
    m_score = float(market.get("score") or 50.0)
    m_label = market.get("level_label") or "中性震荡"
    cn10y = market.get("cn10y")
    cn10y_str = f"{float(cn10y):.2f}%" if isinstance(cn10y, (int, float)) else "暂无"
    breadth_note = market.get("breadth_note") or ""

    title = f"【A股宽基顶底日报】{trade_date} | 全市场温度 {m_score:.1f}°（{m_label}）"

    md_lines = [
        f"**交易日**：{trade_date}  |  **全市场过热温度**：**{m_score:.1f}° / 100°**（{m_label}）",
        f"**10年期国债收益率**：{cn10y_str}  |  *温度越低越便宜（绿=底部），越高越过热（红=顶部）*",
    ]
    if breadth_note:
        md_lines.append(f"**市场广度**：{breadth_note}")
    md_lines.append("")
    md_lines.append("**五大核心宽基指数明细：**")

    tone_colors = {
        "bottom-extreme": ("#059669", "#ecfdf5"),
        "bottom-watch": ("#0891b2", "#ecfeff"),
        "neutral": ("#475569", "#f8fafc"),
        "top-watch": ("#d97706", "#fffbeb"),
        "top-extreme": ("#dc2626", "#fef2f2"),
    }

    html_rows = []
    for idx in indices:
        close = idx.get("close")
        pct = idx.get("pct_change")
        score = float(idx.get("score") or 50.0)
        lv_label = idx.get("level_label") or "-"
        m = idx.get("metrics") or {}
        bias250 = m.get("bias250")
        erp = m.get("erp")
        pe = m.get("pe_ttm")
        tags = idx.get("tags") or []

        pct_str = f"{pct:+.2f}%" if isinstance(pct, (int, float)) else "-"
        bias_str = f"{bias250:+.1f}%" if isinstance(bias250, (int, float)) else "-"
        erp_str = f"PE {pe:.1f} / ERP {erp:.2f}%" if isinstance(pe, (int, float)) and isinstance(erp, (int, float)) else "暂无PE"
        tags_str = " · ".join(tags[:3]) if tags else "常规震荡"

        md_lines.append(
            f"- **{idx['name']}**（{idx['code']}）：收盘 `{close:.2f}`（{pct_str}）| 温度 **{score:.1f}°** `{lv_label}`\n"
            f"  年线乖离 {bias_str} · {erp_str} · 特征：{tags_str}"
        )

        fg, bg = tone_colors.get(idx.get("tone", "neutral"), ("#475569", "#f8fafc"))
        pct_color = "#dc2626" if (isinstance(pct, (int, float)) and pct >= 0) else "#059669"
        html_rows.append(
            f"<tr>"
            f"<td style='padding:10px 12px;border-bottom:1px solid #e2e8f0;'>"
            f"<strong style='font-size:14px;color:#0f172a;'>{idx['name']}</strong><br>"
            f"<span style='font-size:11px;color:#64748b;'>{idx['code']} · {idx.get('style', '')}</span></td>"
            f"<td style='padding:10px 12px;border-bottom:1px solid #e2e8f0;text-align:right;white-space:nowrap;'>"
            f"<strong>{close:.2f}</strong><br><span style='color:{pct_color};font-size:12px;'>{pct_str}</span></td>"
            f"<td style='padding:10px 12px;border-bottom:1px solid #e2e8f0;text-align:center;'>"
            f"<span style='display:inline-block;padding:3px 9px;border-radius:999px;background:{bg};color:{fg};font-weight:700;font-size:12px;'>{score:.1f}° · {lv_label}</span></td>"
            f"<td style='padding:10px 12px;border-bottom:1px solid #e2e8f0;font-size:12px;color:#334155;'>"
            f"年线乖离 <b>{bias_str}</b><br>{erp_str}</td>"
            f"<td style='padding:10px 12px;border-bottom:1px solid #e2e8f0;font-size:12px;color:#475569;'>"
            f"{tags_str}<br><span style='color:#64748b;'>{idx.get('summary', '')}</span></td>"
            f"</tr>"
        )

    md_lines.append("")
    md_lines.append("本地交互看板：http://127.0.0.1:8866（完整交互式 HTML 看板已作为邮件附件发送）")
    md_lines.append("*数据来源：AKShare | 量化温度计仅供参考，不构成投资建议*")
    markdown_body = "\n".join(md_lines)

    m_fg, m_bg = tone_colors.get(market.get("tone", "neutral"), ("#475569", "#f8fafc"))
    att_note = (
        f"<div style='margin-top:14px;padding:10px 14px;background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;font-size:13px;color:#1e3a8a;'>"
        f"📎 <strong>交互式完整看板附件：</strong>请下载附件 <code>{attachment_name}</code> 并直接用浏览器打开，即可查看全部 5 大宽基 5 年顶底区间走势图、五维因子分解与历史回测。"
        f"</div>"
        if attachment_name
        else ""
    )

    html_body = f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;color:#0f172a;max-width:780px;margin:0 auto;">
      <div style="background:#0f172a;color:#f8fafc;padding:18px 22px;border-radius:12px 12px 0 0;">
        <div style="font-size:12px;color:#94a3b8;">A股宽基顶底预警监控看板 · 每日盘后日报</div>
        <h2 style="margin:6px 0 8px;font-size:20px;">{trade_date} 全市场过热温度：{m_score:.1f}° / 100°</h2>
        <span style="display:inline-block;padding:4px 12px;border-radius:999px;background:{m_bg};color:{m_fg};font-weight:700;font-size:13px;">{m_label}</span>
        <span style="margin-left:12px;font-size:12px;color:#cbd5e1;">10Y国债收益率：{cn10y_str}</span>
        <div style="margin-top:10px;font-size:13px;color:#e2e8f0;">{breadth_note}</div>
      </div>
      <div style="border:1px solid #e2e8f0;border-top:none;border-radius:0 0 12px 12px;padding:16px 18px;background:#ffffff;">
        <div style="font-size:12px;color:#64748b;margin-bottom:10px;">说明：过热温度 0°~100°，<strong>越低越便宜（≤20° 极度底部黄金坑，20°~32° 底部关注）</strong>，<strong>越高越过热（68°~80° 顶部警戒，≥80° 极度顶部泡沫警报）</strong>。</div>
        <table style="border-collapse:collapse;width:100%;font-size:13px;">
          <thead>
            <tr style="background:#f8fafc;color:#475569;">
              <th style="padding:9px 12px;border-bottom:2px solid #e2e8f0;text-align:left;">宽基指数</th>
              <th style="padding:9px 12px;border-bottom:2px solid #e2e8f0;text-align:right;">收盘/涨跌</th>
              <th style="padding:9px 12px;border-bottom:2px solid #e2e8f0;text-align:center;">过热温度与状态</th>
              <th style="padding:9px 12px;border-bottom:2px solid #e2e8f0;text-align:left;">年线与估值(ERP)</th>
              <th style="padding:9px 12px;border-bottom:2px solid #e2e8f0;text-align:left;">核心特征与策略参考</th>
            </tr>
          </thead>
          <tbody>{''.join(html_rows)}</tbody>
        </table>
        {att_note}
        <p style="font-size:11px;color:#94a3b8;margin-top:14px;">数据来源：AKShare 开源财经数据接口库。本报告为量化多因子模型自动生成，仅供研究参考，不构成任何投资建议。</p>
      </div>
    </div>
    """
    return title, markdown_body, html_body


def dispatch_daily_digest(
    notif_cfg: dict[str, Any],
    overview: dict[str, Any],
    attachment_path: str | Path | None = None,
    channels: tuple[str, ...] = ("feishu", "email"),
    ignore_enabled_flag: bool = False,
) -> dict[str, Any]:
    """Send the daily 5-index report to Feishu and/or SMTP Email (with HTML dashboard attachment)."""
    att_name = Path(attachment_path).name if attachment_path and Path(attachment_path).is_file() else None
    title, md_body, html_body = build_daily_digest_messages(overview, attachment_name=att_name)
    results: dict[str, Any] = {}

    for ch in channels:
        ch_cfg = notif_cfg.get(ch) or {}
        if not ignore_enabled_flag and not ch_cfg.get("enabled"):
            results[ch] = {"ok": False, "skipped": True, "detail": f"{ch} 渠道未开启（请在看板「预警记录与通知中心」勾选启用并填写配置）"}
            continue
        if ch == "feishu":
            results["feishu"] = send_feishu(ch_cfg, title, md_body)
        elif ch == "email":
            atts = [attachment_path] if attachment_path and Path(attachment_path).is_file() else None
            results["email"] = send_email(ch_cfg, title, md_body, html_body, attachments=atts)
        elif ch == "wecom":
            results["wecom"] = send_wecom(ch_cfg, title, md_body)
        elif ch == "dingtalk":
            results["dingtalk"] = send_dingtalk(ch_cfg, title, md_body)
    return results
