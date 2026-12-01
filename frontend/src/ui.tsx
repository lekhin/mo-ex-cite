import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import type { InstrumentMeta } from "./api";

/** Палитра графиков — tone-цвета control center. */
export const CHART_COLORS = ["#58a6ff", "#3fb950", "#d29922", "#f85149", "#bc8cff",
  "#39c5cf", "#db61a2", "#ffa657", "#7ee787", "#79c0ff"];

export function Card({ title, age, children, className = "" }: {
  title?: string; age?: string; children: ReactNode; className?: string;
}) {
  return (
    <div className={"rounded-[10px] border border-line bg-panel p-3.5 " + className}>
      {title && (
        <div className="mb-3 flex items-baseline justify-between gap-3 text-[13px]
                       font-bold uppercase tracking-[.06em] text-acc">
          <span>{title}</span>
          {age && <span className="font-normal normal-case tracking-normal
                                  text-[11px] text-dim">{age}</span>}
        </div>
      )}
      {children}
    </div>
  );
}

/** Значение с подписью: подпись тусклая 11px, цифра моноширинная (как .item в cc). */
const TONE: Record<string, string> = {
  ok: "text-ok", warn: "text-warn", bad: "text-bad",
};

export function Stat({ label, value, hint, tone }: {
  label: string; value: string; hint?: string; tone?: "ok" | "warn" | "bad";
}) {
  const toneCls = (tone && TONE[tone]) || "text-ink";
  return (
    <div className="min-w-0">
      <div className="text-[11px] text-dim">{label}</div>
      <div className={"font-mono text-[15px] font-semibold break-words " + toneCls}>
        {value}
      </div>
      {hint && <div className="text-[11px] text-dim">{hint}</div>}
    </div>
  );
}

export const pnlClass = (v: number) =>
  v > 0 ? "text-ok" : v < 0 ? "text-bad" : "text-ink";

export function Badge({ tone = "neutral", children }: {
  tone?: "ok" | "warn" | "bad" | "neutral"; children: ReactNode;
}) {
  const cls = { ok: "text-ok border-ok", warn: "text-warn border-warn",
    bad: "text-bad border-bad", neutral: "text-dim border-line-2" }[tone];
  return (
    <span className={"rounded-full border px-2.5 py-0.5 text-xs font-semibold " + cls}>
      {children}
    </span>
  );
}

export const Btn = ({ children, className = "", ...p }:
  React.ButtonHTMLAttributes<HTMLButtonElement>) =>
  <button {...p} className={"btn " + className}>{children}</button>;

export const Note = ({ children }: { children: ReactNode }) =>
  <div className="note">{children}</div>;

/** Тёмный тултип для recharts в стиле control center. */
export const tooltipStyle = {
  contentStyle: {
    background: "#1c2836", border: "1px solid #2a3846", borderRadius: 4,
    color: "#c9d4de", fontSize: 11,
    fontFamily: 'ui-monospace, "Cascadia Mono", Consolas, monospace',
  },
  labelStyle: { color: "#7d8b99" },
  itemStyle: { color: "#c9d4de" },
};

/** Значение с задержкой: не дёргать API на каждый кейкстрок в полях суммы. */
export function useDebounced<T>(value: T, ms = 400): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setV(value), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return v;
}

export const KIND_NAMES: Record<string, string> = {
  share: "акция", bond: "облигация", etf: "фонд", currency: "валюта",
  future: "фьючерс", cfas: "цифровой актив (ЦФА)", other: "прочее",
};

/** Тикер с карточкой бумаги при наведении: что это (фонд/облигация/ЦФА),
 *  погашение, оферта, номинал, ISIN. Данные — общий /api/instruments/map.
 *  Карточка рендерится через portal в body: таблицы лежат в overflow-x-auto,
 *  внутренняя подсказка обрезалась бы по краю карточки. */
