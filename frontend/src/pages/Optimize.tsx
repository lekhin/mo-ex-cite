import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AiReview, AiStatus, BuyPlan, BuyStrategy, Compare, LossPlan, PresetInfo, PresetPlan,
  fmtNum, fmtRub,
} from "../api";
import {
  Badge, Btn, Card, Note, Stat, Table, Td, Ticker,
  useDebounced, useSort,
} from "../ui";
import { useLayout } from "../Layout";

type Mode = "buy" | "losses";
const PRESETS = [50_000, 100_000, 300_000, 500_000, 1_000_000];
const STRAT_LABELS: Record<BuyStrategy, string> = {
  proportional: "размазать по дырам",
  targeted: "добить крупнейшие дыры",
  clean: "очистить и собрать",
  dca: "DCA на N месяцев",
};

/** Числовое поле ввода в стиле cc (моно, тёмный инпут). */
const NumInput = ({ value, onChange, label }: {
  value: number; onChange: (v: number) => void; label: string;
}) => (
  <label className="flex items-center gap-2 text-xs text-dim">
    {label}
    <input
      type="number" min={0} step={10_000} value={value}
      onChange={(e) => onChange(Math.max(0, Number(e.target.value) || 0))}
      className="w-36 rounded-[5px] border border-line-2 bg-panel-2 px-2 py-1
                 font-mono text-sm text-ink"
    />
  </label>
);

const CONF_LABELS: Record<string, { label: string; tone: "ok" | "warn" | "neutral" }> = {  high: { label: "высокая", tone: "ok" },
  medium: { label: "средняя", tone: "warn" },
  low: { label: "низкая", tone: "neutral" },
};

function PresetCard({ plan }: { plan: PresetPlan }) {
  return (
    <Card title={`план «${plan.preset.title}»`}
      age={`база ${fmtRub(plan.base_rub)} · вне классов ${fmtRub(plan.other_rub)}`}>
      <Note>{plan.preset.note}</Note>
      {(plan.notes?.length ?? 0) > 0 && (
        <Note>{plan.notes.map((n, i) => <div key={i}>! {n}</div>)}</Note>
      )}
      <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Вкладываем" value={fmtRub(plan.amount_rub)} />
        <Stat label="Будет куплено" value={fmtRub(plan.spent_rub)} tone="ok" />
        <Stat label="Комиссии" value={fmtRub(plan.fees_rub)} />
        <Stat label="Остаток кэша" value={fmtRub(plan.leftover_cash_rub)} />
      </div>
      <div className="mt-3">
        <div className="mb-1 text-xs text-dim">классы активов</div>
        <Table head={["Класс", "Цель", "Сейчас", "Дыра", "Бюджет", "Чем докупать"]}>
          {plan.classes.map((c) => (
            <tr key={c.label}>
              <Td className="font-medium">{c.label}</Td>
              <Td className="text-right">{c.weight_pct.toFixed(1)}%</Td>
              <Td className={"text-right " + (c.current_pct >= c.weight_pct ? "text-ok" : "text-warn")}>
                {c.current_pct.toFixed(1)}%
              </Td>
              <Td className="text-right text-dim">{c.gap_rub ? fmtRub(c.gap_rub) : "—"}</Td>
              <Td className="text-right">{c.budget_rub ? fmtRub(c.budget_rub) : "—"}</Td>
              <Td className="text-dim">{c.tickers.join(", ") || "—"}</Td>
            </tr>
          ))}
        </Table>
      </div>
      <div className="mt-3">
        <Table head={["Тикер", "Класс", "Лотов", "Цена", "Сумма", "Комиссия", "Почему"]}>
          {plan.orders.map((o) => (
            <tr key={o.ticker}>
              <Td className="font-medium"><Ticker t={o.ticker} /></Td>
              <Td className="text-dim">{o.class}</Td>
              <Td className="text-right">{o.lots}</Td>
              <Td className="text-right">{fmtNum(o.price_rub)}</Td>
              <Td className="text-right">{fmtRub(o.value_rub)}</Td>
              <Td className="text-right">{fmtNum(o.fee_rub)}</Td>
              <Td className="text-dim">{o.reason}</Td>
            </tr>
          ))}
          {!plan.orders.length && (
            <tr><Td colSpan={7}>Докупать нечего — цели уже достигнуты</Td></tr>
          )}
        </Table>
      </div>
      {(plan.unknown?.length ?? 0) > 0 && (
        <Note>
          Нет цены для: {plan.unknown.map((u) => u.ticker).join(", ")} — нажмите
          «подтянуть данные», чтобы загрузить их историю.
        </Note>
      )}
      <div className="note">
        Пресет задаёт целевые веса по классам активов, а не по индексным бумагам.
        Уже держимые бумаги зачитываются в свои классы (акции → «Акции»,
        облигации → ОФЗ по сроку), поэтому докупается только недостающее.
        Классовые прокси для истории: IMOEX, ETF облигаций, золото.
      </div>
    </Card>
  );
}

