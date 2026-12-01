import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  BondRow, BondSearch, BondSearchRow, fmtNum, fmtPct, fmtRub,
} from "../api";
import { Badge, Btn, Card, Stat, Table, Td, Ticker, useDebounced, useSort } from "../ui";
import { useLayout } from "../Layout";

export default function Bonds() {
  const { accountId } = useLayout();
  const { data: bonds } = useQuery<BondRow[]>({
    queryKey: ["bonds", accountId],
    queryFn: () =>
      fetch(`/api/bonds${accountId ? `?account_id=${accountId}` : ""}`).then((r) => r.json()),
  });
  const rows = useSort(bonds ?? [], {
    ticker: (b) => b.ticker ?? b.figi, qty: (b) => b.qty,
    price: (b) => b.price_pct, nominal: (b) => b.nominal_rub, nkd: (b) => b.nkd,
    dirty: (b) => b.dirty_price, ytm: (b) => b.ytm ?? -1,
    ytm_at: (b) => b.ytm_after_tax ?? -1, dur: (b) => b.duration ?? -1,
    maturity: (b) => b.maturity ?? "9999", value: (b) => b.value_rub,
  });
  return (
    <>
      <Card title="Облигации: оценка = кол-во × текущий номинал × цена% / 100 + НКД">
        <Table
          head={[{ label: "Тикер", key: "ticker" }, { label: "Кол-во", key: "qty" },
            { label: "Цена %", key: "price" }, { label: "Номинал ₽", key: "nominal" },
            { label: "НКД", key: "nkd" }, { label: "Грязная", key: "dirty" },
            { label: "YTM", key: "ytm" }, { label: "YTM после налога", key: "ytm_at" },
            { label: "Дюрация", key: "dur" }, { label: "Погашение", key: "maturity" },
            { label: "Стоимость", key: "value" }]}
          sort={rows.sort} onSort={rows.onSort}>
          {rows.sorted.map((b) => (
            <tr key={b.instrument_id}>
              <Td className="font-medium"><Ticker t={b.ticker ?? b.figi} /></Td>
              <Td className="text-right">{b.qty}</Td>
              <Td className="text-right">{fmtNum(b.price_pct, 3)}</Td>
              <Td className="text-right">
                {fmtNum(b.nominal_rub, 0)}
                {b.face_currency ? <span className="text-dim"> {b.face_currency}</span> : null}
              </Td>
              <Td className="text-right">{fmtNum(b.nkd, 2)}</Td>
              <Td className="text-right">{fmtNum(b.dirty_price, 2)}</Td>
              <Td className="text-right">{fmtPct(b.ytm, 2)}</Td>
              <Td className="text-right">{fmtPct(b.ytm_after_tax, 2)}</Td>
              <Td className="text-right">{b.duration ? fmtNum(b.duration, 2) : "—"}</Td>
              <Td>{b.maturity ?? "—"}{b.offer_date ? ` (оферта ${b.offer_date})` : ""}</Td>
              <Td className="text-right">{fmtRub(b.value_rub)}</Td>
            </tr>
          ))}
          {!bonds?.length && (
            <tr><Td colSpan={11}>Облигаций в портфеле нет</Td></tr>
          )}
        </Table>
        <div className="note">
          Номинал и купоны «валютных» выпусков номинированы в валюте — пересчитаны
          в рубли по курсу на сегодня. НКД берём у брокера (GetAccruedInterests),
          где его нет — по расписанию купонов. YTM — по реальным выплатам и
          прогнозу; «после налога» — грубое приближение (13% на купоны) для
          скрининга. Погашенные выпуски из таблицы исчезают: остатки берутся из
          снимка счёта, а не по суммарным покупкам.
        </div>
      </Card>
      <BondSearchCard />
    </>
  );
}

const KIND_OPTS: [string, string][] = [
  ["any", "любые"], ["ofz", "ОФЗ"], ["corporate", "корпоративные"],
  ["replaced", "замещающие"], ["subordinated", "субординированные"],
];
const RATING_OPTS: [string, string][] = [
  ["", "любой"], ["AAA", "AAA и выше"], ["AA+", "AA+ и выше"],
  ["AA", "AA и выше"], ["AA-", "AA− и выше"], ["A+", "A+ и выше"],
  ["A", "A и выше"], ["BBB+", "BBB+ и выше"], ["BBB", "BBB и выше"],
];

