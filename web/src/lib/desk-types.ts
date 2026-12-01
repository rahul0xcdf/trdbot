/**
 * Types for the live desk payload (live.py → modules/desk.py, kind "desk").
 * Field names match the Python exactly (structure.py, orderflow.py,
 * paper.py, event_impact.py). Like the report types, almost everything is
 * optional: every data source is best-effort.
 */
import type { IndexKey } from "./types";

export type Tone = number; // −1 bearish … +1 bullish

export interface Bar4 {
  t: string;
  o: number;
  h: number;
  l: number;
  c: number;
}

export interface Pivot {
  i: number;
  t: string;
  price: number;
  kind: "H" | "L";
  label: "HH" | "LH" | "EQH" | "HL" | "LL" | "EQL" | null;
}

export interface BreakEvent {
  t: string;
  kind: "BOS" | "CHoCH";
  dir: "up" | "down";
  level: number;
  swing_t: string;
}

export interface Trendline {
  side: "support" | "resistance";
  p1: { t: string; price: number };
  p2: { t: string; price: number };
  slope_per_bar: number;
  touches: number;
  now: number;
  next: number;
  broken: boolean;
  broken_t: string | null;
  dist_atr?: number | null;
}

export interface Zone {
  type: "demand" | "supply";
  pattern: string;
  low: number;
  high: number;
  proximal: number;
  distal: number;
  t: string;
  formed_t: string;
  departure_atr: number;
  visits: number;
  freshness: "fresh" | "tested" | "weak";
  strength: "strong" | "medium" | "weak";
  inside: boolean;
  dist_pts: number;
}

export interface SRLevel {
  price: number;
  touches: number;
  flip: boolean;
  note: string | null;
  last_t: string | null;
  kind: "swing" | "round";
  role: "support" | "resistance";
  major?: boolean;
}

export interface TrendRead {
  direction: "up" | "down" | "range";
  label: string;
  strength: "strong" | "moderate" | "weak";
  score: number;
  phase: string;
  adx: number | null;
  trending: boolean;
  ema20: number;
  ema50: number;
  ema_words: string;
  swing_words: string;
  last_break: BreakEvent | null;
  protected: number | null;
  resume: number | null;
}

export interface TfRead {
  tf: "4H" | "1D" | "1H";
  price: number;
  atr: number;
  as_of: string;
  trend: TrendRead;
  pivots: Pivot[];
  events: BreakEvent[];
  trendlines: Partial<Record<"support" | "resistance" | "broken_support" | "broken_resistance", Trendline>>;
  zones: Zone[];
  levels: SRLevel[];
  bars: Bar4[];
  ema20: (number | null)[];
  ema50: (number | null)[];
}

export interface Factor {
  factor: string;
  tone: Tone;
  value: string;
  why: string;
  weight: number;
}

export interface Scenario {
  name: string;
  tone: "up" | "down" | "flat";
  text: string;
  trigger: string;
  invalidation: string;
}

export interface Note {
  ok: boolean;
  bias: string;
  score: number;
  factors: Factor[];
  agree_up: number;
  agree_down: number;
  summary: string;
  scenarios: Scenario[];
  watch: string[];
  event_risk: { date: string; event: string; time?: string | null }[];
  ranges: {
    atr_day: number | null;
    atr_4h: number | null;
    next_day_low: number | null;
    next_day_high: number | null;
    expiry_low: number | null;
    expiry_high: number | null;
    expiry: string | null;
  };
}

export interface FutFlow {
  source: string;
  expiry: string | null;
  price: number | null;
  price_chg: number | null;
  price_pct: number | null;
  oi: number | null;
  oi_prev: number | null;
  oi_chg: number | null;
  oi_pct: number | null;
  basis: number | null;
  basis_pct: number | null;
  label: string;
  tone: Tone;
  words: string;
}

export interface IntraFlow {
  window_min: number;
  price_chg: number;
  oi_chg: number;
  oi_pct: number;
  label: string;
  tone: Tone;
  words: string;
}

export interface StrikeRow {
  strike: number;
  ce_oi: number;
  ce_chg: number;
  pe_oi: number;
  pe_chg: number;
  ce_ltp: number | null;
  pe_ltp: number | null;
  ce_iv: number | null;
  pe_iv: number | null;
  ce_vol: number;
  pe_vol: number;
}

