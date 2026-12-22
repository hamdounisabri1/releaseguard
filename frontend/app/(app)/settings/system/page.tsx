import type { Metadata } from "next";

import { SystemStatusSettings } from "@/components/settings/system-status";

export const metadata: Metadata = { title: "System status" };

export default function SystemSettingsPage() {
  return <SystemStatusSettings />;
}
