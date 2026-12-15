import { CandlestickChart, Cpu, Globe2, Home, Wallet } from "lucide-react";

/**
 * The classic site: five pages. Today / Chart / Trades come from the engine (the same data as the terminal and
 * Telegram); Markets holds stocks, global, sectors and the watchlist. Options, order flow, signals, reports,
 * news and settings live in the terminal.
 * `primary` items sit in the desktop top bar; `tab` items in the mobile tab bar.
 */
export const NAV = [
  { href: "/", label: "Today", icon: Home, primary: true, tab: true },
  { href: "/charts", label: "Chart", icon: CandlestickChart, primary: true, tab: true },
  { href: "/paper", label: "Trades", icon: Wallet, primary: true, tab: true },
  { href: "/markets", label: "Markets", icon: Globe2, primary: true, tab: true },
  { href: "/terminal", label: "Terminal", icon: Cpu, primary: true, tab: true },
] as const;

export type NavItem = (typeof NAV)[number];
export const isActive = (href: string, path: string) => (href === "/" ? path === "/" : path.startsWith(href));