function AiCard({ review }: { review: AiReview }) {
  const imp = review.improved;
  const flags = review.flags ?? [];
  return (
    <Card title="ИИ-разбор плана"
      age={`${review.model}${review.elapsed_ms ? ` · ${review.elapsed_ms} мс` : ""}`}>
      {review.error ? (
        <Note>ИИ не ответил: {review.error}</Note>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Badge tone={review.verdict === "changed" ? "warn" : "ok"}>
              {review.verdict === "changed" ? "есть замечания" : "план ок"}
            </Badge>
            <span className="text-dim">{review.notes}</span>
          </div>

          {flags.length > 0 && (
            <div className="mt-3">
              <div className="mb-1 text-xs text-warn">что отложить</div>
              <Table head={["Тикер", "Действие", "До", "Причина", "Уверенность", "Источник"]}>
                {flags.map((f) => {
                  const conf = f.confidence ? CONF_LABELS[f.confidence] : undefined;
                  return (
                    <tr key={f.ticker}>
                      <Td className="font-medium"><Ticker t={f.ticker} /></Td>
                      <Td>
                        <Badge tone={f.action === "avoid_now" ? "bad" : "warn"}>
                          {f.action === "avoid_now" ? "не покупать" : "отложить"}
                        </Badge>
                      </Td>
                      <Td className="text-dim">{f.until ?? "—"}</Td>
                      <Td>{f.reason}</Td>
                      <Td>{conf ? <Badge tone={conf.tone}>{conf.label}</Badge> : "—"}</Td>
                      <Td className="text-dim">
                        {f.source}{f.as_of ? ` · ${f.as_of}` : ""}
                      </Td>
                    </tr>
                  );
                })}
              </Table>
              {imp && (
                <div className="mt-2 grid grid-cols-2 gap-3 md:grid-cols-4">
                  <Stat label="Похожесть на индекс (было → станет)"
                    value={`${review.baseline?.similarity_after}% → ${imp.similarity_after}%`}
                    hint="после пересборки плана без отложенных имён" />
                  <Stat label="Будет куплено" value={fmtRub(imp.spent_rub)} tone="ok" />
                  <Stat label="Остаток кэша" value={fmtRub(imp.leftover_cash_rub)} />
                  <Stat label="Заявок" value={String(imp.orders.length)} />
                </div>
              )}
            </div>
          )}

          {(review.rejected_flags?.length ?? 0) > 0 && (
            <Note>
              отклонено модельных флагов: {review.rejected_flags!.length} ({" "}
              {review.rejected_flags!.map((r) => `${r.ticker}: ${r.rejected}`).join("; ")})
            </Note>
          )}

          {(review.facts?.length ?? 0) > 0 && (
            <details className="mt-2">
              <summary className="cursor-pointer text-xs text-dim">
                факты, на которые смотрел ИИ ({review.facts!.length})
              </summary>
              {review.facts!.map((f, i) => (
                <div key={i} className="mt-1 text-xs">
                  <span className="text-ink">{f.ticker ? `${f.ticker}: ` : ""}</span>
                  <span className="text-dim">{f.fact}</span>
                  {f.source && (
                    <span className="text-dim"> [{f.source}{f.as_of ? `, ${f.as_of}` : ""}]</span>
                  )}
                </div>
              ))}
            </details>
          )}

          {(review.risks?.length ?? 0) > 0 && (
            <Note>
              <div className="mb-1 text-xs text-warn">риски</div>
              {review.risks!.map((r, i) => <div key={i}>• {r}</div>)}
            </Note>
          )}

          <Note>
            Модель не пересчитывает деньги: флаги «отложить» лишь исключают имя
            из плана, а перекладку на остальные бумаги и пересчёт лотов/весов
            делает алгоритм. Факты с источником «знания модели» стоит
            перепроверить — у модели нет доступа в интернет, свежие даты ей даёт
            только встроенный календарь T-API/MOEX. Не является индивидуальной
            инвестиционной рекомендацией.
          </Note>
        </>
      )}
    </Card>
  );
}

