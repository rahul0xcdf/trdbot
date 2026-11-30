"use client";
import { useState } from "react";
import { useDesk } from "@/lib/client";
import type { ChainFlow, DeskIndex, FutFlow, Participants } from "@/lib/desk-types";
import { compact, num, pct } from "@/lib/format";
import type { IndexKey } from "@/lib/types";
import { DeskStamp, IndexSwitch, NoDesk, Stat } from "../desk/panels";
import { Chip, Empty, Explain, PageHeader, Panel, PanelHead, Segmented, Sparkline, Tag, ToneBar, clsx, toneOf } from "../ui";

const f0 = (x: number | null | undefined) => num(x, 0);
const sgn = (x: number | null | undefined) => (x == null ? "—" : `${x >= 0 ? "+" : "−"}${compact(Math.abs(x))}`);

export function FlowView() {
  const { desk, loaded, error } = useDesk();
  const [key, setKey] = useState<IndexKey>("NIFTY");
  const ix = desk?.indices?.[key];
  return (
    <>
      <PageHeader kicker="Order flow" title="Why the market is moving" right={desk ? <DeskStamp desk={desk} /> : null}>
        Who is buying, who is selling and where the big money is positioned — read from futures open interest, the option chain and NSE&apos;s participant data.
      </PageHeader>
      <div className="mb-4">
        <IndexSwitch value={key} onChange={setKey} />
      </div>
      {!desk || !ix ? (
        <NoDesk loaded={loaded} error={error} />
      ) : (
        <div className="flex flex-col gap-4 lg:gap-5">
          <TheRead ix={ix} />
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)] lg:gap-5">
            <FuturesCard ix={ix} />
            <StrikeLadder ch={ix.flow.chain} />
          </div>
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)] lg:gap-5">
            <ParticipantsCard p={desk.participants} />
            <CashCard desk={desk} />
          </div>
        </div>
      )}
    </>
  );
}

function TheRead({ ix }: { ix: DeskIndex }) {
  const ex = ix.flow.explain;
  if (!ex) return null;
  const t = toneOf(ex.score);
  return (
    <Panel>
      <PanelHead
        title="The read"
        right={
          <>
            <Chip tone={t === "neutral" ? "neutral" : t}>flow {ex.lean}</Chip>
            <Tag kind="engine">orderflow.py</Tag>
          </>
        }
      />
      <p className="px-4 text-base text-ink sm:px-5">{ex.headline}</p>
      <div className="px-4 pt-2 pb-3 sm:px-5">
        <ToneBar value={ex.score} />
        <div className="mt-1 flex justify-between text-2xs text-dim">
          <span>sellers in control</span>
          <span>score {ex.score >= 0 ? "+" : ""}{ex.score.toFixed(2)}</span>
          <span>buyers in control</span>
        </div>
      </div>
      <ul className="divide-y divide-line border-t border-line">
        {ex.reasons.map((r, i) => (
          <li key={i} className="flex gap-3 px-4 py-3 sm:px-5">
            <span
              className={clsx(
                "mt-1 grid size-5 shrink-0 place-items-center rounded-full text-[11px] font-bold",
                r.tone >= 0.25 ? "bg-up-muted text-up" : r.tone <= -0.25 ? "bg-down-muted text-down" : "bg-line text-dim",
              )}
            >
              {r.tone >= 0.25 ? "↑" : r.tone <= -0.25 ? "↓" : "·"}
            </span>
            <div className="min-w-0">
              <div className="text-sm font-medium">{r.title}</div>
              <div className="text-xs leading-relaxed text-ink-2">{r.text}</div>
            </div>
          </li>
        ))}
      </ul>
      <Explain title="Why “order flow” means positions in India">
        <p>
          NSE doesn&apos;t give a free tick-by-tick tape of who hit the bid or the ask, so Indian index traders read <b>positions</b> instead: how open interest (the
          number of open contracts) changes alongside price tells you whether new money is entering or old positions are being closed.
        </p>
        <p>
          Option <b>writers</b> (sellers) are mostly institutions with deep pockets. They sell puts where they think price will hold and calls where they think it will
          stall — so their positions show where the big money expects support and resistance.
        </p>
      </Explain>
    </Panel>
  );
}

const QUAD: { key: string; price: string; oi: string; tone: "up" | "down"; text: string }[] = [
  { key: "long buildup", price: "Price ↑", oi: "OI ↑", tone: "up", text: "New buyers entering — strongest bullish" },
  { key: "short covering", price: "Price ↑", oi: "OI ↓", tone: "up", text: "Shorts exiting — fast but can fade" },
  { key: "short buildup", price: "Price ↓", oi: "OI ↑", tone: "down", text: "New sellers entering — strongest bearish" },
  { key: "long unwinding", price: "Price ↓", oi: "OI ↓", tone: "down", text: "Longs exiting — weak, not fresh shorting" },
];

