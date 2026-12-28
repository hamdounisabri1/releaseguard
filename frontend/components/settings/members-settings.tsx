"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, UserPlus } from "lucide-react";
import { useState } from "react";

import { CopyButton } from "@/components/applications/connect-manual-steps";
import { FormAlert } from "@/components/forms/form-input";
import { ApiErrorState } from "@/components/states/api-error-state";
import { LoadingState } from "@/components/states/loading-state";
import { PermissionDenied } from "@/components/states/permission-denied";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Field, FieldError, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { fieldErrors } from "@/lib/form-errors";
import { formatDateTime, formatDateTimeZone } from "@/lib/format";
import { can } from "@/lib/permissions";
import { ApiError } from "@/services/api";
import { meQueryKey, meQueryOptions, type Role, roleLabel } from "@/services/auth";
import {
  inviteMember,
  type Member,
  membersQueryKey,
  membersQueryOptions,
  removeMember,
  updateMemberRole,
} from "@/services/members";

const ROLES: readonly Role[] = ["admin", "reviewer", "developer", "viewer"];

const INVITE_FIELDS: ReadonlySet<"email" | "role"> = new Set(["email", "role"] as const);

export function memberErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Couldn't reach ReleaseGuard. Check your connection and try again.";
  }
  if (error.status === 403) return "Your role in this workspace doesn't allow managing members.";
  if (error.status === 404) return "This person is no longer a member. Reload the page.";
  if (error.status === 409) return error.message;
  if (error.status === 422) return "Check the values and try again.";
  return "That didn't work. Try again in a moment.";
}

function RoleSelect({
  id,
  value,
  onChange,
}: {
  id: string;
  value: Role;
  onChange: (role: Role) => void;
}) {
  return (
    <Field>
      <FieldLabel htmlFor={id}>Role</FieldLabel>
      <select
        id={id}
        value={value}
        onChange={(event) => onChange(event.target.value as Role)}
        className="h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
      >
        {ROLES.map((role) => (
          <option key={role} value={role}>
            {roleLabel(role)}
          </option>
        ))}
      </select>
    </Field>
  );
}

