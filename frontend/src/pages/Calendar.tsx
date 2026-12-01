import { useQuery } from "@tanstack/react-query";
import { Calendar as CalendarData, fmtRub } from "../api";
import { Card, Stat, Table, Td, Ticker, useSort } from "../ui";

const KIND_NAMES: Record<string, string> = {
  ldv: "ЛДВ — не продавать",
  coupon: "Купон",
  dividend: "Дивиденд",
  offer: "Оферта",
  december: "Декабрьский чек-лист",
  drift: "Дрейф индекса",
  rebalance: "Ребалансировка индекса",
};

export default function Calendar() {
  const { data: cal } = useQuery<CalendarData>({
    queryKey: ["calendar"],
    queryFn: () => fetch("/api/calendar").then((r) => r.json()),
  });
  const rows = useSort(cal?.events ?? [], {
    due: (e) => e.due_at ?? "9999", kind: (e) => e.kind,
    ticker: (e) => e.ticker ?? "", amount: (e) => e.amount_rub,
  });
  const exp = cal?.expected_payments_rub;
  return (
    <>
      {exp && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Stat label="Выплат за 30 дней" value={fmtRub(exp["30"])} />
          <Stat label="Выплат за 90 дней" value={fmtRub(exp["90"])} />
          <Stat label="Выплат за год" value={fmtRub(exp["365"])} />
        </div>
      )}
      <Card title="Ближайшие события: купоны и дивиденды прогнозом, ЛДВ, оферты">
        <Table
          head={[{ label: "Дата", key: "due" }, { label: "Событие", key: "kind" },
            { label: "Бумага", key: "ticker" }, "Что сделать",
            { label: "Сумма ≈", key: "amount" }, "Статус"]}
          sort={rows.sort} onSort={rows.onSort}>
          {rows.sorted.map((e, i) => (
            <tr key={i}>
              <Td>{e.due_at ?? "—"}</Td>
              <Td className="font-medium">{KIND_NAMES[e.kind] ?? e.kind}</Td>
              <Td>{e.ticker ? <Ticker t={e.ticker} /> : "—"}</Td>
              <Td className="text-dim">{e.text}</Td>
              <Td className="text-right">{e.amount_rub ? fmtRub(e.amount_rub) : "—"}</Td>
              <Td>{e.status}</Td>
            </tr>
          ))}
          {!rows.sorted.length && (
            <tr><Td>Событий нет</Td><Td /><Td /><Td /><Td /><Td /></tr>
          )}
        </Table>
        <div className="note">
          Купоны и дивиденды — прогноз по расписанию бумаг (для части «витринных»
          выпусков расписание строится по истории НКД от брокера). Факт выплат
          сверяется с операциями: деньги приходят с задержкой после отсечки.
          Декабрь: зафиксируйте убытки до конца года, помня про T+1.
        </div>
      </Card>
    </>
  );
}
