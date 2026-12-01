import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Backtest, RiskPassport, StressPage, TradeRow, TradesPage,
  fmtNum, fmtPct, fmtRub,
} from "../api";
import {
  Badge, Btn, Card, Note, Stat, Table, Td, Ticker, pnlClass, useSort,
} from "../ui";
import { useLayout } from "../Layout";

const KIND_RU: Record<string, string> = {
  share: "акция", bond: "облигация", etf: "фонд", currency: "валюта", other: "прочее",
};

export default function Analytics() {
  const { accountId } = useLayout();
  const q = accountId ? `?account_id=${accountId}` : "";
  const { data: trades } = useQuery<TradesPage>({
    queryKey: ["analytics-trades", accountId],
    queryFn: () => fetch("/api/analytics/trades" + q).then((r) => r.json()),
  });
  const { data: risk } = useQuery<RiskPassport>({
    queryKey: ["analytics-risk", accountId],
    queryFn: () => fetch("/api/analytics/risk" + q).then((r) => r.json()),
  });
  const { data: stress } = useQuery<StressPage>({
    queryKey: ["analytics-stress", accountId],
    queryFn: () => fetch("/api/analytics/stress" + q).then((r) => r.json()),
  });

  const [onlyClosed, setOnlyClosed] = useState(false);
  const filtered = (trades?.rows ?? []).filter(
    (r) => !onlyClosed || r.closed_at != null);
  const rows = useSort(filtered, {
    ticker: (r) => r.ticker, earned: (r) => r.total_earned_rub,
    realized: (r) => r.realized_rub, income: (r) => r.income_rub,
    tax: (r) => r.est_tax_rub, unreal: (r) => r.unrealized_rub,
    invested: (r) => r.invested_rub, xirr: (r) => r.xirr_pct ?? -1e9,
    win: (r) => r.win_rate_pct, trades: (r) => r.trades,
  });

  return (
    <div className="space-y-4">
      {trades && (
        <Card title="Сколько заработала каждая бумага">
          <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Всего заработано (весь вклад)"
              value={fmtRub(trades.summary.total_earned_rub)}
              tone={trades.summary.total_earned_rub >= 0 ? "ok" : "bad"}
              hint="реализованное + купоны/дивиденды − налог + нереализованное" />
            <Stat label="Полезных / вредных"
              value={`${trades.summary.useful} / ${trades.summary.positions - trades.summary.useful}`}
              hint={`из ${trades.summary.positions} позиций (счёт×бумага)`} />
            <Stat label="Лучшая" value={trades.summary.best ?? "—"} tone="ok" />
            <Stat label="Худшая" value={trades.summary.worst ?? "—"} tone="bad" />
          </div>
          <div className="mb-2 flex items-center gap-2">
            <Btn onClick={() => setOnlyClosed((v) => !v)}
              className={onlyClosed ? "border-acc text-acc" : ""}>
              только закрытые
            </Btn>
            <span className="text-[11px] text-dim">
              XIRR — годовая доходность по потокам позиции (покупки, продажи,
              доходы); честно сравнивает короткие и длинные удержания.
            </span>
          </div>
          <Table
            head={[{ label: "Бумага", key: "ticker" },
              { label: "Всего заработок", key: "earned" },
              { label: "Реализовано", key: "realized" },
              { label: "Купоны/дивы", key: "income" },
              { label: "Налог (оценка)", key: "tax" },
              { label: "Нереализ.", key: "unreal" },
              { label: "Вложено", key: "invested" },
              { label: "XIRR", key: "xirr" },
              { label: "Win%", key: "win" },
              { label: "Сделок", key: "trades" },
              { label: "" }]}
            sort={rows.sort} onSort={rows.onSort}>
            {rows.sorted.map((r: TradeRow) => (
              <tr key={`${r.account_id}:${r.ticker}`}>
                <Td className="font-medium">
                  <Ticker t={r.ticker} />
                  <div className="text-[10px] text-dim">
                    {KIND_RU[r.kind] ?? r.kind}
                    {r.closed_at ? ` · закрыта ${r.closed_at}` : r.opened_at ? " · открыта" : ""}
                  </div>
                </Td>
                <Td className={"text-right font-semibold " + pnlClass(r.total_earned_rub)}>
                  {fmtRub(r.total_earned_rub)}
                </Td>
                <Td className={"text-right " + pnlClass(r.realized_rub)}>{fmtRub(r.realized_rub)}</Td>
                <Td className="text-right">{fmtRub(r.income_rub)}</Td>
                <Td className="text-right text-dim">{fmtRub(r.est_tax_rub)}</Td>
                <Td className={"text-right " + pnlClass(r.unrealized_rub)}>{fmtRub(r.unrealized_rub)}</Td>
                <Td className="text-right text-dim">{fmtRub(r.invested_rub)}</Td>
                <Td className={"text-right " + (r.xirr_pct != null ? pnlClass(r.xirr_pct) : "text-dim")}>
                  {r.xirr_pct != null ? fmtNum(r.xirr_pct, 1) + "%" : "—"}
                </Td>
                <Td className="text-right">{fmtNum(r.win_rate_pct, 0)}%</Td>
                <Td className="text-right">{r.trades}</Td>
                <Td>
                  <Badge tone={r.status === "useful" ? "ok" : "bad"}>
                    {r.status === "useful" ? "польза" : "вред"}
                  </Badge>
                </Td>
              </tr>
            ))}
            {!rows.sorted.length && <tr><Td>Нет закрытых сделок</Td><Td /><Td /><Td /><Td /><Td /><Td /><Td /><Td /><Td /><Td /></tr>}
          </Table>
          <Note>{trades.summary.note}</Note>
        </Card>
      )}

      {risk && (
        <Card title="Риск-паспорт"
          age={risk.series.available ? `${risk.series.observations} дневных снапшотов` : "ряд появится, когда накопится ≥30 дневных снапшотов"}>
          {risk.series.available ? (
            <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-4">
              <Stat label="Волатильность (год.)" value={fmtNum(risk.series.volatility_pct ?? 0, 1) + "%"} />
              <Stat label="Max drawdown" value={`−${fmtNum(risk.series.max_drawdown_pct ?? 0, 1)}%`} tone="warn" />
              <Stat label="Sharpe" value={risk.series.sharpe != null ? String(risk.series.sharpe) : "—"}
                hint={`безрисковая ставка ${risk.series.rf_pct}%`} />
              <Stat label="Бета к IMOEX" value={risk.series.beta != null ? String(risk.series.beta) : "—"} />
            </div>
          ) : (
            <div className="mb-3 text-[13px] text-dim">
              Метрики ряда (волатильность, drawdown, Sharpe, бета) появятся,
              когда планировщик накопит ≥30 дневных снимков портфеля. Структура
              ниже считается по текущим позициям уже сейчас.
            </div>
          )}
          <div className="grid gap-4 md:grid-cols-2">
            <ShareBar title="По классам активов" map={risk.classes}
              label={(k) => KIND_RU[k] ?? k} />
            <ShareBar title="По валюте актива" map={risk.currencies} label={(k) => k} />
          </div>
          <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Кэш" value={fmtRub(risk.cash_rub)}
              hint={`${fmtNum(risk.cash_pct, 1)}% портфеля`} />
            <Stat label="Концентрация HHI" value={`${fmtNum(risk.hhi_pct, 1)}%`}
              hint="сумма квадратов весов; >10% — высокая" tone={risk.hhi_pct > 10 ? "warn" : undefined} />
            <Stat label="Топ-1" value={risk.top10[0] ? `${risk.top10[0].ticker} ${fmtNum(risk.top10[0].weight_pct, 1)}%` : "—"} />
            <Stat label="Бумаг" value={String(Object.keys(risk.classes).length ? risk.top10.length : 0)}
              hint="в топ-10" />
          </div>
          {risk.top10.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {risk.top10.map((t) => (
                <span key={t.ticker} className="rounded-full border border-line-2 px-2 py-0.5 text-[11px]">
                  <Ticker t={t.ticker} /> <span className="text-dim">{fmtNum(t.weight_pct, 1)}%</span>
                </span>
              ))}
            </div>
          )}
        </Card>
      )}

      {stress && (
        <Card title="Стресс-тесты"
          age="текущие позиции по ценам кризисных дат — без продаж и докупок">
          <div className="grid gap-3 md:grid-cols-3">
            {stress.rows.map((s) => (
              <div key={s.date} className="rounded-lg border border-line bg-panel-2 p-3">
                <div className="mb-1 text-[13px] font-semibold">{s.label}</div>
                {s.available ? (
                  <>
                    <div className={"font-mono text-lg font-semibold " + pnlClass(s.change_rub ?? 0)}>
                      {fmtPct((s.change_pct ?? 0) / 100, 1)}
                    </div>
                    <div className="text-[11px] text-dim">
                      {fmtRub(s.value_then_rub ?? 0)} вместо {fmtRub(s.value_now_rub ?? 0)}
                    </div>
                    {s.bench_change_pct != null && (
                      <div className="mt-1 text-[11px] text-dim">
                        IMOEX в тот день: {fmtNum(s.bench_change_pct, 1)}%
                        {" · "}покрытие оценкой {fmtNum(s.coverage_pct, 0)}%
                      </div>
                    )}
                    {s.worst && s.worst.length > 0 && (
                      <div className="mt-2 border-t border-line pt-1.5 text-[11px]">
                        сильнее всего: {s.worst.slice(0, 3).map((w) => (
                          <span key={w.ticker} className={pnlClass(w.change_rub)}>
                            {w.ticker} {fmtNum(w.change_rub / 1000, 0)}к{" "}
                          </span>
                        ))}
                      </div>
                    )}
                  </>
                ) : (
                  <div className="text-[12px] text-dim">{s.reason}</div>
                )}
              </div>
            ))}
          </div>
          <Note>
            «А что если бы я держал этот набор бумаг в кризис»: стоимости
            пересчитаны отношением цены того дня к текущей (для валютных и
            облигаций курс и номинал учтены автоматически). Покрытие {"<"}100% —
            часть бумаг не торговалась в ту дату.
          </Note>
        </Card>
      )}
      <BacktestCard accountId={accountId} />
    </div>
  );
}

