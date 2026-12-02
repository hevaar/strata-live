from __future__ import annotations
import argparse
import logging
import os
import signal
import time
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta

from .config import load_config
from .db import SessionLocal, init_db, AppState, SourceHealth
from .collectors import (collect_gdelt, collect_rss, collect_web_pages, collect_x, collect_acled,
                         collect_firms, poll_telegram_updates, record_health)
from .alerts import dispatch_pending_alerts

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
LOG = logging.getLogger("strata.worker")
STOP = False
TELEGRAM_OFFSET = None


def stop_handler(signum, frame):
    global STOP
    STOP = True


@contextmanager
def session_scope():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def run_collection(label, fn, cfg):
    LOG.info("Starting %s collection", label)
    with session_scope() as session:
        try:
            added = fn(session, cfg, cfg.get("priority_terms", []))
            LOG.info("%s complete; %s new records", label, added)
            return added or 0
        except Exception as exc:
            session.rollback()
            LOG.exception("%s collection failed", label)
            record_health(session, label, False, f"{type(exc).__name__}: {exc}", 0)
            session.commit()
            return 0


def source_group_due(source_names: list[str], interval_seconds: int) -> bool:
    """Return True when any expected source has never succeeded or is overdue."""
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        for name in source_names:
            row = session.query(SourceHealth).filter(SourceHealth.source_name == name).one_or_none()
            if row is None or row.last_success is None:
                return True
            last = row.last_success
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            if (now - last).total_seconds() >= interval_seconds:
                return True
    return False


def select_rotating_theatre(theatres: list[dict], cursor: int) -> tuple[list[dict], int]:
    """Return one theatre and the next cursor; an empty list stays empty."""
    if not theatres:
        return [], 0
    index = int(cursor) % len(theatres)
    return [theatres[index]], (index + 1) % len(theatres)


def run_once(cfg: dict) -> None:
    """One scheduled collection cycle; suitable for GitHub Actions."""
    global TELEGRAM_OFFSET
    cycle_started = datetime.now(timezone.utc)
    init_db()
    cfg["priority_terms"] = cfg.get("priority_terms", [])

    # Persist both intake state and the GDELT rotation. One theatre query per
    # scheduled cycle reduces rate pressure; the six-theatre sweep takes ~90 min.
    with session_scope() as session:
        saved_offset = session.get(AppState, "telegram_update_offset")
        TELEGRAM_OFFSET = int(saved_offset.value) if saved_offset and saved_offset.value.isdigit() else None

        cursor_row = session.get(AppState, "gdelt_theatre_cursor")
        try:
            cursor = int(cursor_row.value) if cursor_row else 0
        except (TypeError, ValueError):
            cursor = 0
        cfg["gdelt_theatres"], next_cursor = select_rotating_theatre(cfg.get("theatres", []), cursor)
        if cursor_row is None:
            session.add(AppState(key="gdelt_theatre_cursor", value=str(next_cursor)))
        else:
            cursor_row.value = str(next_cursor)
            cursor_row.updated_at = datetime.now(timezone.utc)
        session.commit()

    run_collection("GDELT", collect_gdelt, cfg)
    run_collection("RSS", collect_rss, cfg)
    run_collection("Official webpages", collect_web_pages, cfg)

    # Optional providers exit without credentials; no placeholder secrets are required.
    if os.getenv("X_BEARER_TOKEN", "").strip():
        run_collection("X Recent Search", collect_x, cfg)

    acled_names = ["ACLED API · Global updates"]
    if os.getenv("ACLED_USERNAME", "").strip() and os.getenv("ACLED_PASSWORD", "").strip():
        interval = int(cfg["app"].get("acled_interval_seconds", 14400))
        if source_group_due(acled_names, interval):
            run_collection("ACLED", collect_acled, cfg)

    firms_key = os.getenv("FIRMS_MAP_KEY", "").strip()
    if firms_key:
        firms_names = [
            "NASA FIRMS · Middle East", "NASA FIRMS · United States",
            "NASA FIRMS · China and East Asia", "NASA FIRMS · Europe and western Russia",
            "NASA FIRMS · Iran, Israel and Turkey", "NASA FIRMS · Iraq and Kurdistan",
        ]
        interval = int(cfg["app"].get("firms_interval_seconds", 3600))
        if source_group_due(firms_names, interval):
            run_collection("NASA FIRMS", collect_firms, cfg)

    if os.getenv("TELEGRAM_BOT_TOKEN", "").strip() and os.getenv("TELEGRAM_INGEST_ENABLED", "false").lower() in {"1", "true", "yes", "on"}:
        with session_scope() as session:
            prior_offset = TELEGRAM_OFFSET
            _, TELEGRAM_OFFSET = poll_telegram_updates(session, cfg, cfg.get("priority_terms", []), TELEGRAM_OFFSET)
            if TELEGRAM_OFFSET is not None and TELEGRAM_OFFSET != prior_offset:
                state = session.get(AppState, "telegram_update_offset")
                if state is None:
                    session.add(AppState(key="telegram_update_offset", value=str(TELEGRAM_OFFSET)))
                else:
                    state.value = str(TELEGRAM_OFFSET)
                session.commit()

    with session_scope() as session:
        sent = dispatch_pending_alerts(session)
        if sent:
            LOG.info("Dispatched %s priority-review alerts", sent)

        # A green workflow must not conceal connector errors. Record and expose
        # all failures from this cycle, then fail the job after every source ran.
        failures = session.query(SourceHealth).filter(
            SourceHealth.last_attempt >= cycle_started,
            SourceHealth.ok.is_(False),
        ).all()

    LOG.info("Scheduled STRATA collection cycle complete")
    if failures:
        failure_summary = "; ".join(f"{row.source_name}: {row.message or 'failed'}" for row in failures)
        LOG.error("Connector failure(s) in this collection cycle: %s", failure_summary)
        raise RuntimeError(f"{len(failures)} connector(s) failed during this collection cycle. See Source health and job logs.")

