"use client";

import * as React from "react";
import { AlertTriangle, CheckCircle2, Loader2, RefreshCw } from "lucide-react";

import { Badge, Button, Card, CardContent, CardHeader, CardTitle } from "@/components/ui/primitives";
import { api } from "@/lib/api";

interface KnowledgeIssue {
  path: string;
  message: string;
  fatal: boolean;
}

/**
 * Operations view.
 *
 * Deliberately shows degraded dependencies prominently rather than hiding them. If the
 * LLM adjudicator is unreachable or the knowledge base failed to load a spec pack,
 * verification still runs — but the results mean something different, and whoever is
 * signing off on content needs to know that before they sign.
 */
export default function AdminPage() {
  const [health, setHealth] = React.useState<Record<string, any> | null>(null);
  const [issues, setIssues] = React.useState<KnowledgeIssue[]>([]);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const load = React.useCallback(async () => {
    try {
      const [healthData, issueData] = await Promise.all([
        api.health(),
        api.knowledgeIssues(),
      ]);
      setHealth(healthData as Record<string, any>);
      setIssues(issueData);
    } catch (err) {
      setError((err as Error).message);
    }
  }, []);

  React.useEffect(() => {
    void load();
  }, [load]);

  async function reindex() {
    setBusy(true);
    setError(null);
    try {
      await api.reindex();
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (error) {
    return (
      <p className="rounded-md border border-destructive/40 bg-destructive/10 p-4 text-sm text-destructive">
        {error}
      </p>
    );
  }
  if (!health) return <div className="h-64 rounded-lg border skeleton" />;

  const fatal = issues.filter((i) => i.fatal);
  const warnings = issues.filter((i) => !i.fatal);
  const llmAvailable = Boolean(health.llm?.primary_available);

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Administration</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Engine {String(health.engine_version)} · {String(health.environment)}
          </p>
        </div>
        <Button onClick={reindex} disabled={busy} variant="outline" size="sm">
          {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          Reindex knowledge base
        </Button>
      </header>

      <div className="grid gap-4 md:grid-cols-3">
        <StatusCard
          title="Knowledge base"
          ok={fatal.length === 0}
          detail={`${health.knowledge?.records ?? 0} records · ${health.knowledge?.clients ?? 0} dealerships · ${health.knowledge?.spec_packs ?? 0} spec packs`}
          warning={fatal.length > 0 ? `${fatal.length} file(s) failed validation` : undefined}
        />
        <StatusCard
          title="Adjudicator"
          ok={llmAvailable}
          detail={llmAvailable ? String(health.llm?.model ?? health.llm?.primary) : "Deterministic path only"}
          warning={
            llmAvailable
              ? undefined
              : "No LLM configured. Claims needing linguistic judgement resolve to Needs review rather than being guessed."
          }
        />
        <StatusCard
          title="Storage"
          ok={Boolean(health.storage_persistent)}
          detail={health.storage_persistent ? "Database connected" : "In-memory"}
          warning={
            health.storage_persistent
              ? undefined
              : "Run history and audit entries will not survive a restart."
          }
        />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Retrieval</CardTitle>
        </CardHeader>
        <CardContent>
          <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
            {Object.entries(health.retrieval ?? {}).map(([key, value]) => (
              <div key={key}>
                <dt className="text-xs text-muted-foreground">{key.replace(/_/g, " ")}</dt>
                <dd className="font-medium tabular-nums">{String(value)}</dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>

      {issues.length > 0 ? (
        <Card>
          <CardHeader>
            <CardTitle>
              Knowledge-base issues
              <Badge className="ml-2 border-border bg-muted text-muted-foreground">
                {fatal.length} error · {warnings.length} warning
              </Badge>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="space-y-2 text-sm">
              {issues.map((issue, index) => (
                <li
                  key={`${issue.path}-${index}`}
                  className="flex items-start gap-2 rounded-md border p-3"
                >
                  <AlertTriangle
                    className={
                      issue.fatal
                        ? "mt-0.5 h-4 w-4 shrink-0 text-status-false"
                        : "mt-0.5 h-4 w-4 shrink-0 text-status-unsupported"
                    }
                  />
                  <div className="min-w-0">
                    <p className="font-mono text-xs text-muted-foreground">{issue.path}</p>
                    <p className="mt-0.5">{issue.message}</p>
                  </div>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}

function StatusCard({
  title,
  ok,
  detail,
  warning,
}: {
  title: string;
  ok: boolean;
  detail: string;
  warning?: string;
}) {
  return (
    <Card>
      <CardContent className="pt-5">
        <div className="flex items-center gap-2">
          {ok ? (
            <CheckCircle2 className="h-4 w-4 text-status-verified" />
          ) : (
            <AlertTriangle className="h-4 w-4 text-status-unsupported" />
          )}
          <h3 className="text-sm font-medium">{title}</h3>
        </div>
        <p className="mt-2 text-sm text-muted-foreground">{detail}</p>
        {warning ? (
          <p className="mt-2 text-xs leading-relaxed text-status-unsupported">{warning}</p>
        ) : null}
      </CardContent>
    </Card>
  );
}
