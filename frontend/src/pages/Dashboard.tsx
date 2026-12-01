import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Cell, Pie, PieChart, ResponsiveContainer, Tooltip, BarChart, Bar, XAxis, YAxis,
} from "recharts";
import { createChart, ColorType } from "lightweight-charts";
import { fmtPct, fmtRub, Overview, Position, SnapshotPoint } from "../api";
import {
  Card, CHART_COLORS, pnlClass, Stat, Table, Td, Ticker, tooltipStyle, useSort,
} from "../ui";
import { useLayout } from "../Layout";

const ACCT_KIND: Record<string, string> = {
  broker: "брокерский", iis: "ИИС", other: "ЦФА/иное",
};

function TotalChart({ points, benchmark }: {
  points: SnapshotPoint[]; benchmark?: SnapshotPoint[];
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current || points.length === 0) return;
    const chart = createChart(ref.current, {
      height: 280,
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: "#7d8b99",
      },
      grid: { vertLines: { color: "#1f2a36" }, horzLines: { color: "#1f2a36" } },
      timeScale: { borderColor: "#2a3846" },
      rightPriceScale: { borderColor: "#2a3846" },
    });
    const line = chart.addLineSeries({ color: "#58a6ff", lineWidth: 2 });
    line.setData(points.map((p) => ({
      time: p.date as never, value: p.total_rub,
    })));
    if (benchmark?.length) {
      const b = chart.addLineSeries({ color: "#7d8b99", lineWidth: 1 });
      b.setData(benchmark.map((p) => ({
        time: p.date as never, value: p.indexed_to_portfolio ?? p.total_rub,
      })));
    }
    chart.timeScale().fitContent();
    const ro = new ResizeObserver(() => chart.applyOptions({ width: ref.current!.clientWidth }));
    ro.observe(ref.current);
    return () => { ro.disconnect(); chart.remove(); };
  }, [points, benchmark]);
  return <div ref={ref} className="w-full" />;
}