function InviteDialog() {
  const [open, setOpen] = useState(false);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("developer");
  // gcTime 0: the response holds the one-time link, which must not stay in the mutation cache.
  const invite = useMutation({ mutationFn: inviteMember, gcTime: 0 });
  const emailError =
    invite.error instanceof ApiError && invite.error.code === "already_member"
      ? invite.error.message
      : fieldErrors(invite.error, INVITE_FIELDS).find(([field]) => field === "email")?.[1];

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        // Closing while the request is pending would lose the link it is about to return.
        if (!next && invite.isPending) return;
        setOpen(next);
        if (!next) {
          invite.reset();
          setEmail("");
          setRole("developer");
        }
      }}
    >
      <DialogTrigger asChild>
        <Button>
          <UserPlus aria-hidden="true" />
          Invite member
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Invite member</DialogTitle>
          <DialogDescription>
            {invite.data
              ? `Send this link to ${invite.data.email}. They appear in the list once they accept it.`
              : "You get a one-time link to send them. They choose their own name and password."}
          </DialogDescription>
        </DialogHeader>
        {invite.data ? (
          <div className="flex min-w-0 flex-col gap-3">
            <Field>
              <FieldLabel htmlFor="invite-link">
                Invite link for a {roleLabel(invite.data.role)}
              </FieldLabel>
              <Input
                id="invite-link"
                readOnly
                value={invite.data.invite_url}
                onFocus={(event) => event.target.select()}
              />
            </Field>
            <CopyButton text={invite.data.invite_url} />
            <p className="text-sm text-muted-foreground">
              <span className="font-medium text-foreground">This link is shown only once.</span> It
              works once, until {formatDateTimeZone(invite.data.expires_at)}. Inviting the same
              email again replaces it.
            </p>
          </div>
        ) : (
          <form
            id="invite-form"
            noValidate
            className="flex flex-col gap-4"
            onSubmit={(event) => {
              event.preventDefault();
              invite.mutate({ email: email.trim(), role });
            }}
          >
            {invite.isError && !emailError ? (
              <FormAlert>{memberErrorMessage(invite.error)}</FormAlert>
            ) : null}
            <Field data-invalid={emailError ? true : undefined}>
              <FieldLabel htmlFor="invite-email">Email</FieldLabel>
              <Input
                id="invite-email"
                type="email"
                autoComplete="off"
                value={email}
                aria-invalid={emailError ? true : undefined}
                aria-describedby={emailError ? "invite-email-error" : undefined}
                onChange={(event) => setEmail(event.target.value)}
              />
              {emailError ? <FieldError id="invite-email-error">{emailError}</FieldError> : null}
            </Field>
            <RoleSelect id="invite-role" value={role} onChange={setRole} />
          </form>
        )}
        {invite.data ? null : (
          <DialogFooter>
            <Button type="submit" form="invite-form" disabled={invite.isPending || !email.trim()}>
              {invite.isPending ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
              Create invite link
            </Button>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** Refreshes the list after a change; your own change also changes what `/auth/me` says. */
function useRefreshMembers(self: boolean) {
  const queryClient = useQueryClient();
  return async () => {
    if (self) await queryClient.invalidateQueries({ queryKey: meQueryKey });
    await queryClient.invalidateQueries({ queryKey: membersQueryKey });
  };
}

function ChangeRoleDialog({ member, self }: { member: Member; self: boolean }) {
  const [open, setOpen] = useState(false);
  const [role, setRole] = useState<Role>(member.role);
  const refresh = useRefreshMembers(self);
  const change = useMutation({
    mutationFn: () => updateMemberRole(member.id, role),
    onSuccess: async () => {
      setOpen(false);
      await refresh();
    },
  });

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && change.isPending) return;
        setOpen(next);
        setRole(member.role);
        if (!next) change.reset();
      }}
    >
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" aria-label={`Change role of ${member.display_name}`}>
          Change role
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Change the role of {member.display_name}</DialogTitle>
          <DialogDescription>
            {self
              ? "This is your own account. With any role but Admin you lose Admin access at once."
              : "The new role applies to their next request."}
          </DialogDescription>
        </DialogHeader>
        {change.isError ? <FormAlert>{memberErrorMessage(change.error)}</FormAlert> : null}
        <RoleSelect id={`role-${member.id}`} value={role} onChange={setRole} />
        <DialogFooter>
          <Button disabled={change.isPending} onClick={() => change.mutate()}>
            {change.isPending ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function RemoveMemberButton({ member, self }: { member: Member; self: boolean }) {
  const [open, setOpen] = useState(false);
  const refresh = useRefreshMembers(self);
  const remove = useMutation({
    mutationFn: () => removeMember(member.id),
    onSuccess: async () => {
      setOpen(false);
      await refresh();
    },
  });

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (!next && remove.isPending) return;
        setOpen(next);
        if (!next) remove.reset();
      }}
    >
      <AlertDialogTrigger asChild>
        <Button variant="outline" size="sm" aria-label={`Remove ${member.display_name}`}>
          Remove
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Remove {member.display_name}?</AlertDialogTitle>
          <AlertDialogDescription>
            {self
              ? "This is your own account. You are signed out and lose access to this workspace."
              : "They are signed out and lose access to this workspace. Their name stays in the history."}
          </AlertDialogDescription>
        </AlertDialogHeader>
        {remove.isError ? <FormAlert>{memberErrorMessage(remove.error)}</FormAlert> : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={remove.isPending}>Cancel</AlertDialogCancel>
          {/* A plain button, not AlertDialogAction: that one closes the dialog before the request ends. */}
          <Button variant="destructive" disabled={remove.isPending} onClick={() => remove.mutate()}>
            {remove.isPending ? <Loader2 aria-hidden="true" className="animate-spin" /> : null}
            Remove member
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

function MembersTable({ members, myId }: { members: Member[]; myId: string }) {
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Name</TableHead>
          <TableHead>Email</TableHead>
          <TableHead>Role</TableHead>
          <TableHead>Joined</TableHead>
          <TableHead>
            <span className="sr-only">Actions</span>
          </TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {members.map((member) => {
          const self = member.id === myId;
          return (
            <TableRow key={member.id}>
              <TableCell className="font-medium">
                <span className="flex items-center gap-2">
                  {member.display_name}
                  {self ? <Badge variant="secondary">You</Badge> : null}
                </span>
              </TableCell>
              <TableCell>{member.email}</TableCell>
              <TableCell>{roleLabel(member.role)}</TableCell>
              <TableCell>{formatDateTime(member.joined_at)}</TableCell>
              <TableCell>
                <div className="flex justify-end gap-2">
                  <ChangeRoleDialog member={member} self={self} />
                  <RemoveMemberButton member={member} self={self} />
                </div>
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

/** Settings → Members: who is in the workspace, their roles and invite links (Admin). */
export function MembersSettings() {
  const meQuery = useQuery(meQueryOptions);
  const me = meQuery.data;
  const allowed = can(me?.role, "manage_workspace");
  const members = useQuery({ ...membersQueryOptions, enabled: allowed });
  const denied =
    (me && !allowed) || (members.error instanceof ApiError && members.error.status === 403);

  let body: React.ReactNode;
  if (denied) {
    body = <PermissionDenied what="manage members" />;
  } else if (me === undefined && meQuery.error) {
    body = <ApiErrorState error={meQuery.error} onRetry={() => void meQuery.refetch()} />;
  } else if (members.data === undefined && members.error) {
    body = <ApiErrorState error={members.error} onRetry={() => void members.refetch()} />;
  } else if (me === undefined || members.data === undefined) {
    body = <LoadingState label="Loading members…" />;
  } else {
    const { items, total } = members.data;
    body = (
      <div className="flex flex-col gap-3">
        <MembersTable members={items} myId={me.user.id} />
        {total > items.length ? (
          <p className="text-sm text-muted-foreground">
            Showing the first {items.length} of {total} members.
          </p>
        ) : null}
        {total === 1 ? (
          <p className="text-sm text-muted-foreground">
            You are the only member. Invite a Reviewer so that someone else can approve your
            deployments.
          </p>
        ) : null}
      </div>
    );
  }

  return (
    <>
      <section className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="text-2xl font-semibold tracking-tight">Members</h1>
          <p className="text-sm text-muted-foreground">
            Who can use this workspace, and what their role lets them do.
          </p>
        </div>
        {allowed && !denied ? <InviteDialog /> : null}
      </section>
      {body}
    </>
  );
}
