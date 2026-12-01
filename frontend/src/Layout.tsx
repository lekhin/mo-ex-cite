import { Link, NavLink, Outlet, useOutletContext } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Account } from "./api";

export interface LayoutCtx { accountId: number | null }
export const useLayout = () => useOutletContext<LayoutCtx>();

const links = [
  { to: "/", label: "Портфель" },
  { to: "/optimize", label: "Оптимизация" },
  { to: "/tax", label: "Налоги" },
  { to: "/index", label: "Индекс" },
  { to: "/calendar", label: "Календарь" },
  { to: "/bonds", label: "Облигации" },
  { to: "/analytics", label: "Аналитика" },
  { to: "/iis", label: "ИИС" },
];

export default function Layout({
  accountId, setAccountId,
}: { accountId: number | null; setAccountId: (v: number | null) => void }) {
  const { data: accounts } = useQuery<Account[]>({
    queryKey: ["accounts"],
    queryFn: () => fetch("/api/accounts").then((r) => r.json()),
  });
  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-10 border-b border-line bg-bg/80 backdrop-blur-md">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-3 px-4 py-2.5">
          <Link to="/" title="mo-ex-cite = MOEX + Excite («moэкс») · moэ (もえ, милое) · mo… (もう, «хватит уже»)"
            className="group relative flex shrink-0 items-baseline gap-2 no-underline">
            <span className="font-mono text-[16px] font-bold tracking-tight">
              <span className="text-ink">mo</span>-<span className="text-acc">ex</span>-<span className="text-ok">cite</span>
            </span>
            <span className="hidden text-[11px] text-dim md:inline">трекер портфеля MOEX</span>
            {/* легенда названия — три прочтения, все про биржу */}
            <span className="pointer-events-none absolute left-0 top-full z-20 mt-2 hidden w-[330px]
                             rounded-[10px] border border-line-2 bg-panel p-3 text-xs font-normal
                             leading-relaxed text-dim shadow-2xl group-hover:block">
              <b className="font-mono text-ink">mo-ex-cite</b> — игра из трёх прочтений:
              <span className="mt-1.5 block">
                <b className="text-acc">MOEX + Excite</b> — «moэкс»: что впечатляет и разгоняет портфель.
              </span>
              <span className="mt-1 block">
                <b className="text-ok">moэ&nbsp;(もえ)</b> — мило, няшно: цифры, на которые приятно смотреть.
              </span>
              <span className="mt-1 block">
                <b className="text-bad">mo…&nbsp;(もう)</b> — «да сколько уже», «хватит»: про просадки и налоговые даты.
              </span>
            </span>
          </Link>
          <nav className="flex flex-wrap items-center gap-3">
            {links.map((l) => (
              <NavLink
                key={l.to}
                to={l.to}
                end={l.to === "/"}
                className={({ isActive }) =>
                  "btn no-underline" +
                  (isActive ? " border-[#235432] bg-[#0e1a12] text-ok" : "")
                }
              >
                {l.label}
              </NavLink>
            ))}
          </nav>
          <label className="ml-auto flex items-center gap-2 text-xs text-dim">
            счёт
            <select
              value={accountId ?? ""}
              onChange={(e) =>
                setAccountId(e.target.value === "" ? null : Number(e.target.value))
              }
              className="max-w-[45vw] truncate rounded-[5px] border border-line-2 bg-panel-2 px-1.5 py-1
                         text-xs text-ink"
            >
              <option value="">Все счета</option>
              {accounts?.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name} · {a.kind_label}
                </option>
              ))}
            </select>
          </label>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-3">
        <Outlet context={{ accountId } satisfies LayoutCtx} />
      </main>
    </div>
  );
}
