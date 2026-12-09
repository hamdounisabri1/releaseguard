"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CircleAlert, Loader2 } from "lucide-react";
import { useState } from "react";

import { DeploymentStatusBadge } from "@/components/deployments/deployment-status-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/services/api";
import { approvalsQueryKey, decideDeployment } from "@/services/approvals";

const LOCKED: Record<string, string> = {
  approval_expired: "Expired",
  approval_stale: "Stale: request it again",
  not_awaiting_approval: "No longer waiting",
};

/** Comment plus Approve / Reject. Render only for roles that may decide (the API still checks). */
export function ApprovalDecision({ deploymentId }: { deploymentId: string }) {
  const queryClient = useQueryClient();
  const [comment, setComment] = useState("");
  const decide = useMutation({
    mutationFn: (decision: "approve" | "reject") =>
      decideDeployment(deploymentId, { decision, comment: comment.trim() || null }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: approvalsQueryKey }),
        queryClient.invalidateQueries({ queryKey: ["deployments"] }),
      ]);
    },
  });

  if (decide.isSuccess) {
    return (
      <div role="status" className="flex items-center gap-2 text-sm">
        Decision recorded <DeploymentStatusBadge status={decide.data.deployment.status} />
      </div>
    );
  }

  const error = decide.error instanceof ApiError ? decide.error : null;
  const locked = error && error.status === 409 ? LOCKED[error.code] : undefined;
  if (locked) return <Badge variant="outline">{locked}</Badge>;

  const commentError = error?.status === 422 && error.code === "comment_required";
  let alert: string | null = null;
  if (decide.isError && !commentError) {
    alert =
      error?.status === 403 || error?.status === 409
        ? error.message
        : "The decision couldn't be recorded. Try again in a moment.";
  }
  const id = `comment-${deploymentId}`;

  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor={id}>Comment</Label>
      <Textarea
        id={id}
        maxLength={1000}
        value={comment}
        aria-invalid={commentError || undefined}
        aria-describedby={commentError ? `${id}-error` : undefined}
        onChange={(event) => setComment(event.target.value)}
      />
      {commentError && (
        <p id={`${id}-error`} className="text-sm text-destructive">
          A comment is required for this decision.
        </p>
      )}
      {alert && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive"
        >
          <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>{alert}</span>
        </div>
      )}
      <div className="flex gap-2">
        <Button disabled={decide.isPending} onClick={() => decide.mutate("approve")}>
          {decide.isPending && <Loader2 aria-hidden="true" className="animate-spin" />}
          Approve
        </Button>
        <Button
          variant="outline"
          disabled={decide.isPending}
          onClick={() => decide.mutate("reject")}
        >
          Reject
        </Button>
      </div>
    </div>
  );
}
