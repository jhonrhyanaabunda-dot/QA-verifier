"use client";

import * as React from "react";
import Link from "next/link";

import { Badge, EmptyState, Input, Select } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import type { DealerSummary, ReportSummary, ReviewStatus } from "@/lib/types";
import { cn, formatDate, scoreBand, titleCase } from "@/lib/utils";

const REVIEW_STATUSES: ReviewStatus[] = [
  "DRAFT",
  "IN_REVIEW",
  "CHANGES_REQUESTED",
  "APPROVED",
  "PUBLISHED",
  "REJECTED",
];

export default function ReportsPage() {
  const [reports, setReports] = React.useState<ReportSummary[]>([]);
  const [dealers, setDealers] = React.useState<DealerSummary[]>([]);
  const [dealer, setDealer] = React.useState("");
  const [status, setStatus] = React.useState<ReviewStatus | "">("");
  const [query, setQuery] = React.useState("");
  const [loading, setLoading] = React.useState(true);

  React.useEffect(() => {
    void api.listDealers().then(setDealers).catch(() => undefined);
  }, []);

  React.useEffect(() => {
    let cancelled = false;
    setLoading(true);
    // Debounced so typing in the search box does not fire a request per keystroke.
    const timer = setTimeout(async () => {
      try {
        const results = await api.listReports({
          dealer_slug: dealer || undefined,
          review_status: status || undefined,
          q: query || undefined,
        });
        if (!cancelled) setReports(results);
      } finally {
        if (!cancelled) setLoading(false);
      }
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [dealer, status, query]);

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Reports</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Every verification run, searchable by document, dealership, and workflow state.
        </p>
      </header>

      <div className="flex flex-col gap-3 sm:flex-row">
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search by document title…"
          className="sm:max-w-sm"
          aria-label="Search reports"
        />
        <Select
          value={dealer}
          onChange={(e) => setDealer(e.target.value)}
          className="sm:w-64"
          aria-label="Filter by dealership"
        >
          <option value="">All dealerships</option>
          {dealers.map((d) => (
            <option key={d.slug} value={d.slug}>
              {d.name}
            </option>
          ))}
        </Select>
        <Select
          value={status}
          onChange={(e) => setStatus(e.target.value as ReviewStatus | "")}
          className="sm:w-52"
          aria-label="Filter by review status"
        >
          <option value="">All statuses</option>
          {REVIEW_STATUSES.map((s) => (
            <option key={s} value={s}>
              {titleCase(s)}
            </option>
          ))}
        </Select>
      </div>

      {loading ? (
        <div className="space-y-2">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-16 rounded-lg border skeleton" />
          ))}
        </div>
      ) : reports.length === 0 ? (
        <EmptyState
          title="No reports match"
          description="Adjust the filters, or run a verification from the dashboard."
        />
      ) : (
        <ul className="space-y-2">
          {reports.map((report) => {
            const band = scoreBand(report.truth_score);
            return (
              <li key={report.id}>
                <Link
                  href={`/reports/${report.id}`}
                  className="flex items-center gap-4 rounded-lg border bg-card p-4 transition-colors hover:bg-accent/50"
                >
                  <span
                    className={cn(
                      "w-12 shrink-0 text-right text-lg font-semibold tabular-nums",
                      band.className,
                    )}
                  >
                    {report.truth_score.toFixed(0)}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">{report.title}</span>
                    <span className="block text-xs text-muted-foreground">
                      {report.dealer_slug} · v{report.version} · {formatDate(report.created_at)}
                    </span>
                  </span>
                  <Badge className="border-border bg-muted text-muted-foreground">
                    {titleCase(report.review_status)}
                  </Badge>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
