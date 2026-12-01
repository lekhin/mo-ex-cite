"""APScheduler wiring: hourly ops sync, daily snapshot / fx / index weights."""
from __future__ import annotations

import datetime as dt
import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.config import get_settings
from app.db import SessionLocal

log = logging.getLogger("app.scheduler")
_scheduler: AsyncIOScheduler | None = None


def _with_client(fn):
    """Run fn(session, client) when a token exists; else skip."""
    def runner():
        st = get_settings()
        if not st.readonly_token:
            return  # offline mode: nothing to sync
        from app.providers.tinvest import TInvestRest
        client = TInvestRest(st.readonly_token)
        try:
            with SessionLocal() as session:
                fn(session, client)
        except Exception:
            log.exception("sync job failed: %s", fn.__name__)
        finally:
            client.close()
    return runner


def _ops_job(session, client):
    from app.sync import jobs
    user = jobs.ensure_user(session)
    accounts = jobs.sync_accounts(session, client, user)
    for acc in accounts:
        if acc.status != "opened":
            continue
        jobs.sync_operations(session, client, acc)
    jobs.recalc(session)


def _snapshot_job(session, client):
    from app.sync import jobs
    jobs.sync_prices(session, client)
    for acc in session.query(jobs.m.Account).filter_by(status="opened"):
        jobs.snapshot_portfolio(session, client, acc)


def _daily_market_job(session, client):
    from app.sync import jobs
    jobs.sync_fx(session)
    last = session.query(jobs.m.IndexWeight.date).order_by(
        jobs.m.IndexWeight.date.desc()).first()
    since = last[0] + dt.timedelta(days=1) if last else dt.date.today() - dt.timedelta(days=30)
    jobs.sync_index_weights(session, since)
    jobs.sync_benchmark(session, since)
    jobs.sync_bond_details(session)          # maturity/nominal для новых бондов
    jobs.sync_bond_catalog(session, client)  # справочник рынка облигаций (раз в сутки)
    jobs.sync_bond_aci(session, client)      # НКД и купоны держимых бумаг
    jobs.sync_events_calendar(session, client)  # купоны/дивиденды -> календарь
    jobs.recalc(session)


def _notify_job():
    st = get_settings()
    if not (st.bot_token and st.bot_chat_id):
        return
    try:
        from app.bot import notify
        notify()
    except Exception:
        log.exception("notify job failed")


def start_scheduler() -> AsyncIOScheduler | None:
    global _scheduler
    st = get_settings()
    if _scheduler:
        return _scheduler
    sched = AsyncIOScheduler(timezone=st.timezone)
    sched.add_job(_with_client(_ops_job),
                  IntervalTrigger(minutes=st.operations_interval_minutes),
                  id="ops", coalesce=True, max_instances=1)
    sched.add_job(_with_client(_snapshot_job),
                  CronTrigger(hour=st.snapshot_hour_msk, minute=st.snapshot_minute_msk),
                  id="snapshot", coalesce=True)
    sched.add_job(_with_client(_daily_market_job),
                  CronTrigger(hour=1, minute=30), id="market", coalesce=True)
    sched.add_job(_notify_job, CronTrigger(hour=10, minute=0), id="notify")
    sched.start()
    _scheduler = sched
    return sched


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
