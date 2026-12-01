import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bar, BarChart, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { fmtNum, fmtPct, fmtRub, IndexConstituents, IndexPage } from "../api";
import { Badge, Btn, Card, Stat, Table, Td, Ticker, tooltipStyle, useSort } from "../ui";
import { useLayout } from "../Layout";

export default function Index() {
  const { accountId } = useLayout();
  const qc = useQueryClient();
  const [minWeight, setMinWeight] = useState(0.5);
  const { data: ix } = useQuery<IndexPage>({
    queryKey: ["index", accountId],
    queryFn: () =>
      fetch(`/api/index${accountId ? `?account_id=${accountId}` : ""}`).then((r) => r.json()),
  });
  const { data: cons } = useQuery<IndexConstituents>({
    queryKey: ["index-constituents", minWeight, accountId],
    queryFn: () => fetch("/api/index/constituents?" + new URLSearchParams({
      min_weight: String(minWeight),
      ...(accountId ? { account_id: String(accountId) } : {}),
    })).then((r) => r.json()),
  });
  const toggle = useMutation({
    mutationFn: ({ ticker, excluded }: { ticker: string; excluded: boolean }) =>
      excluded
        ? fetch(`/api/optimize/exclusions/${ticker}`, { method: "DELETE" })
        : fetch("/api/optimize/exclusions", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ ticker }),
          }),
    onSuccess: () => {
      for (const key of [["index-constituents"], ["index"], ["optimize-buy"]])
        qc.invalidateQueries({ queryKey: key });
    },
  });
  const consRows = useSort(cons?.rows ?? [], {
    ticker: (r) => r.ticker, weight: (r) => r.weight_pct,
    target: (r) => r.weight_target ?? -1, actual: (r) => r.weight_actual,
    value: (r) => r.value_rub, qty: (r) => r.qty,
  });
  const driftRows = useSort(ix?.rows ?? [], {
    ticker: (r) => r.ticker, target: (r) => r.weight_target,
    actual: (r) => r.weight_actual, abs: (r) => r.abs_diff,
    rel: (r) => r.rel_diff ?? Number.POSITIVE_INFINITY,
    value: (r) => r.value_rub, targetValue: (r) => r.target_value_rub,
  });
  if (!ix || ix.error) {
    return <Card>Нет весов индекса. Запустите <code className="text-ink/80">python -m app sync-index</code></Card>;
  }
  const chart = ix.rows.slice(0, 20).map((r) => ({
    ticker: r.ticker,
    Цель: +(r.weight_target * 100).toFixed(2),
    Факт: +(r.weight_actual * 100).toFixed(2),
  }));

  return (
    <div className="space-y-3">
      <Card>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <Stat label="Дата весов" value={ix.date ?? "—"} />
          <Stat label="Покрытие индекса" value={fmtPct(ix.coverage)} hint="доля весов IMOEX, которые у вас есть" />
          <Stat label="Стоимость плана (покупки)"
            value={fmtRub((ix.plan?.buys ?? []).reduce((s, a) => s + a.est_value_rub, 0))} />
          <Stat label="Комиссии плана" value={fmtRub(ix.plan?.total_fees_rub ?? 0)} />
        </div>
      </Card>

      {ix.risk?.available && (
        <Card title="Риск относительно индекса"
          age="по дневным доходностям портфеля и IMOEX (последние снапшоты)">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Tracking error" value={`${ix.risk.tracking_error_pct}% годовых`}
              hint="насколько сильно портфель отклоняется от индекса" />
            <Stat label="Бета к IMOEX" value={ix.risk.beta?.toFixed(2) ?? "—"}
              hint="1.0 = двигается как индекс; <1 — консервативнее (кэш снижает)" />
            <Stat label="Корреляция с индексом" value={ix.risk.correlation?.toFixed(2) ?? "—"} />
            <Stat label="Наблюдений" value={String(ix.risk.observations ?? 0)} />
          </div>
        </Card>
      )}

      {cons && !cons.error && (
        <Card title="Состав IMOEX"
          age={`${cons.count} бумаг · веса от ${cons.date} · сумма весов ${cons.index_weight_sum}%`}>
          <div className="mb-3 flex flex-wrap items-center gap-2 text-xs text-dim">
            <label className="flex items-center gap-2">
              порог отсечения, %
              <input type="number" min={0} max={100} step={0.1} value={minWeight}
                onChange={(e) => setMinWeight(Math.max(0, Number(e.target.value) || 0))}
                className="w-24 rounded-[5px] border border-line-2 bg-panel-2 px-2 py-1
                           font-mono text-sm text-ink" />
            </label>
            <span className="ml-auto">
              легче порога или исключены вручную — в подбор докупок не попадают
            </span>
          </div>
          <Table
            head={[{ label: "Тикер", key: "ticker" }, { label: "Вес индекса", key: "weight" },
              { label: "Цель", key: "target" }, { label: "В портфеле", key: "actual" },
              { label: "Стоимость", key: "value" }, "Статус", ""]}
            sort={consRows.sort} onSort={consRows.onSort}>
            {consRows.sorted.map((r) => (
              <tr key={r.ticker} className={r.excluded ? "opacity-50" : ""}>
                <Td className="font-medium"><Ticker t={r.ticker} /></Td>
                <Td className="text-right">{r.weight_pct.toFixed(2)}%</Td>
                <Td className="text-right">
                  {r.weight_target === null ? "—" : (r.weight_target * 100).toFixed(2) + "%"}
                </Td>
                <Td className="text-right">
                  {r.qty > 0 ? `${fmtPct(r.weight_actual, 2)} · ${fmtNum(r.qty, 0)} шт` : "—"}
                </Td>
                <Td className="text-right">{r.value_rub > 0 ? fmtRub(r.value_rub) : "—"}</Td>
                <Td>
                  {r.excluded ? <Badge tone="warn">исключён вручную</Badge>
                    : r.below_threshold ? <Badge>ниже порога</Badge>
                    : !r.in_catalog ? <Badge tone="bad">нет в каталоге</Badge>
                    : r.weight_target === null ? <Badge>вне цели</Badge>
                    : <span className="text-dim">в подборе</span>}
                </Td>
                <Td>
                  <Btn onClick={() => toggle.mutate({ ticker: r.ticker, excluded: r.excluded })}>
                    {r.excluded ? "вернуть" : "исключить"}
                  </Btn>
                </Td>
              </tr>
            ))}
          </Table>
        </Card>
      )}

      <Card title="Целевые веса IMOEX (обрезаны по покрытию) против фактических, %">
        <div className="h-80">
          <ResponsiveContainer>
            <BarChart data={chart}>
              <XAxis dataKey="ticker" stroke="#7d8b99" fontSize={11} />
              <YAxis stroke="#7d8b99" fontSize={11} unit="%" />
              <Tooltip {...tooltipStyle} />
              <Legend />
              <Bar dataKey="Цель" fill="#58a6ff" />
              <Bar dataKey="Факт" fill="#7d8b99" />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </Card>

      <Card title="Дрейф">
        <Table
          head={[{ label: "Тикер", key: "ticker" }, { label: "Цель %", key: "target" },
            { label: "Факт %", key: "actual" }, { label: "Δ %", key: "abs" },
            { label: "Δ отн.", key: "rel" }, { label: "Стоимость", key: "value" },
            { label: "Цель ₽", key: "targetValue" }]}
          sort={driftRows.sort} onSort={driftRows.onSort}>
          {driftRows.sorted.map((r) => (
            <tr key={r.ticker}>
              <Td className="font-medium"><Ticker t={r.ticker} /></Td>
              <Td className="text-right">{(r.weight_target * 100).toFixed(2)}</Td>
              <Td className="text-right">{(r.weight_actual * 100).toFixed(2)}</Td>
              <Td className="text-right">{(r.abs_diff * 100).toFixed(2)}</Td>
              <Td className="text-right">
                {r.rel_diff === null ? "вне индекса" : fmtPct(r.rel_diff, 0)}
              </Td>
              <Td className="text-right">{fmtRub(r.value_rub)}</Td>
              <Td className="text-right">{fmtRub(r.target_value_rub)}</Td>
            </tr>
          ))}
        </Table>
      </Card>

      {ix.plan && (
        <Card title="План ребалансировки: сначала докупка пополнениями, продажи только при дрейфе сверх порога (лотами)">
          <Table head={["Действие", "Тикер", "Лотов", "Кол-во", "Сумма", "Комиссия", "Причина"]}>
            {[...ix.plan.sells, ...ix.plan.buys].map((a, i) => (
              <tr key={i}>
                <Td className={a.side === "buy" ? "text-ok" : "text-bad"}>
                  {a.side === "buy" ? "покупка" : "продажа"}
                </Td>
                <Td className="font-medium">{a.ticker}</Td>
                <Td className="text-right">{a.lots}</Td>
                <Td className="text-right">{a.qty}</Td>
                <Td className="text-right">{fmtRub(a.est_value_rub)}</Td>
                <Td className="text-right">{fmtRub(a.est_fee_rub)}</Td>
                <Td className="text-dim">{a.reason}</Td>
              </tr>
            ))}
            {!ix.plan.buys.length && !ix.plan.sells.length && (
              <tr><Td>Портфель следует цели, действий не требуется</Td><Td /><Td /><Td /><Td /><Td /></tr>
            )}
          </Table>
          <div className="note">
            Остаток кэш после плана: {fmtRub(ix.plan.leftover_cash_rub)}
          </div>
        </Card>
      )}
    </div>
  );
}
