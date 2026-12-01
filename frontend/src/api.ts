export interface Account {
  id: number; ext_id: string; name: string; kind: string;
  kind_label: string; status: string;
}

export interface InstrumentMeta {
  name: string; kind: string; currency: string; lot: number | null;
  sector: string | null; isin: string | null; class_code: string | null;
  maturity: string | null; offer_date: string | null; nominal: number | null;
  face_currency: string | null;
}

export interface Position {
  instrument_id: number; figi: string; ticker: string | null; name: string;
  kind: string; sector: string | null; currency: string; lot: number;
  qty: number; price: number; value_rub: number; nkd_rub: number;
  cost_rub: number; unrealized_rub: number;
}

export interface Overview {
  total_rub: number; cash_rub: number; securities_rub: number;
  positions: Position[];
  accounts: { account_id: number; name: string; kind: string; status: string;
    cash_rub: number; securities_rub: number; total_rub: number }[];
  alloc_kind: Record<string, number>;
  alloc_sector: Record<string, number>;
  alloc_currency: Record<string, number>;
  xirr: number | null; twr: number | null;
  volatility: number | null; max_drawdown: number | null; sharpe: number | null;
  fee_year: number;
}

export interface SnapshotPoint { date: string; total_rub: number; indexed_to_portfolio?: number }

export interface TaxSummary {
  year: number; bases: Record<string, number>; dividends: number;
  total_tax: number;
  accounts: { account_id: number; name: string; kind: string;
    bases: Record<string, number>; losses_used: Record<string, number>;
    dividends: number; tax_by_base: Record<string, number>;
    total_tax: number }[];
}

export interface HarvestCandidate {
  lot_id: number | null; account_id: number | null; instrument_id: number;
  ticker: string | null; qty: number; qty_left: number; unit_cost: number;
  price: number; max_loss_if_sold: number; loss_per_rub_sold: number;
  suggested_qty: number; tax_saving_rub: number; round_trip_cost_rub: number;
  net_gain_rub: number; ldv_date: string; ldv_risk: boolean;
}

export interface Harvest {
  candidates: HarvestCandidate[]; positive_base: number;
  realized: Record<string, number>;
}

export interface LdvRow {
  lot_id: number; account_id: number; account_name: string | null;
  instrument_id: number; ticker: string | null; qty_left: number;
  unit_cost: number; opened_at: string; ldv_date: string; days_left: number;
}

export interface IndexRow {
  ticker: string; weight_target: number; weight_actual: number;
  abs_diff: number; rel_diff: number | null; value_rub: number;
  target_value_rub: number;
}

export interface PlanAction {
  ticker: string; side: string; lots: number; qty: number;
  est_value_rub: number; est_fee_rub: number; reason: string;
}

export interface RiskMetrics {
  available: boolean; tracking_error_pct?: number; beta?: number | null;
  correlation?: number; observations?: number;
}

export interface TradeRow {
  ticker: string; name: string | null; kind: string; account_id: number;
  opened_at: string | null; closed_at: string | null;
  trades: number; win_rate_pct: number;
  invested_rub: number; realized_rub: number; income_rub: number;
  est_tax_rub: number; net_rub: number; xirr_pct: number | null;
  unrealized_rub: number; open_value_rub: number;
  total_earned_rub: number; status: "useful" | "harmful";
}

export interface TradesPage {
  rows: TradeRow[];
  summary: {
    invested_rub: number; realized_rub: number; income_rub: number;
    est_tax_rub: number; unrealized_rub: number; total_earned_rub: number;
    positions: number; useful: number; best: string | null;
    worst: string | null; note: string;
  };
}

export interface RiskPassport {
  series: {
    available: boolean; observations?: number; volatility_pct?: number;
    max_drawdown_pct?: number; sharpe?: number | null; twr_pct?: number;
    beta?: number | null; tracking_error_pct?: number; rf_pct?: number;
  };
  classes: Record<string, number>; currencies: Record<string, number>;
  top10: { ticker: string; weight_pct: number }[];
  hhi_pct: number; cash_rub: number; cash_pct: number; securities_rub: number;
}