function BondSearchCard() {
  const [kind, setKind] = useState("any");
  const [minRating, setMinRating] = useState("");
  const [floating, setFloating] = useState("no");
  const [maxYears, setMaxYears] = useState("");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState("rating");
  const [syncing, setSyncing] = useState(false);
  const qd = useDebounced(q, 500);
  const params = useMemo(() => {
    const p = new URLSearchParams({ kind, floating, perpetual: "no", sort });
    if (minRating) p.set("min_rating", minRating);
    if (maxYears) p.set("max_maturity_years", maxYears);
    if (qd.trim()) p.set("q", qd.trim());
    return p.toString();
  }, [kind, floating, minRating, maxYears, qd, sort]);
  const { data, refetch, isFetching } = useQuery<BondSearch>({
    queryKey: ["bond-search", params],
    queryFn: () => fetch(`/api/bonds/search?${params}`).then((r) => r.json()),
  });
  const sync = async () => {
    setSyncing(true);
    try {
      await fetch("/api/bonds/search?sync=true&limit=1", { method: "GET" });
      await refetch();
    } finally {
      setSyncing(false);
    }
  };
  const sel = "rounded border border-line-2 bg-panel-2 px-1.5 py-1 text-xs text-ink";
  return (
    <Card title="Поиск по рынку облигаций">
      <div className="mb-3 flex flex-wrap items-end gap-2 text-xs">
        <label className="flex flex-col gap-0.5 text-dim">
          тип
          <select className={sel} value={kind} onChange={(e) => setKind(e.target.value)}>
            {KIND_OPTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-0.5 text-dim">
          рейтинг
          <select className={sel} value={minRating}
                  onChange={(e) => setMinRating(e.target.value)}>
            {RATING_OPTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-0.5 text-dim">
          купон
          <select className={sel} value={floating}
                  onChange={(e) => setFloating(e.target.value)}>
            <option value="no">фиксированный</option>
            <option value="yes">плавающий</option>
            <option value="any">любой</option>
          </select>
        </label>
        <label className="flex flex-col gap-0.5 text-dim">
          до погашения, лет
          <input className={sel + " w-16"} value={maxYears} placeholder="∞"
                 onChange={(e) => setMaxYears(e.target.value.replace(/[^\d.]/g, ""))} />
        </label>
        <label className="flex flex-col gap-0.5 text-dim">
          поиск
          <input className={sel + " w-44"} value={q} placeholder="Газпром / ISIN"
                 onChange={(e) => setQ(e.target.value)} />
        </label>
        <label className="flex flex-col gap-0.5 text-dim">
          сортировка
          <select className={sel} value={sort} onChange={(e) => setSort(e.target.value)}>
            <option value="rating">рейтинг</option>
            <option value="maturity">погашение</option>
            <option value="size">размер выпуска</option>
            <option value="name">название</option>
          </select>
        </label>
        <Btn onClick={sync} disabled={syncing || isFetching}
             title="Обновить справочник из каталога брокера">
          {syncing ? "синхронизация…" : "обновить каталог"}
        </Btn>
      </div>
      {data && (data.rows.length > 0 || data.error) && (
        <div className="mb-2 flex flex-wrap gap-4">
          <Stat label="найдено" value={String(data.total)} />
          <Stat label="показано" value={String(data.rows.length)} />
        </div>
      )}
      <Table head={["Бумага", "Тип", "Рейтинг", "Погашение", "Купон/год",
        "Валюта", "Выпуск, млн"]}>
        {(data?.rows ?? []).map((b) => <BondSearchTRow key={b.figi} b={b} />)}
        {data && !data.rows.length && (
          <tr><Td colSpan={7}>
            {data.error ?? "Ничего не найдено под эти фильтры"}
          </Td></tr>
        )}
        {!data && <tr><Td colSpan={7}>Загрузка…</Td></tr>}
      </Table>
      <div className="note">
        Справочник — из каталога брокера (InstrumentsService/Bonds): 1600+ выпусков
        с рейтингами АКРА/Эксперт РА, флагом замещающих и плавающего купона.
        «Простые ААА» — рейтинг AAA, купон фиксированный, без погашения в
        бесконечность. «Замещающие» — выпуски в рублях, привязанные к валюте.
        Кнопка «обновить каталог» перезаливает справочник (~1 запрос).
      </div>
    </Card>
  );
}

function BondSearchTRow({ b }: { b: BondSearchRow }) {
  const kindLabel = { ofz: "ОФЗ", corporate: "корп.", replaced: "замещ." }[b.kind];
  const kindTone = b.kind === "ofz" ? "ok" : b.kind === "replaced" ? "warn" : "neutral";
  return (
    <tr>
      <Td className="font-medium">
        <Ticker t={b.ticker ?? b.figi} />
        <span className="ml-1.5 text-dim">{b.name}</span>
        {b.held ? <span className="ml-1.5 text-ok">●</span> : null}
      </Td>
      <Td><Badge tone={kindTone}>{kindLabel}</Badge>
        {b.subordinated ? <span className="ml-1 text-dim">·суборд.</span> : null}
        {b.qual_only ? <span className="ml-1 text-dim">·квал.</span> : null}
      </Td>
      <Td className="text-right">
        {b.rating ?? "—"}
        {b.rating_agency ? <span className="text-dim"> {b.rating_agency}</span> : null}
      </Td>
      <Td>{b.maturity ?? "бессрочная"}</Td>
      <Td className="text-right">
        {b.floating ? "плавающий" : (b.coupon_per_year ? `${b.coupon_per_year}×` : "—")}
      </Td>
      <Td>{b.currency}</Td>
      <Td className="text-right">
        {b.issue_size ? fmtNum(b.issue_size / 1e6, 0) : "—"}
      </Td>
    </tr>
  );
}
