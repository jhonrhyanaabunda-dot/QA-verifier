"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import { Download, History, Loader2 } from "lucide-react";

import { ClaimViewer } from "@/components/claim-viewer";
import { FindingsPanel, RemediationPanel } from "@/components/findings-panel";
import { TruthScoreCard } from "@/components/truth-score";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Input,
  Select,
} from "@/components/ui/primitives";
import { ApiRequestError, api, downloadBlob } from "@/lib/api";
import type { ReportDetail, ReportSummary, ReviewStatus } from "@/lib/types";
import { cn, formatDate, titleCase } from "@/lib/utils";

type Tab = "claims" | "findings" | "remediation" | "history";

const NEXT_STATUSES: Record<ReviewStatus, ReviewStatus[]> = {
  DRAFT: ["IN_REVIEW", "REJECTED"],
  IN_REVIEW: ["APPROVED", "CHANGES_REQUESTED", "REJECTED"],
  CHANGES_REQUESTED: ["IN_REVIEW", "REJECTED"],
  APPROVED: ["PUBLISHED", "CHANGES_REQUESTED"],
  PUBLISHED: [],
  REJECTED: ["DRAFT"],
};

export default function ReportPage() {
  const params = useParams<{ id: string }>();
  const [report, setReport] = React.useState<ReportDetail | null>(null);
  const [history, setHistory] = React.useState<ReportSummary[]>([]);
  const [tab, setTab] = React.useState<Tab>("claims");
  const [error, setError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);

  React.useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const detail = await api.getReport(params.id);
        if (cancelled) return;
        setReport(detail);
        setHistory(await api.reportHistory(params.id));
      } catch (err) {
        if (!cancelled) setError((err as Error).message);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [params.id]);

  async function exportAs(format: "PDF" | "XLSX" | "CSV" | "JSON") {
    setBusy(true);
    try {
      const { blob, filename } = await api.exportReport(params.id, format);
      downloadBlob(blob, filename);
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

  if (!report) {
    return (
      <div className="space-y-4">
        <div className="h-8 w-72 rounded skeleton" />
        <div className="h-48 rounded-lg border skeleton" />
      </div>
    );
  }

  const tabs: Array<[Tab, string, number]> = [
    ["claims", "Claims", report.verdicts.length],
    ["findings", "Findings", report.findings.length],
    ["remediation", "Remediation", report.remediation.length],
    ["history", "History", history.length],
  ];

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="truncate text-2xl font-semibold tracking-tight">
            {report.document_title}
          </h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {report.dealer_name} · {report.brand} · {titleCase(report.content_type)} ·{" "}
            {formatDate(report.generated_at)}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Badge className="border-border bg-muted text-muted-foreground">
            {titleCase(report.review_status)}
          </Badge>
          <Select
            aria-label="Export format"
            className="w-32"
            defaultValue=""
            onChange={(e) => {
              if (e.target.value) void exportAs(e.target.value as "PDF");
              e.target.value = "";
            }}
          >
            <option value="" disabled>
              Export…
            </option>
            <option value="PDF">PDF</option>
            <option value="XLSX">Excel</option>
            <option value="CSV">CSV</option>
            <option value="JSON">JSON</option>
          </Select>
          {busy ? <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" /> : <Download className="h-4 w-4 text-muted-foreground" />}
        </div>
      </header>

      <TruthScoreCard summary={report.summary} />

      {report.degradations.length > 0 ? (
        <div className="rounded-md border border-status-unsupported/40 bg-status-unsupported/10 p-4">
          <p className="text-xs font-semibold uppercase tracking-wide text-status-unsupported">
            Coverage caveats
          </p>
          <ul className="mt-2 list-inside list-disc space-y-1 text-sm">
            {report.degradations.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <ApprovalBar
        report={report}
        onChanged={(status) => setReport({ ...report, review_status: status })}
      />

      <nav className="flex gap-1 border-b" aria-label="Report sections">
        {tabs.map(([value, label, count]) => (
          <button
            key={value}
            type="button"
            onClick={() => setTab(value)}
            aria-current={tab === value ? "true" : undefined}
            className={cn(
              "-mb-px border-b-2 px-4 py-2 text-sm transition-colors",
              tab === value
                ? "border-primary font-medium text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {label}
            <span className="ml-1.5 text-xs tabular-nums text-muted-foreground">{count}</span>
          </button>
        ))}
      </nav>

      {tab === "claims" ? <ClaimViewer verdicts={report.verdicts} /> : null}
      {tab === "findings" ? <FindingsPanel findings={report.findings} /> : null}
      {tab === "remediation" ? (
        <RemediationPanel items={report.remediation} summary={report.remediation_summary} />
      ) : null}
      {tab === "history" ? <HistoryPanel history={history} currentId={report.id} /> : null}
    </div>
  );
}

function ApprovalBar({
  report,
  onChanged,
}: {
  report: ReportDetail;
  onChanged: (status: ReviewStatus) => void;
}) {
  const [comment, setComment] = React.useState("");
  const [error, setError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const next = NEXT_STATUSES[report.review_status];

  async function move(status: ReviewStatus) {
    setBusy(true);
    setError(null);
    try {
      const updated = await api.transitionReview(report.id, status, comment);
      onChanged(updated.review_status);
      setComment("");
    } catch (err) {
      setError(
        err instanceof ApiRequestError ? err.message : (err as Error).message ?? "Failed.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (next.length === 0) {
    return (
      <Card>
        <CardContent className="pt-5 text-sm text-muted-foreground">
          This report is {titleCase(report.review_status).toLowerCase()}. No further workflow
          transitions are available.
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Approval workflow</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {report.blocking_count > 0 ? (
          <p className="rounded-md border border-status-false/40 bg-status-false/10 p-3 text-sm text-status-false">
            {report.blocking_count} item{report.blocking_count === 1 ? "" : "s"} block
            publication. Approval is refused until they are resolved and verification is re-run.
          </p>
        ) : null}

        <Input
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          placeholder="Comment (recorded in the approval trail)"
        />

        <div className="flex flex-wrap gap-2">
          {next.map((status) => (
            <Button
              key={status}
              size="sm"
              variant={status === "APPROVED" || status === "PUBLISHED" ? "default" : "outline"}
              disabled={busy}
              onClick={() => void move(status)}
            >
              {titleCase(status)}
            </Button>
          ))}
        </div>

        {error ? <p className="text-sm text-destructive">{error}</p> : null}
      </CardContent>
    </Card>
  );
}

function HistoryPanel({
  history,
  currentId,
}: {
  history: ReportSummary[];
  currentId: string;
}) {
  if (history.length === 0) {
    return <p className="text-sm text-muted-foreground">No earlier versions of this document.</p>;
  }

  return (
    <ol className="space-y-2">
      {history.map((entry) => (
        <li
          key={entry.id}
          className={cn(
            "flex items-center gap-3 rounded-md border p-3",
            entry.id === currentId && "border-primary/40 bg-accent/40",
          )}
        >
          <History className="h-4 w-4 shrink-0 text-muted-foreground" />
          <span className="text-sm font-medium tabular-nums">v{entry.version}</span>
          <span className="text-sm tabular-nums">{entry.truth_score.toFixed(1)}</span>
          <span className="text-sm text-muted-foreground">{titleCase(entry.review_status)}</span>
          <span className="ml-auto text-xs text-muted-foreground">
            {formatDate(entry.created_at)}
          </span>
        </li>
      ))}
    </ol>
  );
}