const BT_DATES: [string, string][] = [
  ["2022-02-24", "фев-2022"],
  ["2020-03-18", "ковид-март 2020"],
  ["2024-05-17", "май-2024 (дивидендная яма)"],
];

function BacktestCard({ accountId }: { accountId: number | null }) {
  const [date, setDate] = useState("2022-02-24");
  const [preset, setPreset] = useState("all_weather");
  const q = new URLSearchParams({ date, preset });
  if (accountId) q.set("account_id", String(accountId));
  const { data } = useQuery<Backtest>({
    queryKey: ["analytics-backtest", date, preset, accountId],
    queryFn: () => fetch(`/api/analytics/backtest?${q}`).then((r) => r.json()),
  });
  return (
    <Card title="Кризисный бэктест: «что было бы, если…»"
      age="тот же капитал в кризисную дату — факт против плана по весам">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {BT_DATES.map(([d, label]) => (
          <Btn key={d} onClick={() => setDate(d)}
            className={date === d ? "border-acc" : ""}>{label}</Btn>
        ))}
        <label className="ml-2 flex items-center gap-2 text-xs text-dim">
          план
          <select value={preset} onChange={(e) => setPreset(e.target.value)}
            className="rounded-[5px] border border-line-2 bg-panel-2 px-2 py-1
                       text-sm text-ink">
            <option value="all_weather">Всепогодный (Далио)</option>
            <option value="__index">IMOEX (весь индекс)</option>
          </select>
        </label>
      </div>
      {data && !data.available && <Note>{data.reason}</Note>}
      {data?.available && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Капитал на дату" value={fmtRub(data.capital_then_rub ?? 0)}
              hint={data.date} />
            <Stat label="Факт сейчас"
              value={`${fmtRub(data.actual_now_rub ?? 0)} (${fmtPct((data.actual_change_pct ?? 0) / 100)})`}
              tone={(data.actual_change_pct ?? 0) >= 0 ? "ok" : "bad"}
              hint={`макс. просадка ${fmtNum(data.actual_max_drawdown_pct ?? 0, 1)}%`} />
            <Stat label={`План: ${data.title}`}
              value={`${fmtRub(data.whatif_now_rub ?? 0)} (${fmtPct((data.whatif_change_pct ?? 0) / 100)})`}
              tone={(data.whatif_change_pct ?? 0) >= 0 ? "ok" : "bad"}
              hint={`макс. просадка ${fmtNum(data.whatif_max_drawdown_pct ?? 0, 1)}%`} />
            <Stat label="Разница"
              value={fmtRub((data.whatif_now_rub ?? 0) - (data.actual_now_rub ?? 0))}
              tone={(data.whatif_now_rub ?? 0) >= (data.actual_now_rub ?? 0) ? "ok" : "bad"}
              hint={`покрытие плана ${fmtNum(data.whatif_weight_pct ?? 0, 0)}%`} />
          </div>
          {(data.classes?.length ?? 0) > 0 && (
            <div className="mt-3">
              <div className="mb-1 text-xs text-dim">как вели себя классы плана с той даты</div>
              <Table head={["Класс", "Вес", "Прокси", "Изменение"]}>
                {data.classes!.map((c) => (
                  <tr key={c.label}>
                    <Td className="font-medium">{c.label}</Td>
                    <Td className="text-right">{fmtNum(c.weight_pct, 1)}%</Td>
                    <Td className="text-dim">{c.proxy ?? "—"}</Td>
                    <Td className={"text-right " + (c.available ? pnlClass(c.change_pct ?? 0) : "text-dim")}>
                      {c.available ? `${fmtNum(c.change_pct ?? 0, 1)}%` : "нет истории"}
                    </Td>
                  </tr>
                ))}
              </Table>
            </div>
          )}
          <div className="mt-2 grid gap-3 md:grid-cols-1">
            <BacktestChart series={data.series ?? []} />
          </div>
          {(data.best || data.worst) && (
            <div className="mt-1 flex gap-6 text-[11px] text-dim">
              {data.best && <span>лучшая бумага: <span className="text-ok">{data.best.ticker} {fmtNum(data.best.change_pct, 1)}%</span></span>}
              {data.worst && <span>худшая: <span className="text-bad">{data.worst.ticker} {fmtNum(data.worst.change_pct, 1)}%</span></span>}
            </div>
          )}
          <Note>
            «Факт» — те бумаги, что реально лежали в портфеле на эту дату
            (по текущим позициям и ценам той даты). «План» — тот же капитал,
            разложенный по весам пресета и купленный в ту дату, удержанный до
            сегодня. Это ответ на «как не так просесть»: видно, уменьшил бы
            пресет просадку и итог. Прокси классов: IMOEX (цена), ETF
            облигаций OBLG, ETF золота GOLD, горно-металлургия для сырья.
          </Note>
        </>
      )}
    </Card>
  );
}

