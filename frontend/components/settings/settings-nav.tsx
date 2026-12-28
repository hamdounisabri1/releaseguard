"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Suspense } from "react";

import { cn } from "@/lib/utils";

const TABS = [
  { href: "/settings/members", label: "Members" },
  { href: "/settings/github", label: "GitHub" },
  { href: "/settings/system", label: "System" },
] as const;

function Tabs({ active }: { active?: string }) {
  return (
    <nav aria-label="Settings sections" className="flex gap-1 border-b">
      {TABS.map((tab) => {
        const current = active === tab.href;
        return (
          <Link
            key={tab.href}
            href={tab.href}
            aria-current={current ? "page" : undefined}
            className={cn(
              "-mb-px border-b-2 px-3 py-2 text-sm font-medium",
              current
                ? "border-primary text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {tab.label}
          </Link>
        );
      })}
    </nav>
  );
}

function ActiveTabs() {
  return <Tabs active={usePathname()} />;
}

/** Links between the Settings sections; `usePathname()` sits behind Suspense (frontend.md). */
export function SettingsNav() {
  return (
    <Suspense fallback={<Tabs />}>
      <ActiveTabs />
    </Suspense>
  );
}