def run_continuous(cfg: dict) -> None:
    """Long-running mode retained for optional self-hosted deployments."""
    global TELEGRAM_OFFSET
    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    cfg["priority_terms"] = cfg.get("priority_terms", [])
    init_db()
    with session_scope() as session:
        saved_offset = session.get(AppState, "telegram_update_offset")
        if saved_offset and saved_offset.value.isdigit():
            TELEGRAM_OFFSET = int(saved_offset.value)
    poll_main = int(cfg["app"].get("poll_interval_seconds", 900))
    poll_acled = int(cfg["app"].get("acled_interval_seconds", 14400))
    poll_firms = int(cfg["app"].get("firms_interval_seconds", 3600))
    poll_telegram = int(cfg["app"].get("telegram_poll_interval_seconds", 5))
    last = {"gdelt": 0.0, "rss": 0.0, "x": 0.0, "acled": 0.0, "firms": 0.0, "telegram": 0.0, "alerts": 0.0}
    LOG.info("STRATA continuous worker online")
    while not STOP:
        now = time.monotonic()
        if now - last["gdelt"] >= poll_main:
            run_collection("GDELT", collect_gdelt, cfg); last["gdelt"] = time.monotonic()
        if now - last["rss"] >= poll_main:
            run_collection("RSS", collect_rss, cfg); last["rss"] = time.monotonic()
        if now - last["x"] >= poll_main:
            run_collection("X Recent Search", collect_x, cfg); last["x"] = time.monotonic()
        if now - last["acled"] >= poll_acled:
            run_collection("ACLED", collect_acled, cfg); last["acled"] = time.monotonic()
        if now - last["firms"] >= poll_firms:
            run_collection("NASA FIRMS", collect_firms, cfg); last["firms"] = time.monotonic()
        if now - last["telegram"] >= poll_telegram:
            with session_scope() as session:
                prior_offset = TELEGRAM_OFFSET
                _, TELEGRAM_OFFSET = poll_telegram_updates(session, cfg, cfg.get("priority_terms", []), TELEGRAM_OFFSET)
                if TELEGRAM_OFFSET is not None and TELEGRAM_OFFSET != prior_offset:
                    state = session.get(AppState, "telegram_update_offset")
                    if state is None:
                        session.add(AppState(key="telegram_update_offset", value=str(TELEGRAM_OFFSET)))
                    else:
                        state.value = str(TELEGRAM_OFFSET)
                    session.commit()
            last["telegram"] = time.monotonic()
        if now - last["alerts"] >= 60:
            with session_scope() as session:
                sent = dispatch_pending_alerts(session)
                if sent:
                    LOG.info("Dispatched %s priority-review alerts", sent)
            last["alerts"] = time.monotonic()
        time.sleep(1)
    LOG.info("STRATA worker shutting down")


def main():
    parser = argparse.ArgumentParser(description="STRATA Live collection worker")
    parser.add_argument("--once", action="store_true", help="run one scheduled cycle and exit")
    args = parser.parse_args()
    cfg = load_config()
    if args.once:
        run_once(cfg)
    else:
        run_continuous(cfg)


if __name__ == "__main__":
    main()
