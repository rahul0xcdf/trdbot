import type { ReactNode } from "react";
import { TermShell } from "@/components/term/TermShell";

export const metadata = { title: "Terminal" };

export default function TerminalLayout({ children }: { children: ReactNode }) {
  return <TermShell>{children}</TermShell>;
}
