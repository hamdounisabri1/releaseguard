"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Loader2 } from "lucide-react";
import { useState } from "react";
import { Controller, type Path, useForm } from "react-hook-form";
import { z } from "zod";

import { environmentLabel } from "@/components/environments/environment-labels";
import { changedFields } from "@/components/environments/environment-settings-form";
import { FormAlert, FormInput } from "@/components/forms/form-input";
import { PermissionDenied } from "@/components/states/permission-denied";
import { Button } from "@/components/ui/button";
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSet,
} from "@/components/ui/field";
import { Switch } from "@/components/ui/switch";
import { fieldErrors } from "@/lib/form-errors";
import { ApiError } from "@/services/api";
import { applicationsQueryKey, type Environment } from "@/services/applications";
import { environmentQueryKey, updateEnvironment } from "@/services/environments";

function whole(min: number, max: number) {
  return z
    .number({ error: "Enter a number." })
    .int("Use a whole number.")
    .min(min, `Use ${min} or more.`)
    .max(max, `Use ${max} or less.`);
}

// The bounds of `EnvironmentPolicyUpdate`; the backend checks again. `promote_from` is "" for none.
const policySchema = z.object({
  policy: z.object({
    requires_approval: z.boolean(),
    require_comment: z.boolean(),
    rollback_requires_approval: z.boolean(),
    auto_deploy_on_release: z.boolean(),
    min_approvals: whole(1, 5),
    approval_ttl_hours: whole(1, 168),
    promote_from_environment_id: z.string(),
  }),
});

type PolicyValues = z.infer<typeof policySchema>;
type PolicyField = Path<PolicyValues>;
type PolicyFlat = PolicyValues["policy"];

const FIELDS: ReadonlySet<PolicyField> = new Set<PolicyField>([
  "policy.requires_approval",
  "policy.require_comment",
  "policy.rollback_requires_approval",
  "policy.auto_deploy_on_release",
  "policy.min_approvals",
  "policy.approval_ttl_hours",
  "policy.promote_from_environment_id",
]);

function toValues(env: Environment): PolicyValues {
  const p = env.policy;
  return {
    policy: {
      requires_approval: p.requires_approval,
      require_comment: p.require_comment,
      rollback_requires_approval: p.rollback_requires_approval,
      auto_deploy_on_release: p.auto_deploy_on_release,
      min_approvals: p.min_approvals,
      approval_ttl_hours: p.approval_ttl_hours,
      promote_from_environment_id: p.promote_from_environment_id ?? "",
    },
  };
}

function saveErrorMessage(error: unknown, hasFieldErrors: boolean): string | null {
  if (!(error instanceof ApiError)) {
    return "Couldn't reach ReleaseGuard. Check your connection and try again.";
  }
  if (error.status === 422) return hasFieldErrors ? null : "Check the highlighted fields.";
  if (error.status === 404) return "This environment no longer exists.";
  if (error.status === 409) return error.message;
  return "The policy couldn't be saved. Try again in a moment.";
}

type EnvironmentPolicyFormProps = {
  environment: Environment;
  /** The application's other environments: the choices for "Promote from". */
  siblings: Environment[];
};

const SWITCHES: Array<{
  field:
    | "requires_approval"
    | "require_comment"
    | "rollback_requires_approval"
    | "auto_deploy_on_release";
  label: string;
  description: string;
}> = [
  {
    field: "requires_approval",
    label: "Require approval",
    description: "A deployment waits for a reviewer before it is dispatched.",
  },
  {
    field: "require_comment",
    label: "Require a comment on decisions",
    description: "Reviewers must explain every approval or rejection.",
  },
  {
    field: "rollback_requires_approval",
    label: "Require approval for rollbacks",
    description: "A rollback to an earlier release goes through the same approval.",
  },
  {
    field: "auto_deploy_on_release",
    label: "Deploy new releases automatically",
    description: "A release registered by CI is requested here without a person starting it.",
  },
];

