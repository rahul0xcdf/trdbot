/** Stock options radar (modules/stocks.py → kind "stocks"). Loose by design: every layer is best-effort. */

export type Side = "up" | "down";
export type Liq = "A" | "B" | "C";

export interface Flow {
  label: string;
  tone: number;
  words: string;
  price_pct: number | null;
  oi_pct: number | null;
  oi?: number | null;
  oi_chg?: number | null;
  live?: boolean;
  rollover?: boolean;
}

export interface OptLeg {
  close: number | null;
  oi: number | null;
  vol: number | null;
}

export interface OptFlow {
  expiry: string;
  pcr: number | null;
  ce_oi: number | null;
  pe_oi: number | null;
  ce_oi_chg: number | null;
  pe_oi_chg: number | null;
  writers: number | null;
  call_wall: number | null;
  put_wall: number | null;
  atm: number | null;
  lot: number;
  ce: OptLeg | null;
  pe: OptLeg | null;
  volume: number | null;
  atm_volume: number | null;
  premium_cr: number | null;
  liquidity: Liq;
  liq_words: string;
}

export interface Tech {
  price: number;
  change_pct: number | null;
  rsi: number | null;
  ema20: number | null;
  ema50: number | null;
  ema200: number | null;
  atr_pct: number | null;
  structure: string | null;
  adx: number | null;
  ret_1w: number | null;
  ret_1m: number | null;
  ret_3m: number | null;
  mom_12_1: number | null;
  rs_1w: number | null;
  rs_1m: number | null;
  hi20: number | null;
  lo20: number | null;
  hi5: number | null;
  lo5: number | null;
  hi52: number | null;
  lo52: number | null;
  buyers_pct: number | null;
  rvol: number | null;
  last_move_pct: number | null;
  avg_volume: number | null;
  spark: (number | null)[];
}

export interface Layer {
  v: number | null;
  text: string;
}

export interface Idea {
  kind: "CE" | "PE";
  strike: number;
  expiry: string;
  premium: number | null;
  lot: number;
  lot_cost: number | null;
  oi: number | null;
  vol: number | null;
  invalid: number | null;
  invalid_words: string;
  event_warning?: string;
}

export interface NewsItem {
  title: string;
  source: string | null;
  link: string | null;
  date: string | null;
}

export interface Filing {
  date: string;
  what: string;
  text: string;
  link: string | null;
}

export interface StockDetail {
  symbol: string;
  name: string;
  sector: string | null;
  banned: boolean;
  event: { date: string; what: string } | null;
  filings: Filing[];
  tech: Tech;
  fut: { day: Flow | null; week: Flow | null };
  opt: OptFlow | null;
  deliv: { pct: number; avg: number | null; date: string } | null;
  news: NewsItem[];
  news_tone: { v: number; source: "ai" | "keywords"; n: number } | null;
  ai: { why: string; catalyst: string; risk: string } | null;
  layers: Record<string, Layer>;
  month: { score: number; ranks: Record<string, number> } | null;
  why_month: string | null;
  move: { label: string | null; tone: "good" | "ok" | "warn" | "bad"; text: string } | null;
  ideas: Partial<Record<"month" | "news", Idea | null>>;
}

export interface UniverseRow {
  symbol: string;
  sector: string | null;
  price: number;
  chg: number | null;
  w: number | null;
  m: number | null;
  month: number | null;
  fut: string | null;
  fut_oi: number | null;
  fut5: string | null;
  buyers: number | null;
  rvol: number | null;
  deliv: number | null;
  deliv_avg: number | null;
  pcr: number | null;
  liq: Liq | null;
  prem_cr: number | null;
  lot: number | null;
  atm_cost: number | null;
  banned: boolean;
  event: string | null;
}

export interface TrackSummary {
  periods: number;
  from: string;
  to: string;
  spread_avg: number | null;
  spread_pos_pct: number | null;
  up_excess: number | null;
  down_excess: number | null;
  up_rose_pct: number | null;
  down_fell_pct: number | null;
  up_beat_pct: number | null;
  down_lagged_pct: number | null;
  by_third: { from: string; to: string; spread_avg: number | null; spread_pos_pct: number | null }[];
}

/* ── Event playbook (modules/event_playbook.py) ─────────────────────────── */

export interface PlaybookGroup {
  /** sector key, "stock" (the reporting company) or "ai" (an AI-read story) */
  theme: string;
  label: string;
  stocks: string[];
}

export interface PlaybookCase {
  name: string;
  summary: string;
  up: PlaybookGroup[];
  down: PlaybookGroup[];
  /** the AI's read of the headlines; null = no read (never guessed) */
  likely: "likely" | "possible" | "unlikely" | null;
}

export interface PlaybookEvent {
  id: string;
  date: string;
  time: string | null;
  event: string;
  type: string;
  symbol?: string;
  impact: "HIGH" | "MEDIUM" | "LOW";
  est: boolean;
  focus: string;
  cases: PlaybookCase[];
  expect: string | null;
}

export interface PlaybookStory {
  topic: string;
  when: string | null;
  focus: string | null;
  cases: PlaybookCase[];
}

export interface Playbook {
  events: PlaybookEvent[];
  stories: PlaybookStory[];
  ai: boolean;
  as_of: string;
  model?: string;
}

export interface StockRadar {
  kind: "stocks";
  schema: number;
  ok: true;
  generated_at: string;
  session: string;
  as_of: { prices: string | null; prices_live: boolean; fo: string; fo_compare: string | null; delivery: string | null; ban: string | null; live_oi: boolean };
  market: {
    nifty_1w: number | null;
    nifty_1m: number | null;
    nifty: number | null;
    up_1w: number;
    total: number;
    eligible: number;
    buildup: Record<string, number>;
    sectors: { sector: string; rs_1w: number | null; n: number }[];
    theme: string | null;
  };
  lists: Record<"month" | "week" | "news", Record<Side, string[]>>;
  stocks: Record<string, StockDetail>;
  universe: UniverseRow[];
  events: { symbol: string; date: string; what: string }[];
  playbook?: Playbook | null;
  banned: string[];
  rollover: boolean;
  track: { generated_at: string; test_dates: number; month_model: TrackSummary | null; week_movers: TrackSummary | null; note: string } | null;
  ai_model: string | null;
  news_checked: number;
  runtime_s: number;
  received_at?: string;
}
