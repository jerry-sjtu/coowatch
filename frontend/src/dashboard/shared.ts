export type DashboardSection =
  | "overview"
  | "settings"
  | "activity"
  | "api-keys"
  | "members"
  | "invites"
  | "usage"
  | "billing";

export type DashboardIconName =
  | DashboardSection
  | "copy"
  | "check"
  | "plus"
  | "refresh"
  | "external"
  | "spark"
  | "shield"
  | "alert"
  | "arrow-right"
  | "menu"
  | "close";

export interface NavItem {
  id: DashboardSection;
  label: string;
}

export const DASHBOARD_NAV_GROUPS: NavItem[][] = [
  [
    { id: "overview", label: "Overview" },
    { id: "settings", label: "Settings" },
  ],
  [
    { id: "activity", label: "Agent Activity" },
    { id: "api-keys", label: "API Keys" },
  ],
  [
    { id: "members", label: "Members" },
    { id: "invites", label: "Invites" },
    { id: "usage", label: "Usage" },
    { id: "billing", label: "Billing & Plan" },
  ],
];

export const DASHBOARD_SECTIONS: DashboardSection[] = DASHBOARD_NAV_GROUPS.flat().map(
  (item) => item.id,
);

export const SECTION_META: Record<
  DashboardSection,
  { title: string; subtitle: string }
> = {
  overview: {
    title: "Overview",
    subtitle: "Your watch face projects, API access, invites, and recent workspace activity.",
  },
  settings: {
    title: "Settings",
    subtitle: "Manage your profile, Coowatch ID, and linked sign-in identities.",
  },
  activity: {
    title: "Agent Activity",
    subtitle: "Track AI generation, studio revisions, cloud builds, and account events.",
  },
  "api-keys": {
    title: "API Keys",
    subtitle: "Create and revoke scoped API keys for automated watch face workflows.",
  },
  members: {
    title: "Members",
    subtitle: "Manage collaborators and roles across your watch face projects.",
  },
  invites: {
    title: "Invites",
    subtitle: "Issue registration invite codes and review active project invitations.",
  },
  usage: {
    title: "Usage",
    subtitle: "Monitor storage, daily AI quotas, cloud builds, releases, and invites.",
  },
  billing: {
    title: "Billing & Plan",
    subtitle: "Review your active plan, entitlements, and creator payout statements.",
  },
};

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("en-US", {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleDateString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

export function formatRelativeTime(value: string | null | undefined): string {
  if (!value) return "Never";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const diffMs = Date.now() - date.getTime();
  const absSec = Math.floor(Math.abs(diffMs) / 1000);
  if (absSec < 45) return "Just now";
  const mins = Math.floor(absSec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  return formatDate(value);
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  const decimals = value >= 100 || unit === 0 ? 0 : value >= 10 ? 1 : 2;
  return `${value.toFixed(decimals)} ${units[unit]}`;
}

export function formatCurrencyMinor(
  amountMinor: number | null | undefined,
  currency = "USD",
): string {
  if (amountMinor == null || !Number.isFinite(amountMinor)) return "—";
  const code = (currency || "USD").toUpperCase();
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: code,
    }).format(amountMinor / 100);
  } catch {
    return `${(amountMinor / 100).toFixed(2)} ${code}`;
  }
}

export async function copyToClipboard(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    area.style.pointerEvents = "none";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}

export function humanizeLabel(value: string | null | undefined): string {
  if (!value) return "—";
  return value
    .replace(/[._-]+/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export function statusTone(
  status: string | null | undefined,
): "success" | "warning" | "danger" | "info" | "neutral" {
  const s = (status || "").toLowerCase();
  if (
    [
      "active",
      "ok",
      "ready",
      "succeeded",
      "success",
      "completed",
      "accepted",
      "approved",
      "pass",
      "passed",
      "paid",
      "settled",
      "verified",
      "owner",
      "linked",
    ].includes(s)
  ) {
    return "success";
  }
  if (
    [
      "pending",
      "queued",
      "running",
      "processing",
      "checking",
      "submitted",
      "in_progress",
      "trial",
      "warning",
      "expiring",
    ].includes(s)
  ) {
    return "warning";
  }
  if (
    [
      "revoked",
      "expired",
      "failed",
      "fail",
      "error",
      "rejected",
      "canceled",
      "cancelled",
      "exhausted",
      "used",
      "disabled",
      "disputed",
      "blocked",
    ].includes(s)
  ) {
    return "danger";
  }
  if (["creator", "collaborator", "info", "draft", "open", "created"].includes(s)) {
    return "info";
  }
  return "neutral";
}
