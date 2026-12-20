"use client";

import { useSearchParams } from "next/navigation";

import { GitHubAppCallback } from "@/components/setup/setup-wizard";

export function GitHubAppCallbackPage() {
  return <GitHubAppCallback params={useSearchParams()} />;
}