export interface StressRow {
  date: string; label: string; available: boolean; coverage_pct: number;
  bench_change_pct: number | null; reason?: string;
  value_now_rub?: number; value_then_rub?: number; change_rub?: number;
  change_pct?: number; worst?: { ticker: string; change_rub: number }[];
}

export interface StressPage { rows: StressRow[]; }

export interface IisYear {
  year: number; contributed_rub: number; deductible_rub: number;
  refund_rub: number;
}
export interface IisAccount {
  account_id: number; name: string; ext_id: string; status: string;
  deduction_type: string; opened_at: string | null; min_term_years: number;
  term_end: string | null; days_left: number;
  total_contributed_rub: number; yearly: IisYear[]; warnings: string[];
}
export interface IisPage { accounts: IisAccount[]; year: number; note: string; }

export interface WithdrawLimits {
  available: boolean; source?: string; note?: string; reason?: string;
  as_of?: string;
  accounts?: {
    account_id: number; name: string; source?: string; error?: string;
    withdrawable_rub?: number; blocked_rub?: number;
  }[];
}

export interface IndexPage {
  date?: string; error?: string;
  min_weight_pct?: number; excluded?: string[];
  weights_pct?: Record<string, number>;
  rows: IndexRow[]; coverage: number;
  risk?: RiskMetrics;
  plan?: { buys: PlanAction[]; sells: PlanAction[];
    leftover_cash_rub: number; total_fees_rub: number };
}

export interface Constituent {
  ticker: string; name: string | null; kind: string | null; sector: string | null;
  lot: number | null; price_rub: number | null; weight_pct: number;
  weight_target: number | null; excluded: boolean; below_threshold: boolean;
  in_catalog: boolean; qty: number; value_rub: number; weight_actual: number;
}

export interface IndexConstituents {
  date?: string; error?: string; min_weight_pct: number;
  index_weight_sum: number; count: number; rows: Constituent[];
}

export interface Exclusion { ticker: string; note: string | null; created_at: string }

export interface CalEvent {
  kind: string; due_at: string | null; status: string; ticker: string | null;
  text: string; amount_rub: number; payload: string;
}

export interface Calendar {
  events: CalEvent[];
  expected_payments_rub: { "30": number; "90": number; "365": number };
}
export interface BondRow {
  instrument_id: number; ticker: string | null; figi: string; qty: number;
  price_pct: number; nominal: number; nominal_rub: number;
  face_currency: string | null; nkd: number; dirty_price: number;
  ytm: number | null; ytm_after_tax: number | null; duration: number | null;
  modified_duration: number | null; maturity: string | null;
  offer_date: string | null; value_rub: number;
}

export interface BuyOrder {
  instrument_id: number | null; ticker: string; name: string; kind: string | null;
  sector: string | null; lot: number | null; price_rub: number; lots: number;
  qty: number; value_rub: number; fee_rub: number; weight_before: number;
  weight_after: number; weight_target: number; reason: string;
}

export type BuyStrategy = "proportional" | "targeted" | "clean" | "dca";

export interface SellOrder {
  instrument_id: number | null; ticker: string; name: string; lots: number;
  qty: number; value_rub: number; fee_rub: number; reason: string;
  ldv_risk?: boolean;
}

export interface BuyPlan {
  error?: string; amount_rub: number; weights_date: string; securities_rub: number;
  strategy?: BuyStrategy; scope?: "portfolio" | "index"; merge_preferred?: boolean;
  merged?: Record<string, string>;
  orders: BuyOrder[]; sells?: SellOrder[];
  months?: { month: number; orders: BuyOrder[]; spent_rub: number }[];
  spent_rub: number; fees_rub: number; leftover_cash_rub: number;
  similarity_before: number; similarity_after: number;
  coverage_before: number; coverage_after: number;
  min_weight_pct: number;
  excluded: { ticker: string; weight_pct: number }[];
  below_threshold: { ticker: string; weight_pct: number }[];
  unknown: { ticker: string; weight: number }[];
}

export interface CompareRow {
  strategy: BuyStrategy; orders: number; buys: number; sells: number;
  fees_rub: number; spent_rub: number; leftover_cash_rub: number;
  similarity_after: number; coverage_after: number;
}

export interface Compare { rows: CompareRow[] }

export interface AiStatus { available: boolean; model: string | null; reason: string | null }