function FuturesCard({ ix }: { ix: DeskIndex }) {
  const f: FutFlow | null = ix.flow.futures;
  const intra = ix.flow.intraday;
  const oiSeries = (ix.flow.samples ?? []).map((s) => s.oi);
  return (
    <Panel>
      <PanelHead title="Futures positioning" sub={f?.source} right={<Tag kind="raw">NSE</Tag>} />
      {!f ? (
        <Empty title="Futures data unavailable right now." />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 px-4 sm:px-5">
            <Stat k="Futures price change" v={`${(f.price_chg ?? 0) >= 0 ? "+" : ""}${f0(f.price_chg)} pts`} sub={f.price_pct != null ? pct(f.price_pct) : undefined} tone={(f.price_chg ?? 0) >= 0 ? "up" : "down"} />
            <Stat k="Open interest change" v={sgn(f.oi_chg)} sub={f.oi_pct != null ? `${pct(f.oi_pct)} · total ${compact(f.oi)} contracts` : undefined} tone={(f.oi_chg ?? 0) >= 0 ? "up" : "down"} />
          </div>
          <div className="grid grid-cols-2 gap-2 px-4 pt-3 sm:px-5">
            {QUAD.map((q) => {
              const hit = f.label === q.key;
              return (
                <div
                  key={q.key}
                  className={clsx(
                    "rounded-xl border p-2.5 text-xs",
                    hit ? (q.tone === "up" ? "border-[#9cc29a80] bg-up-muted" : "border-[#e58c7a80] bg-down-muted") : "border-line text-dim",
                  )}
                >
                  <div className={clsx("font-semibold capitalize", hit ? (q.tone === "up" ? "text-up" : "text-down") : "")}>
                    {q.key}
                    {hit ? " ← now" : ""}
                  </div>
                  <div className="text-2xs">
                    {q.price} · {q.oi}
                  </div>
                  <div className="mt-0.5 text-2xs">{q.text}</div>
                </div>
              );
            })}
          </div>
          <p className="px-4 pt-3 text-sm text-ink-2 sm:px-5">{f.words}.</p>
          {intra ? (
            <div className="mx-4 mt-3 rounded-xl border border-line bg-card-2 p-3 sm:mx-5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium">Last {intra.window_min} minutes</span>
                <Chip tone={intra.tone > 0 ? "up" : intra.tone < 0 ? "down" : "neutral"}>{intra.label}</Chip>
              </div>
              <div className="mt-1 text-2xs text-dim">
                futures {intra.price_chg >= 0 ? "+" : ""}
                {f0(intra.price_chg)} pts · OI {pct(intra.oi_pct)}
              </div>
            </div>
          ) : null}
          {oiSeries.length > 2 ? (
            <div className="px-4 pt-3 sm:px-5">
              <div className="text-2xs text-dim">Futures OI through the day</div>
              <Sparkline data={oiSeries} width={320} height={36} className="w-full" />
            </div>
          ) : null}
          <div className="h-4" />
        </>
      )}
      <Explain>
        <p>
          Open interest (OI) is the number of futures contracts still open. Every new contract needs a new buyer <i>and</i> a new seller, so OI rising means fresh
          positions; OI falling means positions being closed. Combined with price direction it tells you <b>who is driving the move</b> — the four boxes above. OI
          is added up across all expiries so month-end rollovers don&apos;t fake a signal.
        </p>
      </Explain>
    </Panel>
  );
}

