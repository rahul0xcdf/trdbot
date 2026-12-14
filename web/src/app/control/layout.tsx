import type { ReactNode } from "react";
import { TermShell } from "@/components/term/TermShell";

export const metadata = { title: "Engine Control" };

export default function ControlLayout({ children }: { children: ReactNode }) {
  return <TermShell>{children}</TermShell>;
}
