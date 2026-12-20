import { api } from "./api";

export interface DashboardProjectSummary {
  id: string;
  name: string;
  slug: string;
  role: string;
  frozen?: boolean;
}

export type ActivityKind = "ai" | "studio" | "compile" | "audit";
export type ActivityFilter = "all" | ActivityKind;

export interface ActivityItem {
  id: string | number;
  kind: ActivityKind;
  title: string;
  status: string;
  detail: string;
  actor: string;
  project: null | { id: string; name: string };
  created: string;
}

export interface DashboardOverview {
  user: {
    id: string;
    name: string;
    staff: boolean;
    identities: string[];
  };
  plan_name: string;
  counts: {
    projects: number;
    owned_projects: number;
    releases: number;
    asset_count: number;
    storage_bytes: number;
    active_api_keys: number;
    invites_total: number;
    invites_available: number;
    project_invites_active: number;
    recent_activity_count: number;
    members_count: number;
  };
  projects: DashboardProjectSummary[];
  recent_activity: ActivityItem[];
}

export interface DashboardSettings {
  public_id: string;
  display_name: string;
  staff: boolean;
  identities: string[];
  providers: string[];
  projects: DashboardProjectSummary[];
}

export interface DashboardActivityResponse {
  kind: ActivityFilter;
  limit: number;
  total: number;
  items: ActivityItem[];
}

export type ApiKeyScope = "read" | "write" | "studio" | "build" | "publish";

export interface ApiKeyItem {
  id: string;
  name: string;
  key_prefix: string;
  scopes: string[];
  created: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked: boolean;
  active: boolean;
}

export interface CreatedApiKey extends ApiKeyItem {
  secret: string;
}

export interface CreateApiKeyPayload {
  name: string;
  scopes: ApiKeyScope[];
  days?: number | null;
}

export type MemberRole = "owner" | "creator";

export interface MemberItem {
  id: number;
  user_id: string;
  name: string;
  role: MemberRole;
  is_self: boolean;
  identities: string[];
}

export interface MemberProjectGroup {
  id: string;
  name: string;
  slug: string;
  my_role: MemberRole;
  can_manage: boolean;
  owner_count: number;
  members: MemberItem[];
}

export interface DashboardMembersResponse {
  projects: MemberProjectGroup[];
}

export type InviteStatus = "active" | "revoked" | "expired" | "exhausted";

export interface RegistrationInvite {
  id: number;
  code_prefix: string;
  note: string;
  default_name: string;
  initial_role: "" | MemberRole;
  max_uses: number;
  used_count: number;
  remaining_uses: number;
  enabled: boolean;
  expired: boolean;
  status: InviteStatus;
  expires_at: string | null;
  created: string;
  created_by: string | null;
}

export interface CreatedRegistrationInvite extends RegistrationInvite {
  code: string;
}

export interface CreateRegistrationInvitePayload {
  code?: string;
  max_uses?: number;
  days?: number | null;
  default_name?: string;
  initial_role?: "" | MemberRole;
  note?: string;
}

export interface ProjectInviteItem {
  id: string;
  project_id: string;
  project_name: string;
  recipient_name: string;
  expires: string | null;
  revoked: boolean;
  accepted: boolean;
  active: boolean;
  created: string;
}

export interface DashboardInvitesResponse {
  can_manage_registration_invites: boolean;
  registration_invites: RegistrationInvite[];
  project_invites: ProjectInviteItem[];
}

export interface DashboardUsage {
  storage: {
    bytes: number;
    asset_count: number;
  };
  releases: {
    count: number;
  };
  jobs: {
    ai_push_total: number;
    ai_push_today: number;
    ai_push_daily_limit: number;
    image_jobs_total: number;
    image_jobs_today: number;
    image_daily_limit: number;
    builds_total: number;
    builds_today: number;
  };
  api_keys: {
    total: number;
    active: number;
  };
  invites: {
    total: number;
    used: number;
    available_uses: number;
    can_manage: boolean;
  };
}

export interface BillingSubscription {
  id: string | number;
  product_id: string;
  plan_interval: string;
  state: string;
  started_at: string | null;
  expires_at: string | null;
  auto_renewing: boolean;
}

export interface BillingEntitlement {
  id: string | number;
  listing_id: string | null;
  product_id: string;
  source: string;
  active: boolean;
  created: string;
}

export interface BillingOrder {
  id: string | number;
  order_id: string;
  purchase_type: string;
  product_id: string;
  currency: string;
  gross_minor: number;
  net_minor: number;
  state: string;
  purchased_at: string;
}

export interface PayoutCurrencySummary {
  currency: string;
  real_total_minor: number;
  play_total_minor: number;
  combined_total_minor: number;
  entry_count: number;
}

export interface DashboardBilling {
  plan: {
    name: string;
    status: string;
    interval: string | null;
    expires_at: string | null;
    auto_renewing: boolean;
    product_id: string | null;
  };
  subscriptions: BillingSubscription[];
  entitlements: {
    active_count: number;
    items: BillingEntitlement[];
  };
  orders: {
    count: number;
    recent: BillingOrder[];
  };
  payouts: {
    currencies: PayoutCurrencySummary[];
    pending_settlements_minor: number;
    paid_settlements_minor: number;
  };
}

export function getDashboardOverview() {
  return api<DashboardOverview>("dashboard/overview");
}

export function getDashboardSettings() {
  return api<DashboardSettings>("dashboard/settings");
}

export function updateDashboardDisplayName(displayName: string) {
  return api<DashboardSettings>("dashboard/settings", {
    display_name: displayName,
  });
}

export function getDashboardActivity(kind: ActivityFilter = "all", limit = 40) {
  const query = new URLSearchParams({
    kind,
    limit: String(limit),
  });
  return api<DashboardActivityResponse>(`dashboard/activity?${query.toString()}`);
}

export function listApiKeys() {
  return api<{ items: ApiKeyItem[] }>("dashboard/api-keys");
}

export function createApiKey(payload: CreateApiKeyPayload) {
  return api<CreatedApiKey>("dashboard/api-keys", payload);
}

export function revokeApiKey(id: string) {
  return api<ApiKeyItem>(`dashboard/api-keys/${encodeURIComponent(id)}/revoke`, {});
}

export function getDashboardMembers() {
  return api<DashboardMembersResponse>("dashboard/members");
}

export function updateMemberRole(memberId: number, role: MemberRole) {
  return api<MemberItem & { project_id: string; owner_count: number }>(
    `dashboard/members/${memberId}/role`,
    { role },
  );
}

export function removeMember(memberId: number) {
  return api<{ ok: boolean; id: number; project_id: string; owner_count: number }>(
    `dashboard/members/${memberId}/remove`,
    {},
  );
}

export function getDashboardInvites() {
  return api<DashboardInvitesResponse>("dashboard/invites");
}

export function createRegistrationInvite(payload: CreateRegistrationInvitePayload) {
  return api<CreatedRegistrationInvite>("dashboard/invites", payload);
}

export function revokeRegistrationInvite(id: number) {
  return api<RegistrationInvite>(`dashboard/invites/${id}/revoke`, {});
}

export function getDashboardUsage() {
  return api<DashboardUsage>("dashboard/usage");
}

export function getDashboardBilling() {
  return api<DashboardBilling>("dashboard/billing");
}
