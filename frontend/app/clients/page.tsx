"use client";

import * as React from "react";
import Link from "next/link";
import { AlertTriangle, CheckCircle2 } from "lucide-react";

import { Badge, EmptyState } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import type { DealerSummary } from "@/lib/types";

export default function ClientsPage() {
  const [dealers, setDealers] = React.useState<DealerSummary[]>([]);
  const [loading, setLoading] = React.useState(true);

  React.useEffect(() => {
    void api
      .listDealers()
      .then(setDealers)
      .finally(() => setLoading(false));
  }, []);

  if (loading) {
    return <div className="h-64 rounded-lg border skeleton" />;
  }

  if (dealers.length === 0) {
    return (
      <EmptyState
        title="No dealerships in scope"
        description="Your account is not scoped to any dealership, or the knowledge base has not been loaded."
      />
    );
  }

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Clients</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Each dealership has an independent knowledge base. Content is never checked against
          another dealership&rsquo;s data.
        </p>
      </header>

      <ul className="grid gap-3 md:grid-cols-2">
        {dealers.map((dealer) => (
          <li key={dealer.slug}>
            <Link
              href={`/clients/${dealer.slug}`}
              className="block h-full rounded-lg border bg-card p-4 transition-colors hover:bg-accent/50"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <h2 className="truncate font-medium">{dealer.name}</h2>
                  <p className="text-xs text-muted-foreground">
                    {dealer.brand}
                    {dealer.dealer_group ? ` · ${dealer.dealer_group}` : ""}
                  </p>
                </div>
                {dealer.is_populated ? (
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-status-verified" />
                ) : (
                  <AlertTriangle className="h-4 w-4 shrink-0 text-status-unsupported" />
                )}
              </div>

              <div className="mt-3 flex flex-wrap items-center gap-2">
                <Badge className="border-border bg-muted text-[0.65rem] text-muted-foreground">
                  {dealer.record_count} records
                </Badge>
                <Badge className="border-border bg-muted text-[0.65rem] text-muted-foreground">
                  {dealer.trust_level.replace(/_/g, " ")}
                </Badge>
                {!dealer.is_populated ? (
                  <Badge className="border-status-unsupported/40 bg-status-unsupported/10 text-[0.65rem] text-status-unsupported">
                    {dealer.intake_gaps.length} intake gap
                    {dealer.intake_gaps.length === 1 ? "" : "s"}
                  </Badge>
                ) : null}
              </div>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}
