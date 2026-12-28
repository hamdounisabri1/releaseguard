"use client";

import { Check, Copy } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { Application, Environment } from "@/services/applications";
import type { DeployMethod } from "@/services/connection";

type Shell = "bash" | "powershell";
type Step = { title: string; text?: string; commands?: Record<Shell, string> };

function same(command: string): Record<Shell, string> {
  return { bash: command, powershell: command };
}

/** The numbered manual steps (the deploy target's secrets stay manual, ADR-0008). */
export function manualSteps(
  application: Pick<Application, "repository_owner" | "repository_name">,
  deployMethod: DeployMethod,
  environments: Pick<Environment, "environment_type">[],
): Step[] {
  const repo = `${application.repository_owner}/${application.repository_name}`;
  const steps: Step[] = [];
  if (deployMethod === "ssh_compose") {
    steps.push(
      {
        title: "Generate a deploy key",
        text: "Make a key pair used only for this application.",
        commands: same("ssh-keygen -t ed25519 -f releaseguard_deploy -N ''"),
      },
      {
        title: "Add the public key on the host",
        text: "Append releaseguard_deploy.pub to ~/.ssh/authorized_keys of the deploy user on each host.",
      },
    );
    for (const env of environments) {
      const name = env.environment_type;
      steps.push({
        title: `Set the ${name} variables and secrets`,
        text: `Host, user, private key and known hosts for the ${name} environment.`,
        commands: {
          bash: [
            `gh variable set DEPLOY_HOST --env ${name} --repo ${repo}`,
            `gh variable set DEPLOY_USER --env ${name} --repo ${repo}`,
            `gh secret set DEPLOY_SSH_KEY --env ${name} --repo ${repo} < releaseguard_deploy`,
            `ssh-keyscan -H <host> | gh secret set DEPLOY_KNOWN_HOSTS --env ${name} --repo ${repo}`,
          ].join("\n"),
          powershell: [
            `gh variable set DEPLOY_HOST --env ${name} --repo ${repo}`,
            `gh variable set DEPLOY_USER --env ${name} --repo ${repo}`,
            `Get-Content -Raw releaseguard_deploy | gh secret set DEPLOY_SSH_KEY --env ${name} --repo ${repo}`,
            `ssh-keyscan -H <host> | gh secret set DEPLOY_KNOWN_HOSTS --env ${name} --repo ${repo}`,
          ].join("\n"),
        },
      });
    }
  } else {
    steps.push({
      title: "Replace the marked deploy step",
      text: "After merging the setup pull request, edit .github/workflows/deploy.yml and replace the marked step with your own deployment. Keep the digest and deployment_id checks.",
    });
  }
  steps.push({
    title: "Add the register job to your CI",
    text: "Copy the register job from the setup pull request's description into your CI workflow, so each build registers its release.",
  });
  return steps;
}

export function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
  };
  return (
    <div className="flex items-center gap-2">
      <Button type="button" variant="outline" size="sm" onClick={() => void copy()}>
        {state === "copied" ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
        Copy
      </Button>
      <span role="status" className="text-xs text-muted-foreground">
        {state === "copied" ? "Copied" : state === "failed" ? "Copy failed, select the text" : ""}
      </span>
    </div>
  );
}

function Commands({ commands }: { commands: Record<Shell, string> }) {
  return (
    <Tabs defaultValue="bash">
      <TabsList>
        <TabsTrigger value="bash">bash</TabsTrigger>
        <TabsTrigger value="powershell">PowerShell</TabsTrigger>
      </TabsList>
      {(["bash", "powershell"] as const).map((shell) => (
        <TabsContent key={shell} value={shell} className="flex flex-col gap-2">
          <pre className="overflow-x-auto rounded-md border bg-muted p-3 text-xs">
            <code>{commands[shell]}</code>
          </pre>
          <CopyButton text={commands[shell]} />
        </TabsContent>
      ))}
    </Tabs>
  );
}

export function ManualSteps({
  application,
  deployMethod,
  environments,
}: {
  application: Pick<Application, "repository_owner" | "repository_name">;
  deployMethod: DeployMethod;
  environments: Pick<Environment, "environment_type">[];
}) {
  const steps = manualSteps(application, deployMethod, environments);
  return (
    <section className="flex flex-col gap-3" aria-label="Manual steps">
      <h3 className="text-sm font-medium">Manual steps</h3>
      <ol className="flex list-decimal flex-col gap-4 pl-5">
        {steps.map((step) => (
          <li key={step.title} className="flex flex-col gap-2 text-sm">
            <span className="font-medium">{step.title}</span>
            {step.text ? <span className="text-muted-foreground">{step.text}</span> : null}
            {step.commands ? <Commands commands={step.commands} /> : null}
          </li>
        ))}
      </ol>
    </section>
  );
}
