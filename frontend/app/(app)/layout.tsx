"use client";

import { AuthGuard } from "@/components/auth-guard";
import { Shell } from "@/components/shell";
import { Providers } from "@/components/providers";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <Providers>
      <AuthGuard>
        <Shell>{children}</Shell>
      </AuthGuard>
    </Providers>
  );
}
