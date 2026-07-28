"use client";

import * as React from "react";
import { ChevronDown, FileSearch, Quote, ShieldCheck, ShieldX } from "lucide-react";

import { Badge, Button, EmptyState, Input, Select } from "@/components/ui/primitives";
import type { Verdict, VerificationStatus } from "@/lib/types";
import { STATUS_META, SEVERITY_META, cn, titleCase } from "@/lib/utils";

/**
 * The claim viewer — the screen a QA specialist actually works in.
 *
 * Two decisions shape it:
 *
 * 1. **Blocking claims sort first, always.** Document order is how the writer thinks;
 *    risk order is how the reviewer works.
 * 2. **Evidence is shown verbatim, inline, never summarized.** The reviewer's job is
 *    to judge whether the cited record settles the claim, and they can only do that
 *    against the record's own words.
 */
export function ClaimViewer({ verdicts }: { verdicts: Verdict[] }) {
  const [status, setStatus] = React.useState<VerificationStatus | "ALL" | "BLOCKING">("BLOCKING");
  const [category, setCategory] = React.useState("ALL");
  const [query, setQuery] = React.useState("");
  const [expanded, setExpanded] = React.useState<Set<string>>(new Set());

  const categories = React.useMemo(
    () => Array.from(new Set(verdicts.map((v) => v.category))).sort(),
    [verdicts],
  );

  const filtered = React.useMemo(() => {
    const needle = query.trim().toLowerCase();
    return verdicts
      .filter((v) => {
        if (status === "BLOCKING") {
          if (v.status === "VERIFIED" || v.status === "AMBIGUOUS") return false;
        } else if (status !== "ALL" && v.status !== status) {
          return false;
        }
        if (category !== "ALL" && v.category !== category) return false;
        if (!needle) return true;
        return (
          v.claim_text.toLowerCase().includes(needle) ||
          v.explanation.toLowerCase().includes(needle) ||
          v.evidence.some((e) => e.excerpt.toLowerCase().includes(needle))
        );
      })
      .sort(
        (a, b) =>
          SEVERITY_META[b.severity].rank - SEVERITY_META[a.severity].rank ||
          a.confidence - b.confidence,
      );
  }, [verdicts, status, category, query]);

  const toggle = (id: string) =>
    setExpanded((current) => {
      const next = new Set(current);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  return (
    <section className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search claims, reasoning, and evidence…"
          className="sm:max-w-sm"
          aria-label="Search claims"
        />
        <Select
          value={status}
          onChange={(e) => setStatus(e.target.value as typeof status)}
          className="sm:w-56"
          aria-label="Filter by status"
        >
          <option value="BLOCKING">Blocking only</option>
          <option value="ALL">All statuses</option>
          {(Object.keys(STATUS_META) as VerificationStatus[]).map((key) => (
            <option key={key} value={key}>
              {STATUS_META[key].label}
            </option>
          ))}
        </Select>
        <Select
          value={category}
          onChange={(e) => setCategory(e.target.value)}
          className="sm:w-56"
          aria-label="Filter by category"
        >
          <option value="ALL">All categories</option>
          {categories.map((c) => (
            <option key={c} value={c}>
              {titleCase(c)}
            </option>
          ))}
        </Select>
        <span className="text-sm text-muted-foreground sm:ml-auto">
          {filtered.length} of {verdicts.length}
        </span>
      </div>

      {filtered.length === 0 ? (
        <EmptyState
          title="Nothing matches these filters"
          description="Widen the status filter or clear the search to see the remaining claims."
        />
      ) : (
        <ul className="space-y-3">
          {filtered.map((verdict) => (
            <ClaimRow
              key={verdict.id}
              verdict={verdict}
              open={expanded.has(verdict.id)}
              onToggle={() => toggle(verdict.id)}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function ClaimRow({
  verdict,
  open,
  onToggle,
}: {
  verdict: Verdict;
  open: boolean;
  onToggle: () => void;
}) {
  const meta = STATUS_META[verdict.status];
  const severity = SEVERITY_META[verdict.severity];

  return (
    <li className="overflow-hidden rounded-lg border bg-card">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="flex w-full items-start gap-3 p-4 text-left transition-colors hover:bg-accent/50"
      >
        <span className={cn("mt-1.5 h-2 w-2 shrink-0 rounded-full", meta.dot)} aria-hidden />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge className={meta.className}>{meta.label}</Badge>
            <Badge className={severity.className}>{severity.label}</Badge>
            <span className="text-xs text-muted-foreground">{titleCase(verdict.category)}</span>
            <span className="text-xs tabular-nums text-muted-foreground">
              confidence {verdict.confidence.toFixed(2)}
            </span>
          </div>
          <p className="mt-2 text-sm font-medium leading-snug">{verdict.claim_text}</p>
          {verdict.claim_locator ? (
            <p className="mt-1 text-xs text-muted-foreground">{verdict.claim_locator}</p>
          ) : null}
        </div>
        <ChevronDown
          className={cn("mt-1 h-4 w-4 shrink-0 text-muted-foreground transition-transform", open && "rotate-180")}
        />
      </button>

      {open ? (
        <div className="space-y-4 border-t bg-muted/30 p-4">
          <Section icon={FileSearch} title="Assessment">
            <p className="text-sm leading-relaxed">{verdict.explanation}</p>
            <p className="mt-2 text-xs text-muted-foreground">
              Adjudicated by <span className="font-medium">{verdict.adjudicator}</span>
              {verdict.trusted_source
                ? ` · trusted source: ${titleCase(verdict.trusted_source)}`
                : ""}
            </p>
          </Section>

          {verdict.evidence.length > 0 ? (
            <Section icon={Quote} title={`Evidence (${verdict.evidence.length})`}>
              <ul className="space-y-2">
                {verdict.evidence.map((item) => (
                  <li key={item.record_id} className="rounded-md border bg-card p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs font-medium">{item.title}</span>
                      <Badge
                        className={cn(
                          "text-[0.65rem]",
                          item.can_substantiate
                            ? "border-status-verified/40 bg-status-verified/10 text-status-verified"
                            : "border-status-unsupported/40 bg-status-unsupported/10 text-status-unsupported",
                        )}
                      >
                        {item.trust_label}
                      </Badge>
                      {!item.in_force ? (
                        <Badge className="border-status-outdated/40 bg-status-outdated/10 text-[0.65rem] text-status-outdated">
                          Outside validity window
                        </Badge>
                      ) : null}
                    </div>
                    <p className="verbatim mt-2 text-muted-foreground">“{item.excerpt}”</p>
                    <p className="mt-2 text-[0.7rem] text-muted-foreground">
                      {item.source_label} · {item.validity} · {item.locator}
                    </p>
                  </li>
                ))}
              </ul>
            </Section>
          ) : null}

          {verdict.missing_evidence.length > 0 ? (
            <Section icon={ShieldX} title="Evidence that would settle this">
              <ul className="list-inside list-disc space-y-1 text-sm text-muted-foreground">
                {verdict.missing_evidence.map((gap) => (
                  <li key={gap}>{gap}</li>
                ))}
              </ul>
            </Section>
          ) : null}

          {verdict.recommended_correction ? (
            <div className="rounded-md border border-status-verified/40 bg-status-verified/10 p-3">
              <p className="text-xs font-semibold uppercase tracking-wide text-status-verified">
                Recommended correction
              </p>
              <p className="mt-1 text-sm leading-relaxed">{verdict.recommended_correction}</p>
            </div>
          ) : null}

          {verdict.policy_notes.length > 0 ? (
            <Section icon={ShieldCheck} title="Policy gates applied">
              <ul className="space-y-1 text-xs text-muted-foreground">
                {verdict.policy_notes.map((note) => (
                  <li key={note}>{note}</li>
                ))}
              </ul>
            </Section>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function Section({
  icon: Icon,
  title,
  children,
}: {
  icon: React.ComponentType<{ className?: string }>;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <div>
      <h4 className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
        <Icon className="h-3.5 w-3.5" />
        {title}
      </h4>
      {children}
    </div>
  );
}