export interface AiFlag {
  ticker: string; action: "avoid_now" | "defer"; until: string | null;
  reason: string; confidence: string | null; source: string; as_of: string | null;
}

export interface AiFact { ticker?: string; fact?: string; source?: string; as_of?: string }

export interface AiReview {
  available: boolean; error?: string; model: string; elapsed_ms?: number;
  usage?: Record<string, number>;
  verdict?: string; notes?: string;
  flags?: AiFlag[]; rejected_flags?: (AiFlag & { rejected: string })[];
  facts?: AiFact[]; risks?: string[];
  calendar_used?: CalEvent[];
  baseline?: { amount_rub: number; spent_rub: number; leftover_cash_rub: number;
    similarity_after: number; coverage_after: number };
  improved?: BuyPlan; raw?: string;
}

export interface LossOrder {
  instrument_id: number; ticker: string | null; name: string; kind: string | null;
  accounts: string[]; qty: number; lot: number; price_rub: number;
  proceeds_rub: number; loss_rub: number; tax_saving_rub: number; fee_rub: number;
  lots_sold: number; ldv_risk: boolean; ldv_date: string | null; min_lot: boolean;
}

export interface LossPlan {
  year: number; market_base: number; target_loss_rub: number; total_loss_rub: number;
  tax_before_rub: number; tax_after_rub: number; tax_saving_rub: number;
  proceeds_rub: number; fees_rub: number; carry_forward_rub: number;
  realized: Record<string, number>; orders: LossOrder[]; notes: string[];
}

export interface PresetClassInfo {
  label: string; weight_pct: number; note: string;
}
export interface PresetInfo {
  key: string; title: string; note: string; classes: PresetClassInfo[];
}
export interface PresetPlanClass {
  label: string; weight_pct: number; current_pct: number; gap_rub: number;
  budget_rub: number; tickers: string[]; note: string;
}
export interface PresetOrder {
  instrument_id: number; ticker: string; name: string; kind: string;
  class: string; lot: number; price_rub: number; lots: number; qty: number;
  value_rub: number; fee_rub: number; reason: string;
}
export interface PresetPlan {
  error?: string;
  preset: { key: string; title: string; note: string };
  classes: PresetPlanClass[]; orders: PresetOrder[];
  amount_rub: number; securities_rub: number; base_rub: number; other_rub: number;
  spent_rub: number; fees_rub: number; leftover_cash_rub: number;
  unknown: { ticker: string; class: string }[]; notes: string[];
}

export interface BondSearchRow {
  figi: string; isin: string | null; ticker: string | null; name: string;
  kind: "ofz" | "corporate" | "replaced";
  currency: string; lot: number; nominal: number | null; maturity: string | null;
  coupon_per_year: number | null; floating: boolean; perpetual: boolean;
  subordinated: boolean; replaced: boolean; qual_only: boolean; liquidity: boolean;
  rating: string | null; rating_agency: string | null; rating_date: string | null;
  issue_size: number | null; held: boolean;
}
export interface BondSearch {
  rows: BondSearchRow[]; total: number; synced: boolean; error?: string;
}

export interface BacktestClass {
  label: string; weight_pct: number; proxy: string | null; available: boolean;
  change_pct?: number;
}
export interface Backtest {
  date: string; available: boolean; reason?: string; title?: string;
  coverage_pct?: number; capital_then_rub?: number;
  actual_now_rub?: number; actual_change_pct?: number;
  actual_max_drawdown_pct?: number;
  whatif_now_rub?: number; whatif_change_pct?: number | null;
  whatif_max_drawdown_pct?: number | null; whatif_weight_pct?: number;
  best?: { ticker: string; change_pct: number } | null;
  worst?: { ticker: string; change_pct: number } | null;
  classes?: BacktestClass[];
  series?: { date: string; actual_rub: number; whatif_rub: number | null }[];
}

export const fmtRub = (v: number) =>
  v.toLocaleString("ru-RU", { maximumFractionDigits: 0 }) + " ₽";
export const fmtPct = (v: number | null | undefined, digits = 1) =>
  v === null || v === undefined ? "—" : (v * 100).toFixed(digits) + "%";
export const fmtNum = (v: number, d = 2) =>
  v.toLocaleString("ru-RU", { maximumFractionDigits: d });
