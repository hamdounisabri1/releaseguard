import type { Metadata } from "next";

import { SignedInAs } from "@/components/auth/signed-in-as";
import { Dashboard } from "@/components/dashboard/dashboard";

export const metadata: Metadata = { title: "Dashboard" };

export default function DashboardPage() {
  return (
    <>
      <section className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight">Dashboard</h1>
        <SignedInAs />
      </section>
      <Dashboard />
    </>
  );
}