export interface ChainFlow {
  expiry: string;
  spot: number;
  atm: number;
  step: number;
  strikes: StrikeRow[];
  pcr: number | null;
  pcr_near: number | null;
  pcr_chg: number | null;
  ce_chg_near: number;
  pe_chg_near: number;
  net_writing: number;
  max_pain: number | null;
  atm_iv: number | null;
  iv_skew: number | null;
  call_wall: { strike: number; oi: number; chg: number } | null;
  put_wall: { strike: number; oi: number; chg: number } | null;
  top_call_writing: { strike: number; chg: number } | null;
  top_put_writing: { strike: number; chg: number } | null;
  top_call_unwinding: { strike: number; chg: number } | null;
  top_put_unwinding: { strike: number; chg: number } | null;
  straddle: number | null;
  range_low: number | null;
  range_high: number | null;
}

export interface Reason {
  tone: Tone;
  weight: number;
  title: string;
  text: string;
}

export interface FlowExplain {
  score: number;
  lean: "bullish" | "bearish" | "mixed";
  headline: string;
  reasons: Reason[];
}

export interface DeskIndex {
  label: string;
  price: number | null;
  change: number | null;
  change_pct: number | null;
  prev_close: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  structure: Partial<Record<"4H" | "1D" | "1H", TfRead | null>>;
  note: Note;
  flow: {
    futures: FutFlow | null;
    intraday: IntraFlow | null;
    chain: ChainFlow | null;
    explain: FlowExplain;
    samples: { t: string; fut: number; oi: number }[];
  };
  intraday: {
    vwap: number;
    or30: { high: number | null; low: number | null; complete: boolean };
    high: number;
    low: number;
    crosses: number;
    st15: string;
    atr5: number;
    last_t: string;
  } | null;
  watch: string[];
  trade_expiry: string | null;
  trade_expiry_note: string | null;
  /** The live re-plan (modules/replan.py) — the plan following today's 15-min structure. */
  replan?: Replan | null;
}

/* ── Live re-plan (modules/replan.py → live.py) ─────────────────────────── */

export type ReplanSide = "bull" | "bear";

export interface ReplanVersion {
  t_from: string;
  t_to?: string | null;
  /** what created it: "8:45 plan" | "break" | "BOS" | "CHoCH" | "entry" | "T1 hit" | "chop" | "missed" | exit reasons */
  source: string;
  side?: ReplanSide | "both" | null;
  trigger?: number;
  stop?: number;
  t1?: number;
  t2?: number | null;
  /** the level whose 15-min close beyond flips the plan */
  flip?: number | null;
  /** waiting | armed | no room | entered | T1 hit | missed | chop | closed — … */
  status: string;
  note?: string | null;
  text?: string | null;
  need_break?: boolean;
  plans?: { side: ReplanSide; trigger: number; stop: number; t1: number; t2: number | null }[];
}

export interface ReplanEvent {
  t: string;
  kind: "BOS" | "CHoCH" | "break";
  dir: "up" | "down";
  level: number;
  protect: number | null;
}

export interface ReplanTrade {
  side: ReplanSide;
  entry: number;
  stop: number;
  risk: number;
  t1: number | null;
  t2: number | null;
  fill_t: string;
  exit?: number | null;
  exit_t?: string | null;
  why?: string | null;
  pts?: number | null;
  r?: number | null;
  source: string;
  trigger: number;
  t1_hit?: boolean;
  pts_now?: number | null;
}

export interface Replan {
  /** waiting | watching | in trade | chop | done */
  state: string;
  summary: string | null;
  trend: number;
  flips: number;
  range: { high: number | null; low: number | null } | null;
  as_of: string;
  sl_buf: number | null;
  params: { tf: number; k: number; min_rr: number; max_flips: number | null };
  versions: ReplanVersion[];
  events: ReplanEvent[];
  trades: ReplanTrade[];
  open_trade: ReplanTrade | null;
  plan: Partial<ReplanVersion>;
  swings: { t: string; kind: "H" | "L"; price: number }[] | null;
}

