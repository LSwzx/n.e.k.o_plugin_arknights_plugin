"""Fight 确认卡片 HTML/CSS/summary 纯渲染函数（零 I/O、无脚本）。

所有插值先经 ``html.escape``；按钮仅使用 ``data-neko-action``，禁止 ``onclick`` 与 ``<script>``。
"""

from __future__ import annotations

import html
from typing import Any

from ..maa.award import AWARD_OPTION_LABELS, AWARD_OPTION_ORDER
from .fight_intent import FightIntent

__all__ = [
    "render_confirm_card",
    "render_resolved_card",
    "confirm_card_actions",
    "render_award_confirm_card",
    "render_award_resolved_card",
    "award_card_actions",
]

_CARD_CSS = (
    ".ak-card{font-family:system-ui,sans-serif;border:1px solid #3b4252;"
    "border-radius:10px;padding:12px 14px;background:#1e222a;color:#eceff4;max-width:360px}"
    ".ak-title{font-weight:600;font-size:14px;margin-bottom:8px}"
    ".ak-meta{font-size:12px;line-height:1.6;color:#d8dee9;margin-bottom:10px}"
    ".ak-note{font-size:11px;color:#88c0d0;margin-bottom:10px}"
    ".ak-actions{display:flex;gap:8px}"
    ".ak-btn{border:0;border-radius:6px;padding:6px 12px;font-size:12px;cursor:pointer}"
    ".ak-btn-ok{background:#5e81ac;color:#fff}"
    ".ak-btn-no{background:#434c5e;color:#eceff4}"
)


def confirm_card_actions(intent_id: str) -> dict[str, Any]:
    """返回 ``ctx.create_card`` 所需的按钮动作映射（仅 ``approve`` / ``reject`` 两项）。"""
    return {
        "approve": {
            "entry": "arknights_fight_confirm",
            "args": {"intent_id": intent_id, "decision": "approve"},
        },
        "reject": {
            "entry": "arknights_fight_confirm",
            "args": {"intent_id": intent_id, "decision": "reject"},
        },
    }


def render_confirm_card(intent: FightIntent, *, ttl_s: float) -> tuple[str, str, str]:
    """渲染待确认卡片，返回 ``(html, css, summary)``。"""
    stage = html.escape(str(intent.request.stage), quote=True)
    times = int(intent.request.times)
    medicine = int(intent.request.medicine)
    ttl_int = max(1, int(ttl_s))

    body_html = (
        '<div class="ak-card">'
        '<div class="ak-title">刷关确认（需玩家点确认）</div>'
        '<div class="ak-meta">'
        f"关卡：<strong>{stage}</strong> · 次数：<strong>{times}</strong> 把<br/>"
        f"理智药上限：<strong>{medicine}</strong> 个 · 源石 0 · 仅 ADB"
        "</div>"
        f'<div class="ak-note">{ttl_int} 秒内有效、只能点一次。</div>'
        '<div class="ak-actions">'
        '<button class="ak-btn ak-btn-ok" data-neko-action="approve">确认开始刷关</button>'
        '<button class="ak-btn ak-btn-no" data-neko-action="reject">取消</button>'
        "</div>"
        "</div>"
    )
    summary = (
        f"刷关确认：{intent.request.stage} × {times} 把，"
        f"理智药最多 {medicine} 个（需玩家点确认）"
    )
    return body_html, _CARD_CSS, summary


def render_resolved_card(intent: FightIntent, headline: str) -> tuple[str, str]:
    """渲染已处理卡片（无按钮），返回 ``(html, summary)``。"""
    stage = html.escape(str(intent.request.stage), quote=True)
    times = int(intent.request.times)
    medicine = int(intent.request.medicine)
    safe_headline = html.escape(str(headline), quote=True)

    body_html = (
        '<div class="ak-card">'
        f'<div class="ak-title">{safe_headline}</div>'
        '<div class="ak-meta">'
        f"关卡：{stage} · 次数：{times} 把 · 理智药上限：{medicine} 个 · 源石 0"
        "</div>"
        "</div>"
    )
    summary = f"刷关申请（{intent.request.stage} × {times} 把）：{headline}"
    return body_html, summary


def award_card_actions(intent_id: str) -> dict[str, Any]:
    """返回领奖确认卡片的按钮动作映射（仅 ``approve`` / ``reject`` 两项）。"""
    return {
        "approve": {
            "entry": "arknights_award_confirm",
            "args": {"intent_id": intent_id, "decision": "approve"},
        },
        "reject": {
            "entry": "arknights_award_confirm",
            "args": {"intent_id": intent_id, "decision": "reject"},
        },
    }


def _award_labels_text(intent: FightIntent) -> str:
    opts = tuple(getattr(intent.request, "options", ()) or ())
    labels = [AWARD_OPTION_LABELS[k] for k in AWARD_OPTION_ORDER if k in opts and k in AWARD_OPTION_LABELS]
    return "、".join(labels) if labels else AWARD_OPTION_LABELS["award"]


def render_award_confirm_card(intent: FightIntent, *, ttl_s: float) -> tuple[str, str, str]:
    """渲染待确认领奖卡片，返回 ``(html, css, summary)``。"""
    labels_raw = _award_labels_text(intent)
    labels_html = html.escape(labels_raw, quote=True)
    ttl_int = max(1, int(ttl_s))

    body_html = (
        '<div class="ak-card">'
        '<div class="ak-title">领奖确认（需玩家点确认）</div>'
        '<div class="ak-meta">'
        f"勾选项目：<strong>{labels_html}</strong><br/>"
        "不含限定池免费单抽（recruit 固定关闭） · 仅 ADB"
        "</div>"
        f'<div class="ak-note">{ttl_int} 秒内有效、只能点一次。</div>'
        '<div class="ak-actions">'
        '<button class="ak-btn ak-btn-ok" data-neko-action="approve">确认开始领奖</button>'
        '<button class="ak-btn ak-btn-no" data-neko-action="reject">取消</button>'
        "</div>"
        "</div>"
    )
    summary = f"领奖确认：{labels_raw}（不含免费单抽，需玩家点确认）"
    return body_html, _CARD_CSS, summary


def render_award_resolved_card(intent: FightIntent, headline: str) -> tuple[str, str]:
    """渲染已处理领奖卡片（无按钮），返回 ``(html, summary)``。"""
    labels_raw = _award_labels_text(intent)
    labels_html = html.escape(labels_raw, quote=True)
    safe_headline = html.escape(str(headline), quote=True)

    body_html = (
        '<div class="ak-card">'
        f'<div class="ak-title">{safe_headline}</div>'
        '<div class="ak-meta">'
        f"勾选项目：{labels_html} · 仅 ADB"
        "</div>"
        "</div>"
    )
    summary = f"领奖申请（{labels_raw}）：{headline}"
    return body_html, summary
