import type { NextConfig } from "next";

/**
 * Classic site = 5 pages (Today · Chart · Trades · Markets · Terminal). The detail pages the
 * classic site used to have now live in the terminal; every old URL redirects to its new home.
 */
const MOVED: [string, string][] = [
  ["/desk", "/"],
  ["/setups", "/"],
  ["/markets/:symbol", "/charts"],
  ["/stocks", "/markets"],
  ["/global", "/markets?tab=global"],
  ["/sectors", "/markets?tab=sectors"],
  ["/watchlist", "/markets?tab=watchlist"],
  ["/chart", "/charts"],
  ["/trades", "/paper"],
  ["/flow", "/terminal/flow"],
  ["/options", "/terminal/options"],
  ["/report", "/terminal/reports"],
  ["/reports", "/terminal/reports"],
  ["/history", "/terminal/reports"],
  ["/history/:id", "/terminal/reports"],
  ["/calendar", "/terminal/news"],
  ["/news", "/terminal/news"],
  ["/performance", "/terminal/performance"],
  ["/settings", "/terminal/settings"],
  ["/engine", "/control"],
];

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  devIndicators: false,
  async redirects() {
    return MOVED.map(([source, destination]) => ({ source, destination, permanent: false }));
  },
};

export default nextConfig;
