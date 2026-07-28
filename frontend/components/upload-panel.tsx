"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { FileUp, Link2, Loader2, Type } from "lucide-react";

import { Button, Card, CardContent, CardHeader, CardTitle, Input, Label, Progress, Select, Textarea } from "@/components/ui/primitives";
import { ApiRequestError, api } from "@/lib/api";
import type { ContentType, DealerSummary, RunSummary } from "@/lib/types";
import { cn, titleCase } from "@/lib/utils";

const CONTENT_TYPES: ContentType[] = [
  "BLOG_ARTICLE",
  "VEHICLE_RESEARCH_PAGE",
  "LANDING_PAGE",
  "MODEL_COMPARISON_PAGE",
  "FINANCE_PAGE",
  "LEASE_PAGE",
  "VEHICLE_DESCRIPTION_PAGE",
  "DEALER_SERVICE_PAGE",
  "SEO_CONTENT",
  "MARKETING_CONTENT",
  "OTHER",
];

type Mode = "text" | "file" | "url";

/**
 * Content intake.
 *
 * The dealership selector is first and required: the engine cannot verify anything
 * until it knows whose knowledge base to check against, and making that the first
 * field rather than a buried dropdown reflects that.
 */
export function UploadPanel({ dealers }: { dealers: DealerSummary[] }) {
  const router = useRouter();
  const [mode, setMode] = React.useState<Mode>("text");
  const [dealer, setDealer] = React.useState(dealers[0]?.slug ?? "");
  const [contentType, setContentType] = React.useState<ContentType>("BLOG_ARTICLE");
  const [text, setText] = React.useState("");
  const [title, setTitle] = React.useState("");
  const [url, setUrl] = React.useState("");
  const [renderJs, setRenderJs] = React.useState(false);
  const [file, setFile] = React.useState<File | null>(null);
  const [run, setRun] = React.useState<RunSummary | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);

  const selected = dealers.find((d) => d.slug === dealer);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      let started: RunSummary;
      if (mode === "text") {
        started = await api.verifyText({
          dealer_slug: dealer,
          content: text,
          content_type: contentType,
          title: title || null,
        });
      } else if (mode === "file") {
        if (!file) throw new Error("Choose a file to verify.");
        started = await api.verifyUpload(dealer, contentType, file);
      } else {
        started = await api.verifyUrl({
          dealer_slug: dealer,
          url,
          content_type: contentType,
          render_javascript: renderJs,
        });
      }
      setRun(started);
      void poll(started.id);
    } catch (err) {
      setError(
        err instanceof ApiRequestError ? err.message : (err as Error).message ?? "Upload failed.",
      );
      setBusy(false);
    }
  }

  async function poll(runId: string) {
    for (let attempt = 0; attempt < 600; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      try {
        const current = await api.getRun(runId);
        setRun(current);
        if (current.status === "COMPLETED" && current.report_id) {
          router.push(`/reports/${current.report_id}`);
          return;
        }
        if (current.status === "FAILED") {
          setError(current.error ?? "Verification failed.");
          setBusy(false);
          return;
        }
      } catch {
        /* transient; keep polling */
      }
    }
    setError("Verification is taking longer than expected. Check the runs list.");
    setBusy(false);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Verify content</CardTitle>
        <div className="flex gap-1 pt-2">
          {([
            ["text", Type, "Paste"],
            ["file", FileUp, "Upload"],
            ["url", Link2, "URL"],
          ] as const).map(([value, Icon, label]) => (
            <Button
              key={value}
              type="button"
              size="sm"
              variant={mode === value ? "secondary" : "ghost"}
              onClick={() => setMode(value)}
            >
              <Icon className="h-3.5 w-3.5" />
              {label}
            </Button>
          ))}
        </div>
      </CardHeader>

      <CardContent>
        <form onSubmit={submit} className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="dealer">Dealership</Label>
              <Select
                id="dealer"
                value={dealer}
                onChange={(e) => setDealer(e.target.value)}
                required
              >
                {dealers.map((d) => (
                  <option key={d.slug} value={d.slug}>
                    {d.name} — {d.brand}
                  </option>
                ))}
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="content-type">Content type</Label>
              <Select
                id="content-type"
                value={contentType}
                onChange={(e) => setContentType(e.target.value as ContentType)}
              >
                {CONTENT_TYPES.map((value) => (
                  <option key={value} value={value}>
                    {titleCase(value)}
                  </option>
                ))}
              </Select>
            </div>
          </div>

          {selected && !selected.is_populated ? (
            <p className="rounded-md border border-status-unsupported/40 bg-status-unsupported/10 p-3 text-xs leading-relaxed text-status-unsupported">
              <strong>{selected.name}</strong> has not completed knowledge-base intake
              {selected.intake_gaps.length > 0
                ? ` (missing: ${selected.intake_gaps.slice(0, 3).join(", ")}${selected.intake_gaps.length > 3 ? "…" : ""})`
                : ""}
              . Dealer-level claims will correctly resolve to <em>Unsupported</em> until it is
              completed.
            </p>
          ) : null}

          {mode === "text" ? (
            <>
              <div className="space-y-1.5">
                <Label htmlFor="title">Title (optional)</Label>
                <Input
                  id="title"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="2026 Camry Research Page"
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="content">Content</Label>
                <Textarea
                  id="content"
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  required
                  placeholder="Paste plain text, Markdown, or HTML…"
                  className="min-h-[220px] font-mono text-[0.8125rem]"
                />
              </div>
            </>
          ) : null}

          {mode === "file" ? (
            <div className="space-y-1.5">
              <Label htmlFor="file">File</Label>
              <Input
                id="file"
                type="file"
                accept=".txt,.md,.html,.htm,.pdf,.docx"
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                required
              />
              <p className="text-xs text-muted-foreground">
                Plain text, Markdown, HTML, PDF, or DOCX. Headings, tables, and lists are
                preserved so every claim keeps a precise location.
              </p>
            </div>
          ) : null}

          {mode === "url" ? (
            <div className="space-y-3">
              <div className="space-y-1.5">
                <Label htmlFor="url">Page URL</Label>
                <Input
                  id="url"
                  type="url"
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  required
                  placeholder="https://example.com/new-vehicles/2026-camry"
                />
              </div>
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={renderJs}
                  onChange={(e) => setRenderJs(e.target.checked)}
                  className="h-4 w-4 rounded border-input"
                />
                Render JavaScript
                <span className="text-xs text-muted-foreground">
                  (slower; needed for inventory and offer widgets)
                </span>
              </label>
            </div>
          ) : null}

          {error ? (
            <p className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
              {error}
            </p>
          ) : null}

          {run && busy ? (
            <div className="space-y-2 rounded-md border bg-muted/40 p-3">
              <div className="flex items-center gap-2 text-sm">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                <span className="font-medium">{titleCase(run.status)}</span>
                <span className="text-muted-foreground">{run.stage_detail}</span>
              </div>
              <Progress value={run.progress} />
            </div>
          ) : null}

          <Button type="submit" disabled={busy || !dealer} className={cn(busy && "opacity-70")}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
            {busy ? "Verifying…" : "Run verification"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
