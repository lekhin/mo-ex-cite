"""CLI: python -m app <command>

Commands:
  init-db        create tables (dev; prod path: alembic upgrade head)
  seed-demo      load synthetic demo history (offline development)
  sync-accounts  pull accounts from T-Invest
  sync-ops       pull operations (backfill on first run) + recalc
  sync-catalog   refresh instrument info + coupons/dividends calendar
  snapshot       take today's portfolio snapshot
  sync-index     pull IMOEX weights (MOEX ISS)
  sync-fx        pull CBR rates for today
  recalc         rebuild lots/matches/events from operations
  show-portfolio print current portfolio (offline from DB)
  tax-summary    print tax summary for a year
  serve          run uvicorn (API + built frontend)
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from decimal import Decimal

from app.config import get_settings


def _client_or_exit():
    st = get_settings()
    if not st.readonly_token:
        print("READONLY_TOKEN is not set (.env). Use 'seed-demo' for offline mode.")
        sys.exit(2)
    from app.providers.tinvest import TInvestRest
    return TInvestRest(st.readonly_token)


def cmd_init_db(_args):
    from app.db import init_db
    init_db()
    print("db ready:", get_settings().db_path)


def cmd_seed_demo(args):
    from app.db import SessionLocal, init_db
    from app.sync.demo import seed
    init_db()
    with SessionLocal() as s:
        stats = seed(s, force=args.force)
    print("demo seeded:", stats)


def cmd_sync_accounts(_args):
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    client = _client_or_exit()
    init_db()
    with SessionLocal() as s:
        user = jobs.ensure_user(s)
        accs = jobs.sync_accounts(s, client, user)
    for a in accs:
        print(f"account {a.ext_id}: {a.name} [{a.kind}/{a.status}]")
    client.close()


def cmd_sync_ops(_args):
    global _client_state
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    _client_state = _client_or_exit()
    init_db()
    with SessionLocal() as s:
        user = jobs.ensure_user(s)
        accs = jobs.sync_accounts(s, _client_state, user)
        for a in accs:
            if a.status != "opened":
                continue
            n = jobs.sync_operations(s, _client_state, a)
            print(f"account {a.ext_id}: +{n} operations")
        stats = jobs.recalc(s)
        print("recalc:", stats)
    _client_state.close()


def cmd_sync_catalog(_args):
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    client = _client_or_exit()
    init_db()
    with SessionLocal() as s:
        n = jobs.refresh_instrument_info(s, client)
        print("instrument info refreshed:", n)
        n = jobs.sync_bond_details(s)
        print("bond params from ISS:", n)
        n = jobs.sync_bond_aci(s, client)
        print("bond НКД/купоны from T-API:", n)
        n = jobs.sync_index_instruments(s, client)
        print("index constituents added:", n)
        n = jobs.sync_events_calendar(s, client)
    print("calendar events:", n)
    client.close()


def cmd_snapshot(_args):
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    client = _client_or_exit()
    init_db()
    with SessionLocal() as s:
        user = jobs.ensure_user(s)
        accs = jobs.sync_accounts(s, client, user)
        for a in accs:
            if a.status == "opened":
                made = jobs.snapshot_portfolio(s, client, a)
                print("account", a.ext_id, "snapshot:", "ok" if made else "exists")
    client.close()


def cmd_sync_index(args):
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    init_db()
    since = args.since and dt.date.fromisoformat(args.since) or \
        dt.date.today() - dt.timedelta(days=30)
    with SessionLocal() as s:
        n = jobs.sync_index_weights(s, since, index=args.index)
    print("index weight rows:", n)


def cmd_sync_fx(_args):
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    init_db()
    with SessionLocal() as s:
        rates = jobs.sync_fx(s)
    print("fx:", {k: str(v) for k, v in rates.items()})


def cmd_sync_benchmark(args):
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    init_db()
    since = args.since and dt.date.fromisoformat(args.since) or \
        dt.date.today() - dt.timedelta(days=365 * 3)
    with SessionLocal() as s:
        n = jobs.sync_benchmark(s, since)
    print("benchmark rows:", n)


def cmd_sync_bonds(_args):
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    client = _client_or_exit()
    init_db()
    with SessionLocal() as s:
        stats = jobs.sync_bond_catalog(s, client)
    print("bond catalog:", stats)
    client.close()


def cmd_recalc(_args):
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    init_db()
    with SessionLocal() as s:
        print("recalc:", jobs.recalc(s))

def cmd_show_portfolio(_args):
    from app import service
    from app.db import SessionLocal, init_db
    init_db()
    with SessionLocal() as s:
        ov = service.overview(s)
    print(f"total: {ov['total_rub']:,.2f} ₽   cash: {ov['cash_rub']:,.2f} ₽")
    for p in ov["positions"]:
        print(f"{(p['ticker'] or p['figi']):>8} {p['qty']:>10.2f} "
              f"{p['value_rub']:>14,.2f} ₽  unreal {p['unrealized_rub']:>12,.2f} ₽")
    if ov["xirr"] is not None:
        print(f"XIRR: {ov['xirr']:.1%}   TWR: {ov['twr'] and format(ov['twr'], '.1%')}")


def cmd_tax_summary(args):
    from app import service
    from app.db import SessionLocal, init_db
    init_db()
    year = args.year or dt.date.today().year
    with SessionLocal() as s:
        t = service.tax_summary(s, year)
    print(f"--- НДФЛ за {year} год ---")
    for a in t["accounts"]:
        print(f"[{a['kind']}] {a['name']}: база "
              f"{ {k: round(v, 2) for k, v in a['bases'].items()} }, "
              f"дивиденды {a['dividends']:,.2f} RUB, налог {a['total_tax']:,.2f} RUB")
    print(f"ИТОГО налог к уплате: {t['total_tax']:,.2f} RUB")


def cmd_sync_prices(args):
    from app.db import SessionLocal, init_db
    from app.sync import jobs
    client = _client_or_exit()
    init_db()
    with SessionLocal() as s:
        n = jobs.sync_prices(s, client, backfill_days=args.backfill)
    print("price rows:", n)
    client.close()


def cmd_export_tax(args):

    from app import service
    from app.db import SessionLocal, init_db
    init_db()
    year = args.year or dt.date.today().year
    with SessionLocal() as s:
        df = service.export_tax_declaration(s, year)
    out = args.out or f"ndfl_{year}.csv"
    df.to_csv(out, index=False, sep=";", encoding="utf-8-sig")
    print(f"exported {len(df)} rows -> {out}")


def cmd_add_loss(args):
    from app.core.models import LossCarryforward
    from app.db import SessionLocal, init_db
    from app.sync.jobs import ensure_user
    init_db()
    with SessionLocal() as s:
        user = ensure_user(s)
        s.add(LossCarryforward(user_id=user.id, year=args.year,
                               base_kind=args.base, amount_left=args.amount,
                               expires_year=args.year + 10))
        s.commit()
    print(f"loss {args.amount} RUB ({args.base}) for {args.year} added "
          f"(usable until {args.year + 10}, only via 3-НДФЛ)")


def cmd_losses(_args):
    from app.core.models import LossCarryforward
    from app.db import SessionLocal, init_db
    init_db()
    with SessionLocal() as s:
        for l in s.query(LossCarryforward).order_by(LossCarryforward.year):
            print(f"{l.year} [{l.base_kind}] осталось {l.amount_left} RUB, "
                  f"до {l.expires_year} включительно")


def cmd_notify(args):
    from app.bot import notify
    msgs = notify(dry=args.dry)
    for msg in msgs:
        print(msg)
    print(("dry: " if args.dry else "sent: ") + f"{len(msgs)} сообщений")


def cmd_optimize_buy(args):
    from app import service
    from app.db import SessionLocal, init_db
    init_db()
    with SessionLocal() as s:
        plan = service.buy_plan(s, amount_rub=args.amount,
                                min_weight_pct=args.min_weight,
                                account_id=args.account_id)
    if plan.get("error"):
        print("нет весов индекса — запустите 'sync-index'")
        return
    print(f"Докупка на {plan['amount_rub']:,.0f} ₽ (веса IMOEX от {plan['weights_date']})")
    for o in plan["orders"]:
        print(f"{o['ticker']:>8} {o['qty']:>8.0f} шт @ {o['price_rub']:>9,.2f} = "
              f"{o['value_rub']:>12,.2f} ₽  вес {o['weight_before']:>6.2%} -> "
              f"{o['weight_after']:>6.2%} (цель {o['weight_target']:>6.2%})")
    print(f"итого {plan['spent_rub']:,.2f} ₽, комиссии {plan['fees_rub']:,.2f} ₽, "
          f"остаток кэша {plan['leftover_cash_rub']:,.2f} ₽")
    print(f"похожесть на индекс: {plan['similarity_before']}% -> "
          f"{plan['similarity_after']}%; покрытие индекса: "
          f"{plan['coverage_before']}% -> {plan['coverage_after']}%")
    print(f"порог веса: {plan['min_weight_pct']}%"
          + (", исключены вручную: "
             + ", ".join(e["ticker"] for e in plan["excluded"])
             if plan["excluded"] else ""))
    if plan["below_threshold"]:
        print("ниже порога (не предлагаются): "
              + ", ".join(u["ticker"] for u in plan["below_threshold"]))
    if plan["unknown"]:
        print("не найдены в базе: " + ", ".join(u["ticker"] for u in plan["unknown"]))


def cmd_exclude(args):
    from app import service
    from app.db import SessionLocal, init_db
    init_db()
    with SessionLocal() as s:
        if args.add:
            print("исключён из подбора: "
                  + service.add_exclusion(s, args.add, args.note)["ticker"])
        elif args.remove:
            print("возвращён в подбор: "
                  + service.remove_exclusion(s, args.remove)["ticker"])
        rows = service.list_exclusions(s)
    if not rows:
        print("список исключений пуст")
    for e in rows:
        print(f"{e['ticker']:>8}  {e['note'] or ''}")


def cmd_optimize_losses(args):
    from app import service
    from app.db import SessionLocal, init_db
    init_db()
    with SessionLocal() as s:
        plan = service.loss_plan(s, target_rub=args.amount, account_id=args.account_id)
    print(f"Фиксация убытков {plan['year']}: реализованная прибыль ОРЦБ "
          f"{plan['market_base']:,.0f} ₽ -> {plan['market_base'] - plan['total_loss_rub']:,.0f} ₽")
    for o in plan["orders"]:
        flag = " ЛДВ-риск" if o["ldv_risk"] else ""
        print(f"{(o['ticker'] or '?'):>8} {o['qty']:>8.0f} шт @ {o['price_rub']:>9,.2f} = "
              f"{o['proceeds_rub']:>12,.2f} ₽  убыток {o['loss_rub']:>11,.2f} ₽  "
              f"экономия {o['tax_saving_rub']:>9,.2f} ₽{flag}")
    print(f"всего: убыток {plan['total_loss_rub']:,.2f} ₽, "
          f"налог {plan['tax_before_rub']:,.2f} -> {plan['tax_after_rub']:,.2f} ₽, "
          f"перенос {plan['carry_forward_rub']:,.2f} ₽")
    for n in plan["notes"]:
        print("!", n)


def cmd_serve(args):
    import uvicorn
    st = get_settings()
    host = args.host or st.api_host
    port = args.port or st.api_port
    print(f"локально:  http://127.0.0.1:{port}", flush=True)
    if host == "0.0.0.0":
        import socket
        try:  # IP интерфейса, через который есть выход в сеть — он же для Wi-Fi
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            print(f"из сети:   http://{s.getsockname()[0]}:{port}  (телефон в тот же Wi-Fi)",
                  flush=True)
            s.close()
        except OSError:
            pass
    uvicorn.run("app.main:app", host=host, port=port, reload=args.reload)


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(prog="app")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db").set_defaults(fn=cmd_init_db)
    sp = sub.add_parser("seed-demo")
    sp.add_argument("--force", action="store_true")
    sp.set_defaults(fn=cmd_seed_demo)
    sub.add_parser("sync-accounts").set_defaults(fn=cmd_sync_accounts)
    sub.add_parser("sync-ops").set_defaults(fn=cmd_sync_ops)
    sub.add_parser("sync-catalog").set_defaults(fn=cmd_sync_catalog)
    spx = sub.add_parser("sync-prices")
    spx.add_argument("--backfill", type=int, help="days of daily candles to pull")
    spx.set_defaults(fn=cmd_sync_prices)
    sub.add_parser("snapshot").set_defaults(fn=cmd_snapshot)
    si = sub.add_parser("sync-index")
    si.add_argument("--since", help="YYYY-MM-DD")
    si.add_argument("--index", default="IMOEX")
    si.set_defaults(fn=cmd_sync_index)
    sub.add_parser("sync-fx").set_defaults(fn=cmd_sync_fx)
    sub.add_parser("sync-bonds").set_defaults(fn=cmd_sync_bonds)
    sb = sub.add_parser("sync-benchmark")
    sb.add_argument("--since", help="YYYY-MM-DD")
    sb.set_defaults(fn=cmd_sync_benchmark)
    sub.add_parser("recalc").set_defaults(fn=cmd_recalc)
    nt = sub.add_parser("notify")
    nt.add_argument("--dry", action="store_true")
    nt.set_defaults(fn=cmd_notify)
    sub.add_parser("show-portfolio").set_defaults(fn=cmd_show_portfolio)
    tt = sub.add_parser("tax-summary")
    tt.add_argument("--year", type=int)
    tt.set_defaults(fn=cmd_tax_summary)
    ex = sub.add_parser("export-tax")
    ex.add_argument("--year", type=int)
    ex.add_argument("--out", help="csv path (default ndfl_<year>.csv)")
    ex.set_defaults(fn=cmd_export_tax)
    al = sub.add_parser("add-loss")
    al.add_argument("--year", type=int, required=True)
    al.add_argument("--amount", type=Decimal, required=True)
    al.add_argument("--base", default="market", choices=["market", "non_market", "derivatives"])
    al.set_defaults(fn=cmd_add_loss)
    sub.add_parser("losses").set_defaults(fn=cmd_losses)
    ob = sub.add_parser("optimize-buy")
    ob.add_argument("--amount", type=float, help="sum to invest (default: free cash)")
    ob.add_argument("--min-weight", type=float,
                    help="мин. вес бумаги в индексе, % (по умолчанию из настроек)")
    ob.add_argument("--account-id", type=int)
    ob.set_defaults(fn=cmd_optimize_buy)
    xc = sub.add_parser("exclude",
                        help="тики, которые оптимизатор не предлагает к покупке")
    xc.add_argument("--add", metavar="TICKER")
    xc.add_argument("--remove", metavar="TICKER")
    xc.add_argument("--note", help="почему исключили (для списка)")
    xc.set_defaults(fn=cmd_exclude)
    ol = sub.add_parser("optimize-losses")
    ol.add_argument("--amount", type=float,
                    help="loss to lock (default: realized profit of the year)")
    ol.add_argument("--account-id", type=int)
    ol.set_defaults(fn=cmd_optimize_losses)
    sv = sub.add_parser("serve")
    sv.add_argument("--host")
    sv.add_argument("--port", type=int)
    sv.add_argument("--reload", action="store_true")
    sv.set_defaults(fn=cmd_serve)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