/** Approval policy of one environment (Admin only; a 403 on save switches to `PermissionDenied`). */
export function EnvironmentPolicyForm({ environment, siblings }: EnvironmentPolicyFormProps) {
  const queryClient = useQueryClient();
  const [formError, setFormError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [baseline, setBaseline] = useState(() => toValues(environment).policy);
  const form = useForm<PolicyValues>({
    resolver: zodResolver(policySchema),
    defaultValues: { policy: baseline },
  });
  const save = useMutation({
    mutationFn: (changes: Partial<PolicyFlat>) => {
      const { promote_from_environment_id: from, ...rest } = changes;
      return updateEnvironment(environment.id, {
        policy: from === undefined ? rest : { ...rest, promote_from_environment_id: from || null },
      });
    },
    onSuccess: async (updated) => {
      queryClient.setQueryData(environmentQueryKey(updated.id), updated);
      const next = toValues(updated);
      setBaseline(next.policy);
      form.reset(next);
      setSaved(true);
      await queryClient.invalidateQueries({ queryKey: applicationsQueryKey });
    },
    onError: (error) => {
      const byField = fieldErrors(error, FIELDS);
      for (const [field, message] of byField) form.setError(field, { message });
      // `invalid_policy` has no `loc`: a wrong or cyclic "promote from".
      if (error instanceof ApiError && error.status === 422 && error.code === "invalid_policy") {
        form.setError("policy.promote_from_environment_id", { message: error.message });
        setFormError(null);
        return;
      }
      setFormError(saveErrorMessage(error, byField.length > 0));
    },
  });

  if (save.error instanceof ApiError && save.error.status === 403) {
    return <PermissionDenied what="change the approval policy" />;
  }

  const onSubmit = form.handleSubmit((values) => {
    setFormError(null);
    setSaved(false);
    const changes = changedFields<PolicyFlat>(baseline, values.policy);
    if (Object.keys(changes).length === 0) return;
    save.mutate(changes);
  });
  const { errors, isDirty } = form.formState;
  const number = { type: "number", inputMode: "numeric", step: 1 } as const;
  const promoteError = errors.policy?.promote_from_environment_id;

  return (
    <form
      noValidate
      onSubmit={onSubmit}
      aria-describedby={formError ? "policy-error" : undefined}
      className="max-w-2xl"
    >
      <FieldGroup>
        {formError ? <FormAlert id="policy-error">{formError}</FormAlert> : null}
        <FieldSet>
          <FieldLegend>Approval policy</FieldLegend>
          {SWITCHES.map(({ field, label, description }) => (
            <Controller
              key={field}
              control={form.control}
              name={`policy.${field}`}
              render={({ field: control }) => (
                <Field orientation="horizontal">
                  <Switch
                    id={`policy-${field}`}
                    checked={control.value}
                    onCheckedChange={control.onChange}
                    onBlur={control.onBlur}
                    ref={control.ref}
                  />
                  <div className="flex flex-col gap-1">
                    <FieldLabel htmlFor={`policy-${field}`}>{label}</FieldLabel>
                    <FieldDescription>{description}</FieldDescription>
                  </div>
                </Field>
              )}
            />
          ))}
          <div className="grid gap-4 sm:grid-cols-2">
            <FormInput
              id="policy-min-approvals"
              label="Approvals needed"
              description="Reviewers who must approve (1–5)."
              error={errors.policy?.min_approvals}
              {...number}
              {...form.register("policy.min_approvals", { valueAsNumber: true })}
            />
            <FormInput
              id="policy-ttl"
              label="Request expires after (hours)"
              description="A request nobody decides by then expires (1–168)."
              error={errors.policy?.approval_ttl_hours}
              {...number}
              {...form.register("policy.approval_ttl_hours", { valueAsNumber: true })}
            />
          </div>
          <Field data-invalid={promoteError ? true : undefined}>
            <FieldLabel htmlFor="policy-promote-from">Promote from</FieldLabel>
            <select
              id="policy-promote-from"
              aria-invalid={promoteError ? true : undefined}
              aria-describedby={[
                "policy-promote-from-description",
                promoteError ? "policy-promote-from-error" : null,
              ]
                .filter(Boolean)
                .join(" ")}
              className="h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 aria-invalid:border-destructive"
              {...form.register("policy.promote_from_environment_id")}
            >
              <option value="">None</option>
              {siblings.map((sibling) => (
                <option key={sibling.id} value={sibling.id}>
                  {environmentLabel(sibling.environment_type)}
                </option>
              ))}
            </select>
            <FieldDescription id="policy-promote-from-description">
              A release must have succeeded in this environment before it can be requested here.
            </FieldDescription>
            <FieldError id="policy-promote-from-error" errors={[promoteError]} />
          </Field>
        </FieldSet>
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" disabled={save.isPending || !isDirty}>
            {save.isPending ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
            {save.isPending ? "Saving…" : "Save policy"}
          </Button>
          <p role="status" className="flex items-center gap-1.5 text-sm text-muted-foreground">
            {saved && !isDirty ? (
              <>
                <CheckCircle2 aria-hidden="true" className="size-4 text-emerald-600" />
                Policy saved.
              </>
            ) : null}
          </p>
        </div>
      </FieldGroup>
    </form>
  );
}
