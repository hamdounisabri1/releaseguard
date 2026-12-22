"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, Loader2, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { type Path, useForm } from "react-hook-form";
import { z } from "zod";

import { FormAlert, FormInput } from "@/components/forms/form-input";
import { ApiErrorState } from "@/components/states/api-error-state";
import { LoadingState } from "@/components/states/loading-state";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { fieldErrors } from "@/lib/form-errors";
import { ApiError } from "@/services/api";
import { meQueryKey } from "@/services/auth";
import {
  completeSetup,
  githubAppQueryKey,
  githubAppQueryOptions,
  parseManifestParams,
  sendManifestCallback,
  setupStatusQueryOptions,
  slugFromName,
  startManifest,
} from "@/services/setup";

const setupSchema = z.object({
  token: z.string().trim().min(1, "Enter the setup token."),
  workspace_name: z.string().trim().min(1, "Enter a workspace name.").max(100),
  workspace_slug: z
    .string()
    .regex(/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/, "Use lowercase letters, digits and hyphens."),
  admin_display_name: z.string().trim().min(1, "Enter your name.").max(100),
  admin_email: z
    .string()
    .trim()
    .refine((email) => /^[^@\s]+@[^@\s]+$/.test(email), "Enter a valid email address."),
  admin_password: z.string().min(12, "Use at least 12 characters."),
});

type SetupValues = z.infer<typeof setupSchema>;

const FIELDS: ReadonlySet<Path<SetupValues>> = new Set<Path<SetupValues>>([
  "token",
  "workspace_name",
  "workspace_slug",
  "admin_display_name",
  "admin_email",
  "admin_password",
]);

/** The message above the form for a failed setup; `null` when the error belongs to a field. */
export function setupErrorMessage(error: unknown, hasFieldErrors: boolean): string | null {
  if (!(error instanceof ApiError)) {
    return "Couldn't reach ReleaseGuard. Check your connection and try again.";
  }
  if (error.status === 403) {
    return "The setup token is wrong or already used. Copy it again from the backend's start-up output.";
  }
  if (error.status === 429) return error.message;
  if (error.status === 404) return "Setup is already done. Reload the page.";
  if (error.status === 422) return hasFieldErrors ? null : "Check the values and try again.";
  return "Setup isn't available right now. Try again in a moment.";
}

function Shell({
  title,
  description,
  children,
}: React.PropsWithChildren<{ title: string; description: string }>) {
  return (
    <Card className="w-full max-w-md">
      <CardHeader className="items-center text-center">
        <span className="mx-auto mb-2 flex size-10 items-center justify-center rounded-md bg-primary text-primary-foreground">
          <ShieldCheck aria-hidden="true" />
        </span>
        <CardTitle>
          <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        </CardTitle>
        <CardDescription>{description}</CardDescription>
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

function AccountForm({ onDone }: { onDone: () => void }) {
  const queryClient = useQueryClient();
  const [formError, setFormError] = useState<string | null>(null);
  const [slugEdited, setSlugEdited] = useState(false);
  const form = useForm<SetupValues>({
    resolver: zodResolver(setupSchema),
    mode: "onTouched",
    defaultValues: {
      token: "",
      workspace_name: "",
      workspace_slug: "",
      admin_display_name: "",
      admin_email: "",
      admin_password: "",
    },
  });
  const { errors } = form.formState;

  const create = useMutation({
    mutationFn: completeSetup,
    onSuccess: (me) => {
      queryClient.setQueryData(meQueryKey, me);
      queryClient.removeQueries({ queryKey: githubAppQueryKey });
      onDone();
    },
    onError: (error) => {
      const byField = fieldErrors(error, FIELDS);
      for (const [field, message] of byField) form.setError(field, { message });
      setFormError(setupErrorMessage(error, byField.length > 0));
      // The password is the one value not worth keeping on screen; everything else stays.
      form.setValue("admin_password", "");
    },
  });

  const nameField = form.register("workspace_name");
  const onSubmit = form.handleSubmit((values) => {
    setFormError(null);
    create.mutate(values);
  });

  return (
    <Shell
      title="Set up ReleaseGuard"
      description="Step 1 of 2: create your workspace and the first Admin."
    >
      <form noValidate onSubmit={onSubmit} className="flex flex-col gap-4">
        {formError ? <FormAlert id="setup-error">{formError}</FormAlert> : null}
        <FormInput
          id="token"
          label="Setup token"
          description="Printed once by the backend at start-up (see the install output)."
          autoComplete="off"
          spellCheck={false}
          error={errors.token}
          {...form.register("token")}
        />
        <FormInput
          id="workspace_name"
          label="Workspace name"
          error={errors.workspace_name}
          {...nameField}
          onChange={(event) => {
            void nameField.onChange(event);
            if (!slugEdited) {
              form.setValue("workspace_slug", slugFromName(event.target.value), {
                shouldValidate: form.formState.touchedFields.workspace_slug === true,
              });
            }
          }}
        />
        <FormInput
          id="workspace_slug"
          label="Workspace slug"
          description="Lowercase letters, digits and hyphens."
          spellCheck={false}
          error={errors.workspace_slug}
          {...form.register("workspace_slug", {
            onChange: () => setSlugEdited(true),
          })}
        />
        <FormInput
          id="admin_display_name"
          label="Your name"
          autoComplete="name"
          error={errors.admin_display_name}
          {...form.register("admin_display_name")}
        />
        <FormInput
          id="admin_email"
          label="Admin email"
          type="email"
          autoComplete="username"
          error={errors.admin_email}
          {...form.register("admin_email")}
        />
        <FormInput
          id="admin_password"
          label="Admin password"
          type="password"
          autoComplete="new-password"
          description="At least 12 characters."
          error={errors.admin_password}
          {...form.register("admin_password")}
        />
        <Button type="submit" className="h-10 w-full" disabled={create.isPending}>
          {create.isPending ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
          {create.isPending ? "Creating…" : "Create workspace"}
        </Button>
      </form>
    </Shell>
  );
}

/** Messages for the registration's `failure_reason` codes. */
export function failureMessage(reason: string | null): string {
  switch (reason) {
    case "code_expired":
      return "GitHub's one-hour code expired or was already used. Delete the App on GitHub if it was created, then start again.";
    case "conversion_failed":
      return "GitHub didn't accept the code, so the App's credentials weren't saved. Start again.";
    case "already_configured":
      return "An App is already configured, so this one wasn't saved.";
    case "encryption_key_missing":
      return "SECRETS_ENCRYPTION_KEY isn't set, so the credentials couldn't be stored.";
    case "conversion_in_progress":
      return "Another App registration is still running. Wait a moment, then start again.";
    default:
      return "The GitHub App couldn't be created. Start again.";
  }
}

function startErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "github_app_configured") return "A GitHub App is already configured.";
    if (error.code === "secrets_key_missing") return "SECRETS_ENCRYPTION_KEY isn't set.";
    if (error.code === "github_app_conversion_in_progress") {
      return "Another App registration is still running. Wait a moment, then try again.";
    }
    if (error.status === 403) return "Only an Admin can create the GitHub App.";
  }
  return "Couldn't start the GitHub App registration. Try again.";
}

