"use client";

import { AlertOctagon, ListChecks } from "lucide-react";

import { Badge, EmptyState } from "@/components/ui/primitives";
import type { Finding, RemediationItem } from "@/lib/types";
import { SEVERITY_META, cn, titleCase } from "@/lib/utils";

export function FindingsPanel({ findings }: { findings: Finding[] }) {
  if (findings.length === 0) {
    return (
      <EmptyState
        title="No document-level findings"
        description="No contradictions, fabrications, expired offers, unsupported marketing claims, or compliance violations were detected."
      />
    );
  }

  return (
    <ul className="space-y-3">
      {findings.map((finding) => {
        const severity = SEVERITY_META[finding.severity];
        return (
          <li key={finding.id} className="rounded-lg border bg-card p-4">
            <div className="flex flex-wrap items-center gap-2">
              <AlertOctagon
                className={cn(
                  "h-4 w-4 shrink-0",
                  finding.severity === "CRITICAL" ? "text-status-false" : "text-muted-foreground",
                )}
              />
              <Badge className={severity.className}>{severity.label}</Badge>
              <span className="text-xs text-muted-foreground">{titleCase(finding.type)}</span>
            </div>

            <h4 className="mt-2 text-sm font-semibold">{finding.title}</h4>
            <p className="mt-1.5 text-sm leading-relaxed text-muted-foreground">
              {finding.description}
            </p>

            {finding.quotes.length > 0 ? (
              <ul className="mt-3 space-y-1.5">
                {finding.quotes.map((quote, index) => (
                  <li
                    key={`${finding.id}-q${index}`}
                    className="verbatim rounded border-l-2 border-border bg-muted/50 px-3 py-2 text-muted-foreground"
                  >
                    “{quote}”
                  </li>
                ))}
              </ul>
            ) : null}

            <div className="mt-3 rounded-md border border-status-verified/40 bg-status-verified/10 p-3">
              <p className="text-xs font-semibold uppercase tracking-wide text-status-verified">
                Recommendation
              </p>
              <p className="mt-1 text-sm leading-relaxed">{finding.recommendation}</p>
            </div>

            {finding.locators.length > 0 ? (
              <p className="mt-2 text-xs text-muted-foreground">
                Locations: {finding.locators.join(" · ")}
              </p>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

/**
 * The remediation plan is the writer-facing view: one ordered checklist, blockers
 * first, each with a concrete action. Deliberately separate from the findings list —
 * findings explain *what is wrong*, the plan says *what to do next*, and mixing the
 * two produces a document nobody works through top to bottom.
 */
export function RemediationPanel({
  items,
  summary,
}: {
  items: RemediationItem[];
  summary: string;
}) {
  if (items.length === 0) {
    return (
      <EmptyState
        title="Nothing to remediate"
        description="Every claim resolved against a trusted source. This content is ready to publish."
      />
    );
  }

  return (
    <div className="space-y-4">
      <div className="flex items-start gap-2 rounded-lg border bg-card p-4">
        <ListChecks className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
        <p className="text-sm">{summary}</p>
      </div>

      <ol className="space-y-3">
        {items.map((item) => {
          const severity = SEVERITY_META[item.severity];
          return (
            <li
              key={item.order}
              className={cn(
                "rounded-lg border bg-card p-4",
                item.blocking && "border-l-4 border-l-status-false",
              )}
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-semibold tabular-nums text-muted-foreground">
                  {String(item.order).padStart(2, "0")}
                </span>
                {item.blocking ? (
                  <Badge className="border-status-false/50 bg-status-false/15 font-semibold text-status-false">
                    Blocks publication
                  </Badge>
                ) : (
                  <Badge className="border-border bg-muted text-muted-foreground">Advisory</Badge>
                )}
                <Badge className={severity.className}>{severity.label}</Badge>
              </div>

              <h4 className="mt-2 text-sm font-semibold">{item.title}</h4>
              <p className="mt-1.5 text-sm leading-relaxed text-muted-foreground">{item.reason}</p>
              <div className="mt-3 rounded-md bg-muted/60 p-3">
                <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                  Action
                </p>
                <p className="mt-1 text-sm leading-relaxed">{item.action}</p>
              </div>
              {item.locators.length > 0 ? (
                <p className="mt-2 text-xs text-muted-foreground">
                  {item.locators.join(" · ")}
                </p>
              ) : null}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