export interface PartGroup {
  fut_long: number;
  fut_short: number;
  fut_net: number;
  fut_net_chg: number | null;
  long_pct: number | null;
  prev_long_pct: number | null;
  call_net: number;
  put_net: number;
  call_net_chg: number | null;
  put_net_chg: number | null;
}

export interface Participants {
  date: string;
  prev_date: string | null;
  groups: Partial<Record<"FII" | "Pro" | "Client" | "DII", PartGroup>>;
}

export interface ImpactEvent {
  date: string;
  event: string;
  time: string | null;
  impact: "HIGH" | "MEDIUM" | "LOW";
  market: string;
  why: string;
  caution: string;
  est: boolean;
  source: string | null;
  type: string;
  symbol?: string;
  note?: string | null;
  affects: string[];
  if_better: string;
  if_worse: string;
  status: "released" | "upcoming";
  reaction?:
    | { date: string; gap_pct: number; change_pct: number }
    | { nifty: { date: string; gap_pct: number; change_pct: number } | null; bank: { date: string; gap_pct: number; change_pct: number } | null }
    | null;
  verdict?: string | null;
  headlines?: { title: string; source: string; published: string | null; link?: string | null }[];
}

export interface EventsImpact {
  today: ImpactEvent[];
  upcoming: ImpactEvent[];
  recent: ImpactEvent[];
  as_of: string;
}

/* ── Paper trading ───────────────────────────────────────────────────────── */

export interface PaperSettings {
  capital: number;
  risk_per_trade_pct: number;
  daily_loss_limit_pct: number;
  max_trades_per_day: number;
  max_capital_per_trade_pct: number;
  instruments: IndexKey[];
  min_rr: number;
  lot_NIFTY: number;
  lot_BANKNIFTY: number;
  entry_start: string;
  entry_end: string;
  square_off: string;
  vix_max: number;
  start_date: string | null;
  strategies: string[] | null;
  /** strategy ids listed on the Settings page when it was saved (newer ones stay on) */
  strategies_known?: string[] | null;
  primary_strategy: string;
}

export interface StrategyMeta {
  id: string;
  name: string;
  style: "buy" | "sell";
  summary: string;
  rules: string[];
  best_in: string;
  target_rr: number;
}

export interface PaperTrade {
  id: string;
  date: string;
  key: IndexKey;
  side: "bull" | "bear" | "neutral";
  strategy: string;
  strategy_name?: string;
  account_fit?: { ok: boolean; why: string };
  legs?: { kind: "CE" | "PE"; strike: number; entry: number; sl: number; status: string; exit: number | null; mark: number }[];
  margin_needed?: number;
  setup: string;
  thesis?: string;
  why: string[];
  trend_4h: string | null;
  option: { name: string; strike: number; kind: "CE" | "PE" | "SS"; expiry: string; lot: number; qty: number; label: string; iv: number; delta: number };
  entry: { t: string; spot: number; premium: number; src: string; signal_t: string };
  stop: { spot: number | null; premium: number; initial_spot: number | null; hard_premium: number | null };
  target: { spot: number | null; premium: number; note: string };
  risk: { spot_pts: number | null; premium_pts: number; rupees: number; budget: number };
  rr: number | null;
  trail: "initial" | "breakeven" | "lock";
  status: "open" | "closed";
  mark: { t: string; spot: number; premium: number; src: string; pnl: number };
  mfe_spot: number;
  mae_spot: number;
  mfe_pnl: number;
  mae_pnl: number;
  exit: { t: string; spot: number; premium: number; src: string; reason: string } | null;
  pnl: { gross: number; charges: number; net: number; r: number } | null;
  result?: "win" | "loss" | "scratch";
  grade?: { grade: string; lesson: string };
  events: { t: string; text: string }[];
  strikes_tried?: { label: string; strike: number; ok: boolean; why: string; premium?: number; cost?: number; risk_rs?: number }[];
}

export interface PaperStats {
  trades: number;
  wins?: number;
  losses?: number;
  win_rate?: number;
  net?: number;
  equity: number;
  return_pct?: number;
  avg_win?: number | null;
  avg_loss?: number | null;
  profit_factor?: number | null;
  expectancy_r?: number | null;
  max_drawdown?: number;
  max_drawdown_pct?: number;
  best?: number;
  worst?: number;
  days?: number;
  green_days?: number;
  charges?: number;
  curve: { date: string; pnl: number; equity: number }[];
  by_setup?: Record<string, { trades: number; net: number; wins: number }>;
}

