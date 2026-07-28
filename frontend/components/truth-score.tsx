"use client";

import { AlertTriangle, CheckCircle2, ShieldAlert } from "lucide-react";

import type { ExecutiveSummary } from "@/lib/types";
import { cn, percent, scoreBand } from "@/lib/utils";

/**
 * The publication decision, rendered as the first thing on a report.
 *
 * The gauge is deliberately paired with the plain-language recommendation. A number
 * alone invites "87 is probably fine"; the sentence next to it says whether the
 * content may be published, which is the only question the reviewer actually has.
 */
export function TruthScoreCard({ summary }: { summary: ExecutiveSummary }) {
  const band = scoreBand(summary.truth_score);
  const circumference = 2 * Math.PI * 52;
  const dash = (summary.truth_score / 100) * circumference;

  const Icon =
    summary.truth_score >= 95 ? CheckCircle2 : summary.critical_errors > 0 ? ShieldAlert : AlertTriangle;

  return (
    <section className="rounded-lg border bg-card p-6">
      <div className="flex flex-col gap-6 md:flex-row md:items-center">
        <div className="relative shrink-0" aria-hidden>
          <svg viewBox="0 0 120 120" className="h-32 w-32 -rotate-90">
            <circle cx="60" cy="60" r="52" className="fill-none stroke-muted" strokeWidth="10" />
            <circle
              cx="60"
              cy="60"
              r="52"
              className={cn("fill-none transition-all duration-700", band.ring)}
              strokeWidth="10"
              strokeLinecap="round"
              strokeDasharray={`${dash} ${circumference}`}
            />
          </svg>
          <div className="absolute inset-0 flex flex-col items-center justify-center">
            <span className={cn("text-3xl font-semibold tabular-nums", band.className)}>
              {summary.truth_score.toFixed(1)}
            </span>
            <span className="text-[0.7rem] uppercase tracking-wide text-muted-foreground">
              Truth Score
            </span>
          </div>
        </div>

        <div className="min-w-0 flex-1">
          <div className={cn("flex items-center gap-2 text-sm font-semibold", band.className)}>
            <Icon className="h-4 w-4 shrink-0" />
            {band.label}
          </div>
          <p className="mt-2 text-sm leading-relaxed text-foreground">
            {summary.publication_recommendation}
          </p>

          {summary.unverified_source_warning ? (
            <p className="mt-3 rounded-md border border-status-unsupported/40 bg-status-unsupported/10 p-3 text-xs leading-relaxed text-status-unsupported">
              {summary.unverified_source_warning}
            </p>
          ) : null}
        </div>
      </div>

      <dl className="mt-6 grid grid-cols-2 gap-px overflow-hidden rounded-md border bg-border text-sm sm:grid-cols-3 lg:grid-cols-6">
        <Stat label="Claims" value={summary.total_claims} />
        <Stat label="Verified" value={summary.verified_claims} tone="text-status-verified" />
        <Stat label="False" value={summary.false_claims} tone="text-status-false" />
        <Stat
          label="Unsupported"
          value={summary.unsupported_claims}
          tone="text-status-unsupported"
        />
        <Stat label="Outdated" value={summary.outdated_claims} tone="text-status-outdated" />
        <Stat
          label="Needs review"
          value={summary.needs_human_review_claims}
          tone="text-status-review"
        />
        <Stat label="Contradictions" value={summary.contradictions} />
        <Stat label="Hallucinations" value={summary.hallucinations} tone="text-status-false" />
        <Stat label="Critical" value={summary.critical_errors} tone="text-status-false" />
        <Stat label="Warnings" value={summary.warnings} />
        <Stat label="Ambiguous" value={summary.ambiguous_claims} />
        <Stat label="Decisive" value={percent(summary.coverage_ratio)} />
      </dl>
    </section>
  );
}

function Stat({
  label,
  value,
  tone,
}: {
  label: string;
  value: number | string;
  tone?: string;
}) {
  return (
    <div className="bg-card px-4 py-3">
      <dt className="text-[0.7rem] uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className={cn("mt-0.5 text-lg font-semibold tabular-nums", tone)}>{value}</dd>
    </div>
  );
}
