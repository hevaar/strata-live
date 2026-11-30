from __future__ import annotations
import html
import logging
import os
from datetime import datetime, timezone, timedelta
import requests
from .db import Article

LOG = logging.getLogger("strata.alerts")


def telegram_send(text: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_ALERT_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text[:3900], "disable_web_page_preview": True},
            timeout=20,
        )
        response.raise_for_status()
        return bool(response.json().get("ok"))
    except Exception:
        LOG.exception("Telegram alert delivery failed")
        return False


def dispatch_pending_alerts(session) -> int:
    """Send priority-review notifications. The message explicitly says the claim is unverified."""
    if not os.getenv("TELEGRAM_BOT_TOKEN") or not os.getenv("TELEGRAM_ALERT_CHAT_ID"):
        return 0
    rows = (session.query(Article)
            .filter(Article.priority_review.is_(True), Article.alert_sent.is_(False),
                    Article.collected_at >= datetime.now(timezone.utc) - timedelta(hours=24))
            .order_by(Article.collected_at.asc()).limit(5).all())
    sent = 0
    for row in rows:
        link = row.url or "No direct source URL supplied"
        theatres = ", ".join(row.theatre_tags or []) or "Not classified"
        message = (
            "STRATA PRIORITY REVIEW — UNVERIFIED\n\n"
            f"{row.title}\n\n"
            f"Source: {row.source_name}\n"
            f"Collected: {row.collected_at.isoformat()}\n"
            f"Theatres: {theatres}\n"
            f"Review status: {row.review_status}\n\n"
            "This is a keyword-triggered review prompt, not confirmation of the event or an escalation assessment.\n"
            f"Source: {link}"
        )
        if telegram_send(message):
            row.alert_sent = True
            sent += 1
    if sent:
        session.commit()
    return sent