export default function Dashboard() {
  const { accountId } = useLayout();
  const { data: ov } = useQuery<Overview>({
    queryKey: ["overview", accountId],
    queryFn: () =>
      fetch(`/api/portfolio/overview${accountId ? `?account_id=${accountId}` : ""}`)
        .then((r) => r.json()),
  });
  const { data: series } = useQuery<{ portfolio: SnapshotPoint[]; benchmark?: (SnapshotPoint & { indexed_to_portfolio: number })[] }>({
    queryKey: ["series", accountId],
    queryFn: () =>
      fetch(`/api/portfolio/series?with_benchmark=1${accountId ? `&account_id=${accountId}` : ""}`)
        .then((r) => r.json()),
  });
  const pos = useSort(ov?.positions ?? [], {
    ticker: (p) => p.ticker ?? p.figi, kind: (p) => p.kind, qty: (p) => p.qty,
    price: (p) => p.price, value: (p) => p.value_rub + p.nkd_rub,
    nkd: (p) => p.nkd_rub, pnl: (p) => p.unrealized_rub,
  });
  const accts = useSort(ov?.accounts ?? [], {
    name: (a) => a.name, sec: (a) => a.securities_rub, cash: (a) => a.cash_rub,
    total: (a) => a.total_rub,
  });
  if (!ov) return <div className="text-dim">Загрузка…</div>;

  const pieData = (alloc: Record<string, number>) =>
    Object.entries(alloc).map(([name, w]) => ({ name, value: w }));

  return (
    <div className="space-y-3">
      <Card>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
          <Stat label="Стоимость" value={fmtRub(ov.total_rub)} />
          <Stat label="Бумаги" value={fmtRub(ov.securities_rub)} />
          <Stat label="Кэш" value={fmtRub(ov.cash_rub)} />
          <Stat label="XIRR" value={fmtPct(ov.xirr)} hint="личная доходность" />
          <Stat label="TWR" value={fmtPct(ov.twr)} hint="для сравнения с MCFTR" />
          <Stat label="Комиссии за год" value={fmtRub(ov.fee_year)} />
        </div>
        <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-3 font-mono text-[12px] text-dim">
          <div>Волатильность: <span className="text-ink">{fmtPct(ov.volatility)}</span></div>
          <div>Макс. просадка: <span className="text-ink">{fmtPct(ov.max_drawdown)}</span></div>
          <div>Шарп: <span className="text-ink">{ov.sharpe?.toFixed(2) ?? "—"}</span></div>
        </div>
      </Card>

      {series && series.portfolio.length > 1 && (
        <Card title="Стоимость портфеля (vs MCFTR, если загружен)">
          <TotalChart points={series.portfolio} benchmark={series.benchmark} />
        </Card>
      )}

      {ov.accounts.length > 1 && (
        <Card title="Счета">
          <Table
            head={[{ label: "Счёт", key: "name" }, "Тип", "Статус",
              { label: "Бумаги", key: "sec" }, { label: "Кэш", key: "cash" },
              { label: "Итого", key: "total" }]}
            sort={accts.sort} onSort={accts.onSort}>
            {accts.sorted.map((a) => (
              <tr key={a.account_id}>
                <Td>{a.name}</Td><Td>{ACCT_KIND[a.kind] ?? a.kind}</Td><Td>{a.status}</Td>
                <Td className="text-right">{fmtRub(a.securities_rub)}</Td>
                <Td className="text-right">{fmtRub(a.cash_rub)}</Td>
                <Td className="text-right font-medium">{fmtRub(a.total_rub)}</Td>
              </tr>
            ))}
          </Table>
        </Card>
      )}

      <Card title="Позиции">
        <Table
          head={[{ label: "Тикер", key: "ticker" }, { label: "Тип", key: "kind" },
            { label: "Кол-во", key: "qty" }, { label: "Цена", key: "price" },
            { label: "Стоимость", key: "value" }, { label: "НКД", key: "nkd" },
            { label: "Нереализ. P&L", key: "pnl" }]}
          sort={pos.sort} onSort={pos.onSort}>
          {pos.sorted.map((p) => (
            <tr key={p.instrument_id}>
              <Td className="font-medium"><Ticker t={p.ticker ?? p.figi} /></Td>
              <Td>{p.kind}</Td>
              <Td className="text-right">{p.qty}</Td>
              <Td className="text-right">{p.price.toFixed(2)}</Td>
              <Td className="text-right">{fmtRub(p.value_rub + p.nkd_rub)}</Td>
              <Td className="text-right">{p.nkd_rub ? fmtRub(p.nkd_rub) : "—"}</Td>
              <Td className={"text-right " + pnlClass(p.unrealized_rub)}>
                {fmtRub(p.unrealized_rub)}
              </Td>
            </tr>
          ))}
        </Table>
      </Card>

      <div className="grid gap-3 md:grid-cols-3">
        {(["Класс активов", "Сектор", "Валюта + кэш"] as const).map((t, idx) => {
          const alloc = [ov.alloc_kind, ov.alloc_sector, ov.alloc_currency][idx];
          return (
            <Card key={t} title={t}>
              <div className="h-52">
                <ResponsiveContainer>
                  <PieChart>
                    <Pie data={pieData(alloc)} dataKey="value" nameKey="name"
                      outerRadius={80} label={(e) => `${e.name} ${(e.value * 100).toFixed(0)}%`}
                      labelLine={false} fontSize={10} stroke="#0b0f14">
                      {pieData(alloc).map((_, i) => (
                        <Cell key={i} fill={CHART_COLORS[i % CHART_COLORS.length]} />
                      ))}
                    </Pie>
                    <Tooltip {...tooltipStyle} formatter={(v: number) => fmtPct(v)} />
                  </PieChart>
                </ResponsiveContainer>
              </div>
            </Card>
          );
        })}
      </div>
    </div>
  );
}
