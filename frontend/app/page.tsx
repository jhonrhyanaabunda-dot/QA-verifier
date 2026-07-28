"use client";

import * as React from "react";
import Link from "next/link";

import { UploadPanel } from "@/components/upload-panel";
import {
  Badge,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  EmptyState,
} from "@/components/ui/primitives";
import { api } from "@/lib/api";
import type { DealerSummary, ReportSummary } from "@/lib/types";
import { cn, formatDate, scoreBand } from "@/lib/utils";

export default function DashboardPage() {
  const [dealers, setDealers] = React.useState<DealerSummary[]>([]);
  const [reports, setReports] = React.useState<ReportSummary[]>([]);
  const [error, setError] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(true);

  React.useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const [dealerList, reportList] = await Promise.all([
          api.listDealers(),
          api.listReports(),
        ]);
        if (cancelled) return;
        setDealers(dealerList);
        setReports(reportList);
      } catch (err) {
        if (!cancelled) setError((err as Error).message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const pendingIntake = dealers.filter((d) => !d.is_populated);

  return (
    <div className="space-y-8">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Verification dashboard</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Submit content for pre-publication verification against the client knowledge base and
          OEM specifications.
        </p>
      </header>

      {error ? (
        <p className="rounded-md border border-destructive/40 bg-destructive/10 p-4 text-sm text-destructive">
          {error} — check that the API is reachable and that you are signed in.
        </p>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        {loading ? (
          <div className="h-96 rounded-lg border skeleton" />
        ) : dealers.length > 0 ? (
          <UploadPanel dealers={dealers} />
        ) : (
          <EmptyState
            title="No dealerships available"
            description="Your account is not scoped to any dealership, or the knowledge base has not been loaded."
          />
        )}

        <div className="space-y-6">
          <Card>
            <CardHeader>
              <CardTitle>Recent reports</CardTitle>
            </CardHeader>
            <CardContent>
              {reports.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  No verification runs yet. Submit content to produce the first report.
                </p>
              ) : (
                <ul className="space-y-2">
                  {reports.slice(0, 8).map((report) => {
                    const band = scoreBand(report.truth_score);
                    return (
                      <li key={report.id}>
                        <Link
                          href={`/reports/${report.id}`}
                          className="flex items-center gap-3 rounded-md border p-3 transition-colors hover:bg-accent/50"
                        >
                          <span
                            className={cn("text-sm font-semibold tabular-nums", band.className)}
                          >
                            {report.truth_score.toFixed(0)}
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-sm font-medium">
                              {report.title}
                            </span>
                            <span className="block text-xs text-muted-foreground">
                              {report.dealer_slug} · {formatDate(report.created_at)}
                            </span>
                          </span>
                          <Badge className="border-border bg-muted text-[0.65rem] text-muted-foreground">
                            v{report.version}
                          </Badge>
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              )}
            </CardContent>
          </Card>

          {pendingIntake.length > 0 ? (
            <Card>
              <CardHeader>
                <CardTitle>Knowledge-base gaps</CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 text-sm">
                <p className="text-muted-foreground">
                  {pendingIntake.length} dealership
                  {pendingIntake.length === 1 ? " has" : "s have"} incomplete intake. Their
                  dealer-level claims will resolve to <em>Unsupported</em> until the missing
                  records are supplied — the engine reports the gap rather than guessing.
                </p>
                <ul className="space-y-1">
                  {pendingIntake.map((dealer) => (
                    <li key={dealer.slug} className="flex items-center justify-between gap-2">
                      <Link
                        href={`/clients/${dealer.slug}`}
                        className="truncate text-sm hover:underline"
                      >
                        {dealer.name}
                      </Link>
                      <span className="shrink-0 text-xs text-muted-foreground">
                        {dealer.intake_gaps.length} gap
                        {dealer.intake_gaps.length === 1 ? "" : "s"}
                      </span>
                    </li>
                  ))}
                </ul>
              </CardContent>
            </Card>
          ) : null}
        </div>
      </div>
    </div>
  );
}