export function Ticker({ t, className = "" }: { t: string; className?: string }) {
  const { data } = useQuery<Record<string, InstrumentMeta>>({
    queryKey: ["instruments-map"],
    queryFn: () => fetch("/api/instruments/map").then((r) => r.json()),
    staleTime: 600_000,
  });
  const anchor = useRef<HTMLSpanElement>(null);
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);
  const show = () => {
    const r = anchor.current?.getBoundingClientRect();
    if (!r) return;
    setPos({
      x: Math.max(8, Math.min(r.left, window.innerWidth - 268)),
      y: r.bottom + 6 + 150 > window.innerHeight ? r.top - 150 : r.bottom + 6,
    });
  };
  const m = data?.[t];
  return (
    <span ref={anchor} className={"cursor-help " + className}
          onMouseEnter={show} onMouseLeave={() => setPos(null)}
          onFocus={show} onBlur={() => setPos(null)} onTouchStart={show}>
      {t}
      {pos && createPortal(
        <span style={{ left: pos.x, top: pos.y }}
              className="pointer-events-none fixed z-50 w-64 rounded-[6px] border border-line-2
                         bg-panel-2 p-2 whitespace-normal text-left font-sans text-[11px]
                         leading-snug text-ink shadow-2xl">
          {m ? (
            <>
              <b>{m.name}</b>
              <div className="mt-0.5 text-dim">
                {[KIND_NAMES[m.kind] ?? m.kind, m.sector,
                  m.currency && m.currency !== "RUB" ? m.currency : null]
                  .filter(Boolean).join(" · ")}
              </div>
              {m.lot ? <div className="text-dim">в лоте: {m.lot}</div> : null}
              {m.nominal
                ? <div className="text-dim">номинал: {m.nominal}{m.face_currency ? ` ${m.face_currency}` : ""}</div>
                : null}
              {m.maturity ? <div className="text-dim">погашение: {m.maturity}</div> : null}
              {m.offer_date ? <div className="text-dim">оферта: {m.offer_date}</div> : null}
              {m.isin ? <div className="mt-0.5 text-dim">{m.isin}</div> : null}
            </>
          ) : <span className="text-dim">нет в каталоге</span>}
        </span>,
        document.body,
      )}
    </span>
  );
}

export type Sort = { key: string; dir: 1 | -1 } | null;

/** Сортировка кликом: без сортировки → по возрастанию → по убыванию → сброс. */
export function useSort<T>(rows: T[], vals: Record<string, (r: T) => number | string>) {
  const [sort, setSort] = useState<Sort>(null);
  const sorted = useMemo(() => {
    if (!sort) return rows;
    const f = vals[sort.key];
    if (!f) return rows;
    return [...rows].sort((a, b) => {
      const x = f(a), y = f(b);
      if (typeof x === "string" || typeof y === "string")
        return String(x).localeCompare(String(y)) * sort.dir;
      return ((x as number) - (y as number)) * sort.dir;
    });
  }, [rows, sort]);  // eslint-disable-line react-hooks/exhaustive-deps
  const onSort = (key: string) => setSort((s) =>
    s?.key !== key ? { key, dir: 1 } : s.dir === 1 ? { key, dir: -1 } : null);
  return { sorted, sort, onSort };
}

export type HeadCell = string | { label: string; key?: string };

export function Table({ head, children, sort, onSort }: {
  head: HeadCell[]; children: ReactNode;
  sort?: Sort; onSort?: (key: string) => void;
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full font-mono text-xs">
        <thead>
          <tr className="text-left text-dim">
            {head.map((h) => {
              const c = typeof h === "string" ? { label: h } : h;
              const active = !!c.key && sort?.key === c.key;
              return (
                <th key={c.label}
                  onClick={c.key && onSort ? () => onSort(c.key!) : undefined}
                  className={"px-2 pt-0 pb-1 pr-2 font-medium "
                    + (c.key ? "cursor-pointer select-none hover:text-ink " : "")
                    + (active ? "text-ink" : "")}>
                  {c.label}
                  {active ? (sort!.dir === 1 ? " ▲" : " ▼")
                    : c.key ? <span className="text-line-2"> ⇅</span> : ""}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

export const Td = ({ children, className = "", colSpan }: {
  children?: ReactNode; className?: string; colSpan?: number;
}) => <td colSpan={colSpan}
  className={"border-t border-line px-2 py-1 whitespace-nowrap " + className}>
  {children}
</td>;