function BacktestChart({ series }: { series: { date: string; actual_rub: number; whatif_rub: number | null }[] }) {
  if (!series.length) return null;
  const W = 720, H = 180, pad = 4;
  const vals = series.flatMap((p) => [p.actual_rub, p.whatif_rub ?? 0]);
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const sx = (i: number) => pad + (i / Math.max(series.length - 1, 1)) * (W - pad * 2);
  const sy = (v: number) => H - pad - ((v - lo) / Math.max(hi - lo, 1)) * (H - pad * 2);
  const path = (pick: (p: typeof series[0]) => number | null) =>
    series.map((p, i) => {
      const v = pick(p);
      return v == null ? null : `${sx(i)},${sy(v)}`;
    }).filter(Boolean).join(" ");
  return (
    <div className="mt-2">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" style={{ height: 180 }}>
        <polyline points={path((p) => p.actual_rub)} fill="none"
          stroke="#58a6ff" strokeWidth="1.6" />
        <polyline points={path((p) => p.whatif_rub)} fill="none"
          stroke="#3fb950" strokeWidth="1.6" strokeDasharray="4 3" />
      </svg>
      <div className="flex gap-4 text-[11px] text-dim">
        <span><span className="text-[#58a6ff]">━</span> факт</span>
        <span><span className="text-[#3fb950]">┅</span> план</span>
        <span className="ml-auto">{series[0]?.date} → {series[series.length - 1]?.date}</span>
      </div>
    </div>
  );
}

function ShareBar({ title, map, label }: {
  title: string; map: Record<string, number>; label: (k: string) => string;
}) {
  const total = Object.values(map).reduce((a, b) => a + b, 0) || 1;
  const entries = Object.entries(map).sort((a, b) => b[1] - a[1]);
  return (
    <div>
      <div className="mb-1.5 text-[11px] text-dim">{title}</div>
      <div className="flex h-3 overflow-hidden rounded-full border border-line">
        {entries.map(([k, v], i) => (
          <div key={k} style={{ width: `${(v / total) * 100}%` }}
            className={["bg-acc", "bg-ok", "bg-warn", "bg-dim", "bg-line-2"][i % 5]} />
        ))}
      </div>
      <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px]">
        {entries.map(([k, v]) => (
          <span key={k} className="text-dim">
            {label(k)} {fmtPct(v / total, 1)} · {fmtRub(v)}
          </span>
        ))}
      </div>
    </div>
  );
}
