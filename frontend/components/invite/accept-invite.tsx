"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import { CircleCheck, Loader2, ShieldCheck } from "lucide-react";
import { useState, useSyncExternalStore } from "react";
import { type Path, useForm } from "react-hook-form";
import { z } from "zod";

import { signOut } from "@/components/auth/account-menu";
import { FormAlert, FormInput } from "@/components/forms/form-input";
import { LoadingState } from "@/components/states/loading-state";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { fieldErrors } from "@/lib/form-errors";
import { ApiError } from "@/services/api";
import { acceptInvite } from "@/services/members";

const inviteSchema = z
  .object({
    display_name: z.string().trim().min(1, "Enter your name.").max(100),
    password: z.string().min(12, "Use at least 12 characters.").max(1024),
    confirm_password: z.string(),
  })
  .refine((values) => values.password === values.confirm_password, {
    message: "The passwords don't match.",
    path: ["confirm_password"],
  });

type InviteValues = z.infer<typeof inviteSchema>;

const FIELDS: ReadonlySet<Path<InviteValues>> = new Set<Path<InviteValues>>([
  "display_name",
  "password",
]);

/** The message above the form for a failed accept; `null` when the error belongs to a field. */
export function inviteErrorMessage(error: unknown, hasFieldErrors: boolean): string | null {
  if (!(error instanceof ApiError)) {
    return "Couldn't reach ReleaseGuard. Check your connection and try again.";
  }
  if (error.code === "invalid_invite") {
    return "This invite link has expired or was already used. Ask your Admin for a new one.";
  }
  if (error.status === 422) return hasFieldErrors ? null : "Check the values and try again.";
  return "Your account couldn't be created. Try again in a moment.";
}

/** The token from `#<token>`; `""` for a missing or malformed one. */
export function inviteToken(hash: string): string {
  const token = hash.replace(/^#/, "");
  return /^[A-Za-z0-9_-]{1,200}$/.test(token) ? token : "";
}

function subscribeToHash(onChange: () => void) {
  window.addEventListener("hashchange", onChange);
  return () => window.removeEventListener("hashchange", onChange);
}

/** `location.hash`, or `null` while rendering on the server, which never sees a fragment. */
function useHash(): string | null {
  return useSyncExternalStore<string | null>(
    subscribeToHash,
    () => window.location.hash,
    () => null,
  );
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
      {children ? <CardContent>{children}</CardContent> : null}
    </Card>
  );
}

/**
 * The way to the login page. `/login` sends a signed-in browser straight to the dashboard, so an
 * Admin's open session would swallow the new member's sign-in: end it first.
 */
function SignInButton() {
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);

  async function onClick() {
    setPending(true);
    setFailed(false);
    if (await signOut()) return;
    setPending(false);
    setFailed(true);
  }

  return (
    <>
      {failed ? (
        <FormAlert id="sign-in-error">
          Couldn&apos;t open the sign-in page. Check your connection and try again.
        </FormAlert>
      ) : null}
      <Button type="button" className="h-10 w-full" disabled={pending} onClick={onClick}>
        {pending ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
        Sign in
      </Button>
      <p className="text-xs text-muted-foreground">
        Anyone signed in to ReleaseGuard in this browser is signed out first.
      </p>
    </>
  );
}

function AccountForm({ token }: { token: string }) {
  const [formError, setFormError] = useState<string | null>(null);
  const form = useForm<InviteValues>({
    resolver: zodResolver(inviteSchema),
    mode: "onTouched",
    defaultValues: { display_name: "", password: "", confirm_password: "" },
  });
  const { errors } = form.formState;

  const accept = useMutation({
    mutationFn: acceptInvite,
    gcTime: 0,
    onError: (error) => {
      const byField = fieldErrors(error, FIELDS);
      for (const [field, message] of byField) form.setError(field, { message });
      setFormError(inviteErrorMessage(error, byField.length > 0));
      form.setValue("password", "");
      form.setValue("confirm_password", "");
    },
  });

  const onSubmit = form.handleSubmit(({ display_name, password }) => {
    setFormError(null);
    accept.mutate({ token, display_name, password });
  });

  if (accept.data) {
    return (
      <Shell title="Your account is ready" description="One step left: sign in.">
        <div className="flex flex-col items-center gap-4 text-center">
          <p role="status" className="flex items-center gap-2 text-sm">
            <CircleCheck aria-hidden="true" className="size-4 shrink-0 text-emerald-600" />
            <span>You can now sign in as {accept.data.email}.</span>
          </p>
          <SignInButton />
        </div>
      </Shell>
    );
  }

  return (
    <Shell title="Join ReleaseGuard" description="Choose your name and password.">
      <form noValidate onSubmit={onSubmit} className="flex flex-col gap-4">
        {formError ? <FormAlert id="invite-error">{formError}</FormAlert> : null}
        <FormInput
          id="display_name"
          label="Your name"
          autoComplete="name"
          error={errors.display_name}
          {...form.register("display_name")}
        />
        <FormInput
          id="password"
          label="Password"
          type="password"
          autoComplete="new-password"
          description="At least 12 characters."
          error={errors.password}
          {...form.register("password")}
        />
        <FormInput
          id="confirm_password"
          label="Confirm password"
          type="password"
          autoComplete="new-password"
          error={errors.confirm_password}
          {...form.register("confirm_password")}
        />
        <Button type="submit" className="h-10 w-full" disabled={accept.isPending}>
          {accept.isPending ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
          {accept.isPending ? "Creating…" : "Create account"}
        </Button>
      </form>
    </Shell>
  );
}

/** The page behind an invite link. The token stays in the fragment, so no server or log sees it. */
export function AcceptInvite() {
  const hash = useHash();
  if (hash === null) return <LoadingState label="Opening your invite…" />;

  const token = inviteToken(hash);
  if (!token) {
    return (
      <Shell
        title="This link is incomplete"
        description="Copy the whole invite link, including the part after #, or ask your Admin for a new one."
      />
    );
  }
  // Keyed: another link opened in the same tab starts with a clean form.
  return <AccountForm key={token} token={token} />;
}
