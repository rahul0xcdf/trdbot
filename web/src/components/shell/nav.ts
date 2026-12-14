import {
  Activity,
  BarChart3,
  ChartNoAxesCombined,
  CalendarDays,
  CandlestickChart,
  Cpu,
  Gauge,
  Globe2,
  FileBarChart,
  History,
  Home,
  Layers,
  Newspaper,
  Radar,
  SlidersHorizontal,
  Star,
  Target,
  Wallet,
  Waves,
} from "lucide-react";

/** `primary` items sit in the desktop top bar; `tab` items in the mobile tab bar. */
export const NAV = [
  { href: "/", label: "Today", icon: Home, primary: true, tab: true },
  { href: "/terminal", label: "Terminal", icon: Cpu, primary: true },
  { href: "/engine", label: "Engine", icon: Cpu },
  { href: "/desk", label: "Desk", icon: Radar, primary: true, tab: true },
  { href: "/paper", label: "Paper", icon: Wallet, primary: true, tab: true },
  { href: "/flow", label: "Flow", icon: Waves, primary: true, tab: true },
  { href: "/stocks", label: "Stocks", icon: ChartNoAxesCombined, primary: true, tab: true },
  { href: "/report", label: "Report", icon: FileBarChart, primary: true },
  { href: "/calendar", label: "Events", icon: CalendarDays, primary: true },
  { href: "/setups", label: "Plan", icon: Target, primary: true, tab: true },
  { href: "/charts", label: "Charts", icon: CandlestickChart },
  { href: "/options", label: "Options", icon: Layers },
  { href: "/markets", label: "Markets", icon: Activity },
  { href: "/news", label: "News", icon: Newspaper },
  { href: "/global", label: "Global", icon: Globe2 },
  { href: "/sectors", label: "Sectors", icon: BarChart3 },
  { href: "/history", label: "History", icon: History },
  { href: "/performance", label: "Performance", icon: Gauge },
  { href: "/watchlist", label: "Watchlist", icon: Star },
  { href: "/settings", label: "Settings", icon: SlidersHorizontal },
] as const;

export type NavItem = (typeof NAV)[number];
export const isActive = (href: string, path: string) => (href === "/" ? path === "/" : path.startsWith(href));
