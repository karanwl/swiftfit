"use client";





















import type { ReactNode } from "react";
import { Providers } from "@/components/providers";

export default function SessionLayout({ children }: { children: ReactNode }) {
  return <Providers>{children}</Providers>;
}
