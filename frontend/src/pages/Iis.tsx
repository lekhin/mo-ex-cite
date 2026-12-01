import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { fmtNum, fmtRub, IisPage, WithdrawLimits } from "../api";
import { Badge, Btn, Card, Note, Stat, Table, Td } from "../ui";

export default function Iis() {
  const { data: iis } = useQuery<IisPage>({
    queryKey: ["iis"],
    queryFn: () => fetch("/api/iis").then((r) => r.json()),
  });
  const [limits, setLimits] = useState<WithdrawLimits | null>(null);
  const wl = useMutation({
    mutationFn: () =>
      fetch("/api/withdraw-limits?refresh=1").then((r) => r.json()),
    onSuccess: setLimits,
  });

  return (
    <div className="space-y-4">
      {iis?.accounts.map((a) => {
        const refundYear = a.yearly.find((y) => y.year === iis.year);
        return (
          <Card key={a.account_id} title={a.name}
            age={a.opened_at ? `открыт ${a.opened_at} · счёт ${a.ext_id}` : undefined}>
            <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-4">
              <Stat label="Тип вычета" value={"тип " + a.deduction_type}
                hint={a.deduction_type === "A"
                  ? "возврат НДФЛ с пополнений" : "доход без НДФЛ"} />
              <Stat label="Срок договора"
                value={`${a.min_term_years} лет`}
                hint={a.term_end ? `до ${a.term_end}` : undefined}
                tone={a.days_left > 0 ? "warn" : "ok"} />
              <Stat label={a.days_left > 0 ? "Осталось держат" : "Срок"}
                value={a.days_left > 0 ? `${fmtNum(a.days_left, 0)} дн.` : "выдержан"}
                tone={a.days_left > 0 ? "warn" : "ok"} />
              <Stat label={`Вычет за ${iis.year} (оценка)`}
                value={fmtRub(refundYear?.refund_rub ?? 0)}
                hint={refundYear ? `с пополнений ${fmtRub(refundYear.contributed_rub)}`
                  : "пополнений в этом году ещё нет"} tone="ok" />
            </div>
            <Table head={["Год", "Пополнено", "База вычета (≤400к)", "Возврат 13%"]}>
              {a.yearly.map((y) => (
                <tr key={y.year}>
                  <Td className="font-medium">{y.year}</Td>
                  <Td className="text-right">{fmtRub(y.contributed_rub)}</Td>
                  <Td className="text-right">{fmtRub(y.deductible_rub)}</Td>
                  <Td className="text-right text-ok">{fmtRub(y.refund_rub)}</Td>
                </tr>
              ))}
              {!a.yearly.length && <tr><Td>Пополнений не было</Td><Td /><Td /><Td /></tr>}
            </Table>
            {a.warnings.length > 0 && (
              <div className="mt-2 space-y-1">
                {a.warnings.map((w, i) => (
                  <div key={i} className="flex items-start gap-2 text-[12px]">
                    <Badge tone={/выдержан/.test(w) ? "ok" : "warn"}>
                      {/выдержан/.test(w) ? "ок" : "внимание"}
                    </Badge>
                    <span className="text-dim">{w}</span>
                  </div>
                ))}
              </div>
            )}
          </Card>
        );
      })}

      <Card title="Сколько можно вывести"
        age={limits?.as_of ? `по данным брокера на ${limits.as_of.replace("T", " ")}` : "живые данные T-Инвестиций"}>
        <div className="mb-2">
          <Btn onClick={() => wl.mutate()} disabled={wl.isPending}>
            {wl.isPending ? "запрашиваем…" : "обновить с брокера"}
          </Btn>
        </div>
        {!limits && <div className="text-[12px] text-dim">
          Нагрузка на API — один запрос на кнопку (кэш 5 минут). Вывод
          доступен из свободной кассы; зарезервированное под гарантии не выйдет
          без продажи бумаг.
        </div>}
        {limits && !limits.available && (
          <div className="text-[12px] text-warn">{limits.reason}</div>
        )}
        {limits?.available && (
          <Table head={["Счёт", "Доступно к выводу", "Источник"]}>
            {limits.accounts?.map((a) => (
              <tr key={a.account_id}>
                <Td className="font-medium">{a.name}</Td>
                <Td className="text-right text-ok">
                  {a.error ? <span className="text-bad">{a.error}</span>
                    : fmtRub(a.withdrawable_rub ?? 0)}
                </Td>
                <Td className="text-dim">
                  {a.source === "broker" ? "живой лимит брокера" : "последний снимок"}
                  {a.blocked_rub ? ` · зарезервировано ${fmtRub(a.blocked_rub)}` : ""}
                </Td>
              </tr>
            ))}
          </Table>
        )}
        {limits?.available && limits.note && (
          <div className="mt-2 text-[11px] text-dim">{limits.note}</div>
        )}
      </Card>

      {iis && <Note>{iis.note}</Note>}
    </div>
  );
}
