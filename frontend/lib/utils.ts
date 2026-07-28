import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

import type { Severity, VerificationStatus } from "./types";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/**
 * Status presentation.
 *
 * `label` exists because colour alone must never carry the meaning — a reviewer with
 * red/green colour vision deficiency has to be able to read the verdict, and a
 * printed report is often greyscale.
 */
export const STATUS_META: Record<
  VerificationStatus,
  { label: string; className: string; dot: string; blurb: string }
> = {
  VERIFIED: {
    label: "Verified",
    className: "text-status-verified border-status-verified/40 bg-status-verified/10",
    dot: "bg-status-verified",
    blurb: "Supported by a trusted-source record.",
  },
  FALSE: {
    label: "False",
    className: "text-status-false border-status-false/40 bg-status-false/10",
    dot: "bg-status-false",
    blurb: "Contradicted by a trusted-source record.",
  },
  UNSUPPORTED: {
    label: "Unsupported",
    className: "text-status-unsupported border-status-unsupported/40 bg-status-unsupported/10",
    dot: "bg-status-unsupported",
    blurb: "No trusted source addresses this claim.",
  },
  AMBIGUOUS: {
    label: "Ambiguous",
    className: "text-status-ambiguous border-status-ambiguous/40 bg-status-ambiguous/10",
    dot: "bg-status-ambiguous",
    blurb: "Evidence is partial or configuration dependent.",
  },
  OUTDATED: {
    label: "Outdated",
    className: "text-status-outdated border-status-outdated/40 bg-status-outdated/10",
    dot: "bg-status-outdated",
    blurb: "True for a prior model year or expired offer.",
  },
  NEEDS_HUMAN_REVIEW: {
    label: "Needs review",
    className: "text-status-review border-status-review/40 bg-status-review/10",
    dot: "bg-status-review",
    blurb: "Machine confidence or source trust is insufficient.",
  },
};

export const SEVERITY_META: Record<Severity, { label: string; className: string; rank: number }> = {
  CRITICAL: {
    label: "Critical",
    className: "text-status-false border-status-false/50 bg-status-false/15 font-semibold",
    rank: 4,
  },
  HIGH: {
    label: "High",
    className: "text-status-outdated border-status-outdated/40 bg-status-outdated/10",
    rank: 3,
  },
  MEDIUM: {
    label: "Medium",
    className: "text-status-unsupported border-status-unsupported/40 bg-status-unsupported/10",
    rank: 2,
  },
  LOW: { label: "Low", className: "text-muted-foreground border-border bg-muted", rank: 1 },
};

/** Score bands match the backend's publication thresholds exactly. */
export function scoreBand(score: number): {
  label: string;
  className: string;
  ring: string;
} {
  if (score >= 95)
    return {
      label: "Publishable",
      className: "text-status-verified",
      ring: "stroke-status-verified",
    };
  if (score >= 80)
    return {
      label: "Hold for review",
      className: "text-status-unsupported",
      ring: "stroke-status-unsupported",
    };
  return { label: "Return to author", className: "text-status-false", ring: "stroke-status-false" };
}

export function formatDate(value: string): string {
  return new Date(value).toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function titleCase(value: string): string {
  return value
    .replace(/_/g, " ")
    .toLowerCase()
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function percent(value: number): string {
  return `${Math.round(value * 100)}%`;
}