export interface LeaderRow {
  id: string;
  name: string;
  style: "buy" | "sell";
  best_in: string;
  equity: number;
  today: number;
  today_trades: number;
  status: string;
  open: { name: string; pnl: number } | null;
  trades: number;
  win_rate: number | null;
  net: number;
  profit_factor: number | null;
  expectancy_r: number | null;
  max_drawdown: number | null;
  avg_loss: number | null;
  worst: number | null;
  all: { trades: number; win_rate: number | null; net: number | null; profit_factor: number | null; expectancy_r: number | null; max_drawdown: number | null; avg_loss: number | null; avg_win: number | null };
  affordable: boolean;
}

export interface PaperBook {
  settings: PaperSettings;
  strategy: string;
  meta?: StrategyMeta;
  stats_all?: PaperStats;
  equity: number;
  date: string;
  equity_start: number;
  trades: PaperTrade[];
  skips: { t: string; key: IndexKey; setup: string; side: string; reason: string }[];
  log: { t: string; kind: string; text: string }[];
  day: {
    status: "waiting" | "active" | "in trade" | "stopped" | "closed";
    realised: number;
    realised_fit?: number;
    losses: number;
    reason: string | null;
    verdict?: { text: string; tone: "up" | "down" | "flat"; pnl: number; pct: number; trades: number; wins: number; losses: number };
  };
  entry_block?: string | null;
  stats: PaperStats;
}

/** live.py's paper section: the primary book's fields at top level + every book. */
export interface PaperDesk extends PaperBook {
  primary: string;
  books: Record<string, PaperBook>;
  leaderboard: LeaderRow[];
  catalog: StrategyMeta[];
}

/* ── Strategy lab (modules/lab.py) ───────────────────────────────────────── */

export interface LabRow {
  id: string;
  name: string;
  style: "buy" | "sell";
  best_in: string;
  summary: string;
  rules: string[];
  stats: PaperStats;
  stats_fit: PaperStats;
  fit_share: number | null;
  by_regime: Record<"trend" | "range" | "mixed", { trades: number; net: number; wins: number }>;
  recent: { trades: number; net: number; wins: number };
  by_index: Partial<Record<IndexKey, number>>;
  curve: number[];
  exits: Record<string, number>;
  sample: { id: string; date: string; key: IndexKey; setup: string; side: string; net: number; r: number; option: string; exit: string }[];
  affordable: boolean;
  skips: { reason: string; count: number }[];
}

export interface LabReport {
  ok: boolean;
  kind: "lab";
  generated_at: string;
  session_dates: string[];
  capital: number;
  regimes: Record<string, Partial<Record<IndexKey, { kind: "trend" | "range" | "mixed"; dir: "up" | "down"; body: number; range_atr: number | null; change_pct: number | null }>>>;
  strategies: LabRow[];
  market_now: {
    mix_last10: Record<"trend" | "range" | "mixed", number>;
    dominant: "trend" | "range" | "mixed";
    trend_share: number;
    range_share: number;
    trend_4h: Partial<Record<IndexKey, { label: string | null; phase: string | null; adx: number | null }>>;
  };
  findings: { title: string; text: string; tone?: "up" | "down" | "flat" }[];
  method: string;
}

export interface DeskPayload {
  kind: "desk";
  schema: number;
  generated_at: string;
  mode: "live" | "pre" | "eod";
  market_status: string | null;
  trade_date: string | null;
  indices: Partial<Record<IndexKey, DeskIndex>>;
  participants: Participants | null;
  cash: { fii_net_buy_sell: number | null; dii_net_buy_sell: number | null; date: string | null } | null;
  vix: { value: number | null; change_pct: number | null } | null;
  cues: { spx: number | null; gift: number | null };
  events: EventsImpact | null;
  paper: PaperDesk;
  trades?: PaperTrade[];
  history?: PaperTrade[] | null;
  run: { cycle: number; errors: string[]; leg: string | null; url: string | null };
  received_at?: string;
}
