import { useQuery } from "@tanstack/react-query";
import { Harvest, LdvRow, TaxSummary, fmtRub } from "../api";
import { Card, pnlClass, Table, Td, Ticker, useSort } from "../ui";
import { useLayout } from "../Layout";

const BASE_NAMES: Record<string, string> = {
  market: "ОРЦБ (бумаги/ПФИ)",
  non_market: "Необращающиеся",
  derivatives: "ПФИ вне ОРЦБ",
  dividends: "Дивиденды",
};

export default function Tax() {
  const { accountId } = useLayout();
  const year = new Date().getFullYear();
  const { data: tax } = useQuery<TaxSummary>({
    queryKey: ["tax", year],
    queryFn: () => fetch(`/api/tax/summary?year=${year}`).then((r) => r.json()),
  });
  const { data: harvest } = useQuery<Harvest>({
    queryKey: ["harvest", accountId],
    queryFn: () =>
      fetch(`/api/tax/harvest${accountId ? `?account_id=${accountId}` : ""}`)
        .then((r) => r.json()),
  });
  const { data: ldv } = useQuery<LdvRow[]>({
    queryKey: ["ldv", accountId],
    queryFn: () =>
      fetch(`/api/tax/ldv?window_days=180${accountId ? `&account_id=${accountId}` : ""}`)
        .then((r) => r.json()),
  });

  const harv = useSort(harvest?.candidates ?? [], {
    ticker: (c) => c.ticker ?? "", left: (c) => c.qty_left, cost: (c) => c.unit_cost,
    price: (c) => c.price, maxloss: (c) => c.max_loss_if_sold,
    suggested: (c) => c.suggested_qty, saving: (c) => c.tax_saving_rub,
    net: (c) => c.net_gain_rub,
  });
  const ldvRows = useSort(ldv ?? [], {
    ticker: (r) => r.ticker ?? "", opened: (r) => r.opened_at ?? "",
    left: (r) => r.qty_left, ldv: (r) => r.ldv_date ?? "", days: (r) => r.days_left,
  });

  return (
    <div className="space-y-3">
      <Card title={`НДФЛ за ${year} год — расчёт из собственных операций`}>
        <Table head={["Счёт", "Тип", ...Object.keys(BASE_NAMES), "Налог с дивидендов", "Итого налог"]}>
          {tax?.accounts.map((a) => (
            <tr key={a.account_id}>
              <Td>{a.name}</Td>
              <Td>{a.kind}</Td>
              {(["market", "dividends"] as const).map((b) => (
                <Td key={b} className={"text-right " + pnlClass(a.bases[b] ?? 0)}>
                  {a.bases[b] !== undefined ? fmtRub(a.bases[b]) : "—"}
                </Td>
              ))}
              <Td className="text-right">{fmtRub(a.tax_by_base["dividends"] ?? 0)}</Td>
              <Td className="text-right font-medium">{fmtRub(a.total_tax)}</Td>
            </tr>
          ))}
        </Table>
        {tax && (
          <div className="mt-2 text-sm text-dim">
            Итого к уплате: <span className="font-semibold text-ink">{fmtRub(tax.total_tax)}</span>.
            Убытки по бумагам не уменьшают налог с дивидендов; перенос убытков прошлых
            лет — только через 3-НДФЛ.
          </div>
        )}
      </Card>

      <Card title={`Harvest-кандидаты (фиксируемый убыток против экономии). Реализованная прибыль рынка: ${harvest ? fmtRub(harvest.positive_base) : "—"}`}>
        <Table
          head={[{ label: "Тикер", key: "ticker" }, { label: "Остаток", key: "left" },
            { label: "Средняя", key: "cost" }, { label: "Цена", key: "price" },
            { label: "Убыток макс.", key: "maxloss" },
            { label: "Продать", key: "suggested" },
            { label: "Экономия налога", key: "saving" }, "Круговая цена",
            { label: "Чистая выгода", key: "net" }, "ЛДВ"]}
          sort={harv.sort} onSort={harv.onSort}>
          {harv.sorted.map((c, i) => (
            <tr key={i}>
              <Td className="font-medium"><Ticker t={c.ticker ?? "?"} /></Td>
              <Td className="text-right">{c.qty_left}</Td>
              <Td className="text-right">{c.unit_cost.toFixed(2)}</Td>
              <Td className="text-right">{c.price.toFixed(2)}</Td>
              <Td className="text-right text-bad">{fmtRub(c.max_loss_if_sold)}</Td>
              <Td className="text-right">{c.suggested_qty}</Td>
              <Td className="text-right text-ok">{fmtRub(c.tax_saving_rub)}</Td>
              <Td className="text-right">{fmtRub(c.round_trip_cost_rub)}</Td>
              <Td className={"text-right " + pnlClass(c.net_gain_rub)}>
                {fmtRub(c.net_gain_rub)}
              </Td>
              <Td>{c.ldv_risk ? `⚠ ${c.ldv_date}` : c.ldv_date}</Td>
            </tr>
          ))}
          {!harvest?.candidates.length && (
            <tr><Td className="text-dim">Нет кандидатов: нереализованных убытков нет или налоговая выгода меньше издержек</Td><Td /><Td /><Td /><Td /><Td /><Td /><Td /><Td /><Td /></tr>
          )}
        </Table>
      </Card>

      <Card title="ЛДВ: лоты, которым скоро 3 года — не продать без потери льготы">
        <Table
          head={[{ label: "Тикер", key: "ticker" }, "Счёт",
            { label: "Открыт", key: "opened" }, { label: "Остаток", key: "left" },
            { label: "ЛДВ-дата", key: "ldv" }, { label: "Дней осталось", key: "days" }]}
          sort={ldvRows.sort} onSort={ldvRows.onSort}>
          {ldvRows.sorted.map((r) => (
            <tr key={r.lot_id}>
              <Td className="font-medium"><Ticker t={r.ticker ?? "?"} /></Td>
              <Td>{r.account_name}</Td>
              <Td>{r.opened_at}</Td>
              <Td className="text-right">{r.qty_left}</Td>
              <Td>{r.ldv_date}</Td>
              <Td className="text-right text-warn">{r.days_left}</Td>
            </tr>
          ))}
          {!ldv?.length && <tr><Td>Нет лотов в ближайшие 180 дней</Td><Td /><Td /><Td /><Td /><Td /></tr>}
        </Table>
      </Card>
    </div>
  );
}
