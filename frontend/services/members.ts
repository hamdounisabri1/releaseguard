import { queryOptions } from "@tanstack/react-query";

import { api, unwrap } from "@/services/api";
import type { components } from "@/types/api";

export type Member = components["schemas"]["MemberOut"];
export type MemberPage = components["schemas"]["Page_MemberOut_"];
export type MemberInviteCreate = components["schemas"]["MemberInviteCreate"];
export type MemberInvite = components["schemas"]["MemberInviteOut"];
export type InviteAccept = components["schemas"]["InviteAccept"];
export type InviteAccepted = components["schemas"]["InviteAccepted"];
type Role = components["schemas"]["Role"];

export const MEMBERS_PAGE_SIZE = 100;

export const membersQueryKey = ["workspace", "members"] as const;

/** The first page of the workspace's members (Admin). */
export const membersQueryOptions = queryOptions({
  queryKey: membersQueryKey,
  queryFn: (): Promise<MemberPage> =>
    unwrap(
      api.GET("/api/v1/workspace/members", {
        params: { query: { page: 1, page_size: MEMBERS_PAGE_SIZE } },
      }),
    ),
});

/** A one-time invite link. The response is the only place the link appears: don't cache it. */
export function inviteMember(body: MemberInviteCreate): Promise<MemberInvite> {
  return unwrap(api.POST("/api/v1/workspace/members", { body }));
}

export function updateMemberRole(memberId: string, role: Role): Promise<Member> {
  return unwrap(
    api.PATCH("/api/v1/workspace/members/{member_id}", {
      params: { path: { member_id: memberId } },
      body: { role },
    }),
  );
}

export async function removeMember(memberId: string): Promise<void> {
  await unwrap(
    api.DELETE("/api/v1/workspace/members/{member_id}", {
      params: { path: { member_id: memberId } },
    }),
  );
}

/** Creates the account behind an invite link. No session is created: the member signs in next. */
export function acceptInvite(body: InviteAccept): Promise<InviteAccepted> {
  return unwrap(api.POST("/api/v1/invites/accept", { body }));
}
