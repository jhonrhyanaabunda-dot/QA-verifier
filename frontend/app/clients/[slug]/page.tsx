"use client";

import * as React from "react";
import { useParams } from "next/navigation";

import { Badge, Card, CardContent, CardHeader, CardTitle } from "@/components/ui/primitives";
import { api } from "@/lib/api";
import type { DealerDetail } from "@/lib/types";
import { titleCase } from "@/lib/utils";

export default function ClientDetailPage() {
  const params = useParams<{ slug: string }>();
  const [dealer, setDealer] = React.useState<DealerDetail | null>(null);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    void api
      .getDealer(params.slug)
      .then(setDealer)
      .catch((err) => setError((err as Error).message));
  }, [params.slug]);

  if (error) {
    return (
      <p className="rounded-md border border-destructive/40 bg-destructive/10 p-4 text-sm text-destructive">
        {error}
      </p>
    );
  }
  if (!dealer) return <div className="h-64 rounded-lg border skeleton" />;

  return (
    <div className="space-y-6">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">{dealer.name}</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          {dealer.brand}
          {dealer.dealer_group ? ` · ${dealer.dealer_group}` : ""}
          {dealer.city ? ` · ${dealer.city}, ${dealer.state}` : ""}
        </p>
      </header>

      {dealer.intake_gaps.length > 0 ? (
        <Card className="border-status-unsupported/40">
          <CardHeader>
            <CardTitle className="text-status-unsupported">Knowledge-base intake gaps</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="mb-3 text-sm text-muted-foreground">
              These records are missing. Claims that depend on them will resolve to{" "}
              <em>Unsupported</em> with the gap named in the verdict — the engine reports what
              it does not know rather than substituting a plausible value.
            </p>
            <ul className="grid gap-1 text-sm sm:grid-cols-2">
              {dealer.intake_gaps.map((gap) => (
                <li key={gap} className="flex items-start gap-1.5">
                  <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-status-unsupported" />
                  {gap}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      ) : null}

      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Knowledge base</CardTitle>
          </CardHeader>
          <CardContent>
            <dl className="grid grid-cols-2 gap-3 text-sm">
              <Item label="Searchable records" value={dealer.record_count} />
              <Item label="Inventory items" value={dealer.inventory_count} />
              <Item label="Lease offers" value={dealer.lease_offer_count} />
              <Item label="Finance offers" value={dealer.finance_offer_count} />
              <Item label="QA rules" value={dealer.qa_rule_count} />
              <Item label="Trust level" value={titleCase(dealer.trust_level)} />
            </dl>
            {dealer.spec_packs.length > 0 ? (
              <div className="mt-4">
                <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                  OEM specification packs
                </p>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {dealer.spec_packs.map((pack) => (
                    <Badge key={pack} className="border-border bg-muted text-muted-foreground">
                      {pack}
                    </Badge>
                  ))}
                </div>
              </div>
            ) : (
              <p className="mt-4 rounded-md border border-status-unsupported/40 bg-status-unsupported/10 p-3 text-xs text-status-unsupported">
                No {dealer.brand} specification packs are loaded. Every vehicle claim for this
                dealership will resolve to Unsupported until an OEM feed is ingested.
              </p>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Contact and departments</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4 text-sm">
            {Object.keys(dealer.phones).length > 0 ? (
              <dl className="grid grid-cols-2 gap-3">
                {Object.entries(dealer.phones).map(([label, value]) => (
                  <Item key={label} label={titleCase(label)} value={value} />
                ))}
              </dl>
            ) : (
              <p className="text-muted-foreground">No phone numbers on record.</p>
            )}

            {dealer.departments.length > 0 ? (
              <div className="flex flex-wrap gap-1.5">
                {dealer.departments.map((d) => (
                  <Badge key={d} className="border-border bg-muted text-muted-foreground">
                    {d}
                  </Badge>
                ))}
              </div>
            ) : null}

            {dealer.approved_ctas.length > 0 ? (
              <div>
                <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                  Approved calls to action
                </p>
                <ul className="mt-1 space-y-0.5 text-muted-foreground">
                  {dealer.approved_ctas.map((cta) => (
                    <li key={cta}>{cta}</li>
                  ))}
                </ul>
              </div>
            ) : null}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

function Item({ label, value }: { label: string; value: string | number }) {
  return (
    <div>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="font-medium tabular-nums">{value}</dd>
    </div>
  );
}