function StrikeLadder({ ch }: { ch: ChainFlow | null }) {
  const [mode, setMode] = useState<"chg" | "oi">("chg");
  if (!ch) {
    return (
      <Panel>
        <PanelHead title="Option writers by strike" />
        <Empty title="Option chain unavailable right now." />
      </Panel>
    );
  }
  const rows = [...ch.strikes].sort((a, b) => b.strike - a.strike);
  const val = (r: (typeof rows)[number], side: "ce" | "pe") => (mode === "chg" ? r[`${side}_chg`] : r[`${side}_oi`]);
  const max = Math.max(1, ...rows.flatMap((r) => [Math.abs(val(r, "ce")), Math.abs(val(r, "pe"))]));
  const bar = (v: number, side: "ce" | "pe") => (
    <div className={clsx("flex h-3.5 items-center", side === "pe" ? "justify-end" : "justify-start")}>
      <div
        className={clsx(
          "h-full rounded-sm",
          side === "pe" ? (v >= 0 ? "bg-up/80" : "border border-up/70 bg-transparent") : v >= 0 ? "bg-down/80" : "border border-down/70 bg-transparent",
        )}
        style={{ width: `${(Math.abs(v) / max) * 100}%`, minWidth: v ? 2 : 0 }}
      />
    </div>
  );
  return (
    <Panel>
      <PanelHead
        title="Option writers by strike"
        sub={`${new Date(ch.expiry + "T12:00:00+05:30").toLocaleDateString("en-IN", { day: "2-digit", month: "short" })} expiry · spot ${num(ch.spot)}`}
        right={<Segmented size="xs" value={mode} onChange={setMode} options={[{ value: "chg", label: "Today's change" }, { value: "oi", label: "Total OI" }]} />}
      />
      <div className="px-4 sm:px-5">
        <div className="grid grid-cols-[minmax(0,1fr)_64px_minmax(0,1fr)] gap-2 pb-1 text-2xs text-dim">
          <span className="text-right">PUTS (floor) ←</span>
          <span className="text-center">strike</span>
          <span>→ CALLS (ceiling)</span>
        </div>
        {rows.map((r) => {
          const atm = r.strike === ch.atm;
          return (
            <div key={r.strike} className={clsx("grid grid-cols-[minmax(0,1fr)_64px_minmax(0,1fr)] items-center gap-2 py-[3px]", atm && "rounded-md bg-accent-muted")}>
              <div title={`PE ${mode === "chg" ? "ΔOI" : "OI"} ${sgn(val(r, "pe"))}`}>{bar(val(r, "pe"), "pe")}</div>
              <span className={clsx("num text-center text-2xs", atm ? "font-semibold text-accent" : r.strike === ch.call_wall?.strike || r.strike === ch.put_wall?.strike ? "text-ink" : "text-dim")}>
                {f0(r.strike)}
              </span>
              <div title={`CE ${mode === "chg" ? "ΔOI" : "OI"} ${sgn(val(r, "ce"))}`}>{bar(val(r, "ce"), "ce")}</div>
            </div>
          );
        })}
        <div className="mt-1 text-2xs text-dim">Filled bar = OI added (writing) · hollow bar = OI removed (unwinding) · amber row = at the money</div>
      </div>
      <div className="grid grid-cols-2 gap-3 px-4 pt-4 pb-4 sm:grid-cols-3 sm:px-5">
        <Stat k="PCR (all strikes)" v={ch.pcr ?? "—"} sub={`near the money ${ch.pcr_near ?? "—"}`} />
        <Stat k="Max pain" v={f0(ch.max_pain)} sub="expiry tends to drift here" />
        <Stat k="ATM IV" v={ch.atm_iv != null ? `${ch.atm_iv}%` : "—"} sub={ch.iv_skew != null ? `put skew ${ch.iv_skew > 0 ? "+" : ""}${ch.iv_skew}` : undefined} />
        <Stat k="Call wall" v={f0(ch.call_wall?.strike)} sub={ch.call_wall ? `${compact(ch.call_wall.oi)} OI` : undefined} tone="down" />
        <Stat k="Put wall" v={f0(ch.put_wall?.strike)} sub={ch.put_wall ? `${compact(ch.put_wall.oi)} OI` : undefined} tone="up" />
        <Stat k="Straddle range" v={ch.range_low ? `${f0(ch.range_low)}–${f0(ch.range_high)}` : "—"} sub={ch.straddle ? `±${f0(ch.straddle)} by expiry` : undefined} />
      </div>
      <Explain>
        <p>
          Each row is a strike price. <b>Put</b> bars (left, green) show where traders sold puts — they expect price to stay <i>above</i> that strike, so heavy put
          writing is a floor. <b>Call</b> bars (right, red) show call selling — a ceiling. &quot;Today&apos;s change&quot; shows where positions were added or closed
          today, which matters more than the total.
        </p>
        <p>
          <b>PCR</b> = put OI ÷ call OI (above ~1.2 supportive, below ~0.7 capping). <b>Max pain</b> = the strike where option buyers lose the most at expiry.{" "}
          <b>IV</b> = implied volatility, how expensive options are; a positive put skew means traders pay extra for downside protection.
        </p>
      </Explain>
    </Panel>
  );
}