export default function Optimize() {
  const { accountId } = useLayout();
  const qc = useQueryClient();
  const [mode, setMode] = useState<Mode>("buy");
  const [buyAmount, setBuyAmount] = useState(300_000);
  const [minWeight, setMinWeight] = useState(0.5);   // % веса в индексе
  const [lossTarget, setLossTarget] = useState(0);   // 0 = авто (обнулить прибыль)
  const [strategy, setStrategy] = useState<BuyStrategy>("proportional");
  const [scope, setScope] = useState<"portfolio" | "index">("portfolio");
  const [merge, setMerge] = useState(true);          // привилегированные вместе с обычными
  const [dcaMonths, setDcaMonths] = useState(12);
  const [preset, setPreset] = useState("");   // "" = целиться в IMOEX
  // в запрос ходим только после того, как пользователь допечатал — иначе
  // каждый кейкстрок дёргает /api/optimize/*
  const amount = useDebounced(buyAmount);
  const minW = useDebounced(minWeight);
  const target = useDebounced(lossTarget);
  const months = useDebounced(dcaMonths);

  const url = (path: string, q: string) => {
    const p = new URLSearchParams(q);
    if (accountId) p.set("account_id", String(accountId));
    const s = p.toString();
    return `/api/optimize/${path}${s ? `?${s}` : ""}`;
  };
  const buyQ =
    `amount=${amount}&min_weight=${minW}&strategy=${strategy}` +
    `&scope=${scope}&merge_preferred=${merge}` +
    (strategy === "dca" ? `&dca_months=${months}` : "");
  const { data: buy } = useQuery<BuyPlan>({
    queryKey: ["optimize-buy", amount, minW, accountId, strategy, scope, merge, months],
    queryFn: () => fetch(url("buy", buyQ)).then((r) => r.json()),
  });
  const { data: compare } = useQuery<Compare>({
    queryKey: ["optimize-compare", amount, minW, accountId],
    queryFn: () => fetch(url("compare", `amount=${amount}&min_weight=${minW}`))
      .then((r) => r.json()),
  });
  const { data: loss } = useQuery<LossPlan>({
    queryKey: ["optimize-losses", target, accountId],
    queryFn: () => fetch(url("losses",
      target > 0 ? `amount=${target}` : "")).then((r) => r.json()),
  });

  // пресеты стратегий (All Weather…) — цели по классам активов вместо IMOEX
  const { data: presetList } = useQuery<PresetInfo[]>({
    queryKey: ["optimize-presets"],
    queryFn: () => fetch("/api/optimize/presets").then((r) => r.json()),
    staleTime: 600_000,
  });
  const { data: presetPlan, refetch: refetchPreset, isFetching: presetBusy } =
    useQuery<PresetPlan>({
      queryKey: ["optimize-preset", preset, amount, accountId],
      queryFn: () => fetch(url("buy", `preset=${preset}&amount=${amount}`))
        .then((r) => r.json()),
      enabled: !!preset,
    });
  const syncPreset = async () => {
    await fetch(url("buy", `preset=${preset}&amount=${amount}&sync=true`));
    await refetchPreset();
  };

  // ИИ-пост-оптимизация — опциональный режим: если ключа нет, кнопка гаснет
  const { data: aiStatus } = useQuery<AiStatus>({
    queryKey: ["ai-status"],
    queryFn: () => fetch("/api/ai/status").then((r) => r.json()),
    staleTime: 300_000,
  });
  const [aiReview, setAiReview] = useState<AiReview | null>(null);
  const aiMut = useMutation<AiReview, Error>({
    mutationFn: () => fetch("/api/optimize/ai-review", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        amount, min_weight: minW, strategy, scope,
        merge_preferred: merge, dca_months: months,
        account_id: accountId ?? null,
      }),
    }).then((r) => r.json()),
    onSuccess: (data) => setAiReview(data),
  });
  const buyRows = useSort(buy?.orders ?? [], {
    ticker: (o) => o.ticker, qty: (o) => o.qty, value: (o) => o.value_rub,
    weight_after: (o) => o.weight_after, weight_before: (o) => o.weight_before,
  });
  const lossRows = useSort(loss?.orders ?? [], {
    ticker: (o) => o.ticker ?? o.name, qty: (o) => o.qty,
    proceeds: (o) => o.proceeds_rub, loss: (o) => o.loss_rub,
    saving: (o) => o.tax_saving_rub,
  });

  const setExclusion = useMutation({
    mutationFn: ({ ticker, excluded }: { ticker: string; excluded: boolean }) =>
      excluded
        ? fetch(`/api/optimize/exclusions/${ticker}`, { method: "DELETE" })
        : fetch("/api/optimize/exclusions", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ ticker }),
          }),
    onSuccess: () => {
      for (const key of [["optimize-buy"], ["index"], ["index-constituents"]])
        qc.invalidateQueries({ queryKey: key });
    },
  });

  const tab = (m: Mode, label: string) => (
    <Btn onClick={() => setMode(m)}
      className={mode === m
        ? "border-[#235432] bg-[#0e1a12] text-ok" : ""}>
      {label}
    </Btn>
  );

  return (
    <div className="space-y-3">
      <Card>
        <div className="flex flex-wrap items-center gap-3">
          {tab("buy", "что докупить до индекса")}
          {tab("losses", "что продать ради сальдирования")}
          <span className="ml-auto text-xs text-dim">
            {mode === "buy"
              ? "пополнение распределяется по недокупленным бумагам IMOEX"
              : "FIFO-план: продаются старейшие лоты, налог пересчитывается по шкале"}
          </span>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          {mode === "buy" ? (
            <>
              <NumInput label="вложить, ₽" value={buyAmount} onChange={setBuyAmount} />
              {PRESETS.map((p) => (
                <Btn key={p} onClick={() => setBuyAmount(p)}
                  className={buyAmount === p ? "border-acc" : ""}>
                  {p / 1000}к
                </Btn>
              ))}
              <label className="flex items-center gap-2 text-xs text-dim">
                мин. вес в индексе, %
                <input type="number" min={0} max={100} step={0.1} value={minWeight}
                  onChange={(e) => setMinWeight(Math.max(0, Number(e.target.value) || 0))}
                  className="w-20 rounded-[5px] border border-line-2 bg-panel-2 px-2 py-1
                             font-mono text-sm text-ink" />
              </label>
              <label className="flex items-center gap-2 text-xs text-dim">
                стратегия
                <select value={strategy}
                  onChange={(e) => setStrategy(e.target.value as BuyStrategy)}
                  className="rounded-[5px] border border-line-2 bg-panel-2 px-2 py-1
                             text-sm text-ink">
                  <option value="proportional">размазать по дырам</option>
                  <option value="targeted">добить крупнейшие дыры</option>
                  <option value="dca">DCA на N месяцев</option>
                  <option value="clean">очистить и собрать</option>
                </select>
              </label>
              {strategy === "dca" && (
                <label className="flex items-center gap-2 text-xs text-dim">
                  месяцев
                  <input type="number" min={1} max={60} value={dcaMonths}
                    onChange={(e) => setDcaMonths(Math.max(1, Number(e.target.value) || 1))}
                    className="w-16 rounded-[5px] border border-line-2 bg-panel-2 px-2 py-1
                               font-mono text-sm text-ink" />
                </label>
              )}
              <label className="flex items-center gap-2 text-xs text-dim">
                периметр
                <select value={scope}
                  onChange={(e) => setScope(e.target.value as "portfolio" | "index")}
                  className="rounded-[5px] border border-line-2 bg-panel-2 px-2 py-1
                             text-sm text-ink">
                  <option value="portfolio">весь портфель</option>
                  <option value="index">только индексная часть</option>
                </select>
              </label>
              <label className="flex items-center gap-1.5 text-xs text-dim">
                <input type="checkbox" checked={merge}
                  onChange={(e) => setMerge(e.target.checked)} />
                префы вместе с обычными (SBERP→SBER)
              </label>
              <label className="flex items-center gap-2 text-xs text-dim">
                целиться в
                <select value={preset}
                  onChange={(e) => setPreset(e.target.value)}
                  className="rounded-[5px] border border-line-2 bg-panel-2 px-2 py-1
                             text-sm text-ink">
                  <option value="">IMOEX (индекс)</option>
                  {(presetList ?? []).map((p) => (
                    <option key={p.key} value={p.key}>{p.title}</option>
                  ))}
                </select>
              </label>
              {preset && (
                <Btn onClick={syncPreset} disabled={presetBusy}
                     title="Подтянуть инструменты и цены классов пресета">
                  {presetBusy ? "подтягиваю…" : "подтянуть данные"}
                </Btn>
              )}
              <Btn
                disabled={!aiStatus?.available || aiMut.isPending}
                title={aiStatus?.available
                  ? "модель проверит план по календарю событий и своим знаниям "
                    + "и предложит, что отложить (не более 3 флагов)"
                  : aiStatus?.reason ?? "проверяю доступность ИИ…"}
                onClick={() => { setAiReview(null); aiMut.mutate(); }}
                className="ml-auto border-acc text-acc disabled:border-line-2 disabled:text-dim">
                {aiMut.isPending ? "ИИ думает…" : "ИИ-разбор плана"}
              </Btn>
            </>
          ) : (
            <>
              <NumInput label="цель по убытку, ₽" value={lossTarget} onChange={setLossTarget} />
              <Btn onClick={() => setLossTarget(0)}
                className={lossTarget === 0 ? "border-acc" : ""}>
                авто = обнулить прибыль года
              </Btn>
            </>
          )}
        </div>
      </Card>

      {mode === "buy" && preset && presetPlan && (
        presetPlan.error
          ? <Card><Note>{presetPlan.error}</Note></Card>
          : <PresetCard plan={presetPlan} />
      )}

      {mode === "buy" && !preset && buy && (buy.error ? (
        <Card><Note>Нет весов индекса — запустите <code>python -m app sync-index</code>.</Note></Card>
      ) : (
        <>
          <Card title="что докупить"
            age={`веса IMOEX от ${buy.weights_date} · порог ${buy.min_weight_pct}%`}>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
              <Stat label={strategy === "dca" ? "Взнос в месяц" : "Вкладываем"}
                value={fmtRub(buy.amount_rub)} />
              <Stat label="Будет куплено" value={fmtRub(buy.spent_rub)} tone="ok" />
              <Stat label="Комиссии" value={fmtRub(buy.fees_rub)} />
              <Stat label="Остаток кэша" value={fmtRub(buy.leftover_cash_rub)} />
              <Stat label="Похожесть на индекс"
                value={`${buy.similarity_before}% → ${buy.similarity_after}%`}
                hint={`покрытие индекса: ${buy.coverage_before}% → ${buy.coverage_after}%`} />
            </div>
            {buy.merged && Object.keys(buy.merged).length > 0 && (
              <Note>
                Привилегированные учтены вместе с обычными:{" "}
                {Object.entries(buy.merged).map(([p, c]) => `${p}→${c}`).join(", ")}
              </Note>
            )}
            {(buy.sells?.length ?? 0) > 0 && (
              <div className="mt-3">
                <div className="mb-1 text-xs text-warn">продать (подрезка перегруза)</div>
                <Table
                  head={[{ label: "Тикер" }, "Лотов", "Кол-во", "Сумма", "Комиссия", "Почему"]}
                  >
                  {buy.sells!.map((o) => (
                    <tr key={`s-${o.ticker}`}>
                      <Td className="font-medium"><Ticker t={o.ticker} /></Td>
                      <Td className="text-right">{o.lots}</Td>
                      <Td className="text-right">{fmtNum(o.qty, 0)}</Td>
                      <Td className="text-right">{fmtRub(o.value_rub)}</Td>
                      <Td className="text-right">{fmtNum(o.fee_rub)}</Td>
                      <Td className="text-dim">
                        {o.reason}
                        {o.ldv_risk && <Badge tone="warn">часть лотов моложе 3 лет</Badge>}
                      </Td>
                    </tr>
                  ))}
                </Table>
              </div>
            )}
            <div className="mt-3">
              <Table
                head={[{ label: "Тикер", key: "ticker" }, "Лотов",
                  { label: "Кол-во", key: "qty" }, "Цена",
                  { label: "Сумма", key: "value" }, "Комиссия",
                  { label: "Вес сейчас", key: "weight_before" },
                  { label: "Станет", key: "weight_after" }, "Цель", ""]}
                sort={buyRows.sort} onSort={buyRows.onSort}>
                {buyRows.sorted.map((o) => (
                  <tr key={o.ticker}>
                    <Td className="font-medium"><Ticker t={o.ticker} /></Td>
                    <Td className="text-right">{o.lots}</Td>
                    <Td className="text-right">{fmtNum(o.qty, 0)}</Td>
                    <Td className="text-right">{fmtNum(o.price_rub)}</Td>
                    <Td className="text-right">{fmtRub(o.value_rub)}</Td>
                    <Td className="text-right">{fmtNum(o.fee_rub)}</Td>
                    <Td className="text-right text-dim">{(o.weight_before * 100).toFixed(2)}%</Td>
                    <Td className="text-right text-ok">{(o.weight_after * 100).toFixed(2)}%</Td>
                    <Td className="text-right text-dim">{(o.weight_target * 100).toFixed(2)}%</Td>
                    <Td>
                      <Btn title="не предлагать к покупке"
                        onClick={() => setExclusion.mutate({ ticker: o.ticker, excluded: false })}>
                        не покупать
                      </Btn>
                    </Td>
                  </tr>
                ))}
                {!buy.orders.length && (
                  <tr><Td colSpan={10}>Портфель уже следует целевым весам (с учётом порога
                    и исключений) — докупать нечего</Td></tr>
                )}
              </Table>
              {strategy === "dca" && (buy.months?.length ?? 0) > 0 && (
                <details className="mt-2">
                  <summary className="cursor-pointer text-xs text-dim">
                    разбивка по месяцам ({buy.months!.length})
                  </summary>
                  {buy.months!.map((m) => (
                    <div key={m.month} className="mt-1.5 text-xs">
                      <span className="text-dim">
                        месяц {m.month} · {fmtRub(m.spent_rub)}:{" "}
                      </span>
                      {m.orders.map((o) => `${o.ticker}×${o.lots}`).join(", ") || "—"}
                    </div>
                  ))}
                </details>
              )}
            </div>
            {(buy.excluded.length > 0 || buy.below_threshold.length > 0) && (
              <Note>
                {buy.excluded.length > 0 && (
                  <div className="flex flex-wrap items-center gap-2">
                    <span>исключены из подбора: </span>
                    {buy.excluded.map((e) => (
                      <button key={e.ticker}
                        onClick={() => setExclusion.mutate({ ticker: e.ticker, excluded: true })}
                        title="вернуть в подбор"
                        className="btn border-warn text-warn">
                        {e.ticker} {e.weight_pct}% ✕
                      </button>
                    ))}
                  </div>
                )}
                {buy.below_threshold.length > 0 && (
                  <div className="mt-1">
                    ниже порога {buy.min_weight_pct}% и не предлагаются:{" "}
                    {buy.below_threshold.map((u) => u.ticker).join(", ")}
                  </div>
                )}
              </Note>
            )}
            {buy.unknown.length > 0 && (
              <Note>
                Нет в каталоге (пропущены): {buy.unknown.map((u) => u.ticker).join(", ")} —
                запустите <code>python -m app sync-catalog</code>, чтобы подтянуть их из T-API.
              </Note>
            )}
          </Card>
          {aiReview && <AiCard review={aiReview} />}
          {compare?.rows?.length ? (
            <Card title="сравнение стратегий" age={`на сумму ${fmtRub(buy.amount_rub)}`}>
              <Table
                head={["Стратегия", { label: "Заявок" }, "Комиссии", "Остаток",
                  "Похожесть после", "Покрытие после", ""]}
                >
                {compare.rows.map((r) => (
                  <tr key={r.strategy}>
                    <Td>{STRAT_LABELS[r.strategy] ?? r.strategy}</Td>
                    <Td className="text-right">
                      {r.buys}{r.sells > 0 ? ` +${r.sells}продаж` : ""}
                    </Td>
                    <Td className="text-right">{fmtNum(r.fees_rub)}</Td>
                    <Td className="text-right">{fmtRub(r.leftover_cash_rub)}</Td>
                    <Td className="text-right text-ok">{r.similarity_after}%</Td>
                    <Td className="text-right">{r.coverage_after}%</Td>
                    <Td>
                      <Btn onClick={() => setStrategy(r.strategy)}
                        className={strategy === r.strategy ? "border-acc" : ""}>
                        выбрать
                      </Btn>
                    </Td>
                  </tr>
                ))}
              </Table>
              <Note>
                «размазать» — минимум расхождений за один проход; «добить дыры» — меньше
                заявок и комиссий, но косее структура; «очистить и собрать» — подрезает
                перегруженные классы (режет ЛДВ-льготу) и докупает на высвобожденные
                деньги; DCA — тот же «размазать», но регулярными взносами.
              </Note>
            </Card>
          ) : null}
        </>
      ))}

      {mode === "losses" && loss && (
        <>
          <Card title="что продать ради убытка" age={`налог ${loss.year} года`}>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
              <Stat label="Прибыль года (ОРЦБ)" value={fmtRub(loss.market_base)} />
              <Stat label="Фиксируем убыток" value={fmtRub(loss.total_loss_rub)} tone="bad" />
              <Stat label="НДФЛ бумагами"
                value={`${fmtRub(loss.tax_before_rub)} → ${fmtRub(loss.tax_after_rub)}`}
                tone={loss.tax_saving_rub > 0 ? "ok" : undefined} />
              <Stat label="Экономия" value={fmtRub(loss.tax_saving_rub)} tone="ok" />
              <Stat label="Перенос на будущие годы" value={fmtRub(loss.carry_forward_rub)} />
            </div>
            <div className="mt-3">
              <Table
                head={[{ label: "Тикер", key: "ticker" }, "Счета",
                  { label: "Кол-во", key: "qty" }, "Цена",
                  { label: "Выручка", key: "proceeds" },
                  { label: "Убыток", key: "loss" },
                  { label: "Экономия НДФЛ", key: "saving" }, "ЛДВ"]}
                sort={lossRows.sort} onSort={lossRows.onSort}>
                {lossRows.sorted.map((o) => (
                  <tr key={o.instrument_id}>
                    <Td className="font-medium">
                      <Ticker t={o.ticker ?? o.name} />
                    </Td>
                    <Td className="text-dim">{o.accounts.join(", ")}</Td>
                    <Td className="text-right">{fmtNum(o.qty, 0)}</Td>
                    <Td className="text-right">{fmtNum(o.price_rub)}</Td>
                    <Td className="text-right">{fmtRub(o.proceeds_rub)}</Td>
                    <Td className="text-right text-bad">-{fmtRub(o.loss_rub)}</Td>
                    <Td className="text-right text-ok">{fmtRub(o.tax_saving_rub)}</Td>
                    <Td>{o.ldv_risk
                      ? <Badge tone="warn">до {o.ldv_date}</Badge>
                      : <span className="text-dim">—</span>}</Td>
                  </tr>
                ))}
                {!loss.orders.length && (
                  <tr><Td colSpan={8}>Нет убыточных лотов, продажа которых уменьшит налог</Td></tr>
                )}
              </Table>
            </div>
            {loss.orders.some((o) => o.min_lot) && (
              <div className="note">⚠ помеченные целым минимальным лотом: цель меньше стоимости
                одного лота — продать меньше биржа не даст</div>
            )}
            <Note>
              {loss.notes.map((n, i) => <div key={i}>• {n}</div>)}
            </Note>
          </Card>
          <Card title="реализовано в этом году" age="по всем базам">
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              {Object.entries(loss.realized).map(([k, v]) => (
                <Stat key={k} label={k} value={fmtRub(v)}
                  tone={v > 0 ? "ok" : v < 0 ? "bad" : undefined} />
              ))}
              {!Object.keys(loss.realized).length && (
                <div className="text-xs text-dim">Продаж в этом году ещё не было</div>
              )}
            </div>
          </Card>
        </>
      )}
    </div>
  );
}