/** Posts the manifest to GitHub as a real top-level form submission (GitHub answers with a redirect). */
function ManifestForm({
  post_url,
  state,
  manifest,
}: {
  post_url: string;
  state: string;
  manifest: unknown;
}) {
  const ref = useRef<HTMLFormElement>(null);
  useEffect(() => {
    ref.current?.submit();
  }, []);
  return (
    <form
      ref={ref}
      method="post"
      action={`${post_url}?state=${encodeURIComponent(state)}`}
      data-testid="manifest-form"
    >
      <input type="hidden" name="manifest" value={JSON.stringify(manifest)} />
      <p role="status" className="text-sm text-muted-foreground">
        Sending you to GitHub…
      </p>
    </form>
  );
}

/** Where the registration stands; shared by the wizard's step 2 and the callback page. */
function RegistrationView({ app }: { app: NonNullable<ReturnType<typeof useAppStatus>["data"]> }) {
  const registration = app.registration;
  if (registration?.status === "converting") {
    return (
      <p role="status" className="flex items-center gap-2 text-sm">
        <Loader2 aria-hidden="true" className="size-4 animate-spin" />
        GitHub created the App. Saving its credentials…
      </p>
    );
  }
  if (registration?.status === "succeeded" || (app.source && !app.available)) {
    return (
      <div className="flex flex-col gap-3">
        <p role="status" className="flex items-center gap-2 text-sm">
          <CircleCheck
            aria-hidden="true"
            className="size-4 text-emerald-600 dark:text-emerald-400"
          />
          {registration?.app_slug
            ? `GitHub App ${registration.app_slug} is ready.`
            : `A GitHub App is already configured (${app.source}).`}
        </p>
        <Button asChild>
          <Link href="/settings/github">Continue to Settings → GitHub</Link>
        </Button>
      </div>
    );
  }
  return null;
}

function useAppStatus(enabled = true) {
  return useQuery(githubAppQueryOptions(enabled));
}