function ParticipantsCard({ p }: { p: Participants | null }) {
  const order = ["FII", "Pro", "Client", "DII"] as const;
  const who: Record<string, string> = { FII: "Foreign institutions", Pro: "Prop / broker desks", Client: "Retail & HNI", DII: "Domestic institutions" };
  return (
    <Panel>
      <PanelHead
        title="Who holds what"
        sub={p ? `NSE participant-wise OI · ${new Date(p.date + "T12:00:00+05:30").toLocaleDateString("en-IN", { day: "2-digit", month: "short" })} (end of day)` : undefined}
        right={<Tag kind="raw">NSE</Tag>}
      />
      {!p ? (
        <Empty title="Participant data unavailable." />
      ) : (
        <div className="overflow-x-auto px-4 pb-2 sm:px-5">
          <table className="w-full min-w-[520px] text-sm">
            <thead>
              <tr className="text-left text-2xs text-dim">
                <th className="py-1.5 font-medium">Who</th>
                <th className="py-1.5 font-medium">Index futures</th>
                <th className="py-1.5 text-right font-medium">Net (Δ)</th>
                <th className="py-1.5 text-right font-medium">Calls net (Δ)</th>
                <th className="py-1.5 text-right font-medium">Puts net (Δ)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {order.map((g) => {
                const r = p.groups[g];
                if (!r) return null;
                return (
                  <tr key={g}>
                    <td className="py-2">
                      <div className="font-medium">{g}</div>
                      <div className="text-2xs text-dim">{who[g]}</div>
                    </td>
                    <td className="py-2">
                      <div className="flex items-center gap-2">
                        <div className="h-1.5 w-24 overflow-hidden rounded-full bg-down/60">
                          <div className="h-full bg-up" style={{ width: `${r.long_pct ?? 0}%` }} />
                        </div>
                        <span className="num text-xs">{r.long_pct ?? "—"}% long</span>
                      </div>
                      {r.prev_long_pct != null ? <div className="num text-2xs text-dim">prev {r.prev_long_pct}%</div> : null}
                    </td>
                    <td className="num py-2 text-right text-xs">
                      {sgn(r.fut_net)}
                      <div className={clsx("text-2xs", (r.fut_net_chg ?? 0) >= 0 ? "text-up" : "text-down")}>{sgn(r.fut_net_chg)}</div>
                    </td>
                    <td className="num py-2 text-right text-xs">
                      {sgn(r.call_net)}
                      <div className={clsx("text-2xs", (r.call_net_chg ?? 0) >= 0 ? "text-up" : "text-down")}>{sgn(r.call_net_chg)}</div>
                    </td>
                    <td className="num py-2 text-right text-xs">
                      {sgn(r.put_net)}
                      <div className={clsx("text-2xs", (r.put_net_chg ?? 0) >= 0 ? "text-down" : "text-up")}>{sgn(r.put_net_chg)}</div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <Explain>
        <p>
          After every session NSE publishes how many index futures and options contracts each group holds long and short. <b>FIIs</b> are the group that moves the
          index; when they are very short (say under 30% long), any rally forces them to buy back — which is why short-covering rallies are sharp.
        </p>
        <p>
          <b>Net</b> = long minus short contracts; (Δ) is the change from the session before. For options, a positive &quot;Puts net&quot; means they <i>own</i> puts
          (protection / bearish bets); negative means they <i>sold</i> puts (bullish).
        </p>
      </Explain>
    </Panel>
  );
}

function CashCard({ desk }: { desk: NonNullable<ReturnType<typeof useDesk>["desk"]> }) {
  const c = desk.cash;
  return (
    <Panel>
      <PanelHead title="Cash market flows" sub={c?.date ?? undefined} right={<Tag kind="raw">NSE</Tag>} />
      <div className="grid grid-cols-2 gap-3 px-4 pb-4 sm:px-5">
        <Stat k="FII / FPI net" v={c?.fii_net_buy_sell != null ? `₹${num(c.fii_net_buy_sell, 0)} cr` : "—"} tone={(c?.fii_net_buy_sell ?? 0) >= 0 ? "up" : "down"} />
        <Stat k="DII net" v={c?.dii_net_buy_sell != null ? `₹${num(c.dii_net_buy_sell, 0)} cr` : "—"} tone={(c?.dii_net_buy_sell ?? 0) >= 0 ? "up" : "down"} />
        <Stat k="India VIX" v={desk.vix?.value ?? "—"} sub={desk.vix?.change_pct != null ? pct(desk.vix.change_pct) : undefined} />
        <Stat k="GIFT Nifty / S&P 500" v={desk.cues?.gift != null ? pct(desk.cues.gift) : "—"} sub={desk.cues?.spx != null ? `S&P ${pct(desk.cues.spx)}` : undefined} />
      </div>
      <Explain>
        <p>
          FIIs (foreign investors) and DIIs (Indian mutual funds, insurers) buying or selling shares in the cash market. Big FII selling usually pressures the index
          unless DIIs absorb it. VIX is the market&apos;s fear gauge — higher means bigger expected swings and pricier options.
        </p>
      </Explain>
    </Panel>
  );
}