function GitHubAppStep() {
  const status = useAppStatus();
  const [owner, setOwner] = useState<"personal" | "organization">("personal");
  const [organization, setOrganization] = useState("");
  const [organizationError, setOrganizationError] = useState<string | null>(null);
  const start = useMutation({ mutationFn: startManifest });

  if (status.isPending) return <LoadingState label="Checking the GitHub App…" rows={1} />;
  if (status.data === undefined) {
    return <ApiErrorState error={status.error} onRetry={() => void status.refetch()} />;
  }
  const app = status.data;
  const done = RegistrationView({ app });

  if (start.data) {
    return (
      <ManifestForm
        post_url={start.data.post_url}
        state={start.data.state}
        manifest={start.data.manifest}
      />
    );
  }
  if (done) return done;

  if (!app.available) {
    return (
      <FormAlert>
        {app.source
          ? `A GitHub App is already configured (${app.source}).`
          : "SECRETS_ENCRYPTION_KEY isn't set, so ReleaseGuard can't store a new App's credentials. Set it in the env file and restart."}
      </FormAlert>
    );
  }

  const failed = app.registration?.status === "failed" ? app.registration : null;
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const login = organization.trim();
    if (owner === "organization" && !/^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/.test(login)) {
      setOrganizationError("Enter the organization's GitHub login.");
      return;
    }
    setOrganizationError(null);
    start.mutate(owner === "organization" ? login : null);
  };

  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-4">
      {failed ? <FormAlert>{failureMessage(failed.failure_reason)}</FormAlert> : null}
      {start.isError ? <FormAlert>{startErrorMessage(start.error)}</FormAlert> : null}
      <fieldset className="flex flex-col gap-2 text-sm">
        <legend className="mb-1 font-medium">Who should own the App?</legend>
        <label className="flex items-center gap-2">
          <input
            type="radio"
            name="owner"
            checked={owner === "personal"}
            onChange={() => setOwner("personal")}
          />
          My personal GitHub account
        </label>
        <label className="flex items-center gap-2">
          <input
            type="radio"
            name="owner"
            checked={owner === "organization"}
            onChange={() => setOwner("organization")}
          />
          An organization
        </label>
      </fieldset>
      {owner === "organization" ? (
        <FormInput
          id="organization"
          label="Organization login"
          spellCheck={false}
          value={organization}
          onChange={(event) => setOrganization(event.target.value)}
          error={organizationError ? { type: "validate", message: organizationError } : undefined}
        />
      ) : null}
      <Button type="submit" disabled={start.isPending}>
        {start.isPending ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
        Create GitHub App
      </Button>
    </form>
  );
}

/** `/setup`: step 1 while setup is open, otherwise the GitHub App step. */
export function SetupWizard() {
  const status = useQuery(setupStatusQueryOptions());
  const [created, setCreated] = useState(false);

  if (status.isPending) {
    return (
      <div className="w-full max-w-md">
        <LoadingState label="Checking setup…" rows={2} />
      </div>
    );
  }
  const setupOpen = status.isSuccess && !created;
  if (setupOpen) {
    return <AccountForm onDone={() => setCreated(true)} />;
  }
  const done = created || (status.error instanceof ApiError && status.error.status === 404);
  if (!done) {
    return (
      <div className="w-full max-w-md">
        <ApiErrorState error={status.error} onRetry={() => void status.refetch()} />
      </div>
    );
  }
  return (
    <Shell
      title="Create the GitHub App"
      description="Step 2 of 2: ReleaseGuard registers its own GitHub App, so no keys are copied by hand."
    >
      <GitHubAppStep />
    </Shell>
  );
}

/** `/setup/github-app`: GitHub's redirect after the manifest; hands the code over once, then polls. */
export function GitHubAppCallback({ params }: { params: { get(name: string): string | null } }) {
  const parsed = parseManifestParams(params);
  const posted = useRef(false);
  const queryClient = useQueryClient();
  const [state, setState] = useState<"posting" | "sent" | { error: unknown }>(
    parsed.kind === "ready" ? "posting" : { error: null },
  );

  useEffect(() => {
    if (parsed.kind !== "ready" || posted.current) return;
    posted.current = true;
    sendManifestCallback(parsed.body).then(
      () => {
        void queryClient.invalidateQueries({ queryKey: githubAppQueryKey });
        setState("sent");
      },
      (error: unknown) => setState({ error }),
    );
  }, [parsed, queryClient]);

  const status = useAppStatus(state === "sent");

  let body: React.ReactNode;
  if (typeof state === "object") {
    const error = state.error;
    const message =
      parsed.kind !== "ready"
        ? "This page needs the link GitHub sends after the App is created. Start again from the setup page."
        : error instanceof ApiError && error.code === "invalid_manifest_state"
          ? "This link expired or was already used. Start again from the setup page."
          : error instanceof ApiError && error.status === 403
            ? "Only an Admin can finish creating the GitHub App."
            : startErrorMessage(error);
    body = <FormAlert>{message}</FormAlert>;
  } else if (state === "posting" || status.isPending) {
    body = <LoadingState label="Finishing the GitHub App…" rows={1} />;
  } else if (status.data === undefined) {
    body = <ApiErrorState error={status.error} onRetry={() => void status.refetch()} />;
  } else {
    const registration = status.data.registration;
    body =
      registration?.status === "failed" ? (
        <FormAlert>{failureMessage(registration.failure_reason)}</FormAlert>
      ) : (
        (RegistrationView({ app: status.data }) ?? (
          <LoadingState label="Finishing the GitHub App…" rows={1} />
        ))
      );
  }

  return (
    <Shell title="Create the GitHub App" description="ReleaseGuard is saving the new App.">
      {body}
      {typeof state === "object" || status.data?.registration?.status === "failed" ? (
        <Button asChild variant="outline" className="mt-4 w-full">
          <Link href="/setup">Back to setup</Link>
        </Button>
      ) : null}
    </Shell>
  );
}
