/**
 * Wire types mirroring `backend/app/schemas/api.py`.
 *
 * Hand-written rather than generated so the frontend can be read on its own; if you
 * add code generation from `/openapi.json`, this file is the contract to replace.
 */

export type VerificationStatus =
  | "VERIFIED"
  | "FALSE"
  | "UNSUPPORTED"
  | "AMBIGUOUS"
  | "OUTDATED"
  | "NEEDS_HUMAN_REVIEW";

export type Severity = "CRITICAL" | "HIGH" | "MEDIUM" | "LOW";

export type ReviewStatus =
  | "DRAFT"
  | "IN_REVIEW"
  | "CHANGES_REQUESTED"
  | "APPROVED"
  | "PUBLISHED"
  | "REJECTED";

export type RunStatus =
  | "QUEUED"
  | "INGESTING"
  | "EXTRACTING"
  | "VERIFYING"
  | "ANALYZING"
  | "REPORTING"
  | "COMPLETED"
  | "FAILED";

export type ContentType =
  | "BLOG_ARTICLE"
  | "VEHICLE_RESEARCH_PAGE"
  | "LANDING_PAGE"
  | "MODEL_COMPARISON_PAGE"
  | "FINANCE_PAGE"
  | "LEASE_PAGE"
  | "VEHICLE_DESCRIPTION_PAGE"
  | "DEALER_SERVICE_PAGE"
  | "SEO_CONTENT"
  | "MARKETING_CONTENT"
  | "OTHER";

export interface UserSummary {
  id: string;
  email: string;
  display_name: string;
  role: "ADMIN" | "QA_SPECIALIST" | "EDITOR" | "VIEWER";
  dealer_scopes: string[];
  permissions: string[];
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in_seconds: number;
  user: UserSummary;
}

export interface DealerSummary {
  slug: string;
  name: string;
  brand: string;
  dealer_group: string | null;
  website: string | null;
  status: string;
  trust_level: string;
  is_populated: boolean;
  intake_gaps: string[];
  record_count: number;
}

export interface DealerDetail extends DealerSummary {
  city: string | null;
  state: string | null;
  phones: Record<string, string>;
  departments: string[];
  inventory_count: number;
  lease_offer_count: number;
  finance_offer_count: number;
  approved_ctas: string[];
  qa_rule_count: number;
  spec_packs: string[];
}

export interface RunSummary {
  id: string;
  document_id: string;
  dealer_slug: string;
  content_type: ContentType;
  status: RunStatus;
  progress: number;
  stage_detail: string;
  started_at: string | null;
  finished_at: string | null;
  duration_seconds: number | null;
  error: string | null;
  report_id: string | null;
}

export interface Evidence {
  record_id: string;
  title: string;
  excerpt: string;
  source_type: string;
  source_label: string;
  trust_level: string;
  trust_label: string;
  can_substantiate: boolean;
  locator: string;
  collection: string;
  retrieval_score: number;
  validity: string;
  in_force: boolean;
}

export interface Verdict {
  id: string;
  claim_id: string;
  claim_text: string;
  claim_locator: string;
  category: string;
  status: VerificationStatus;
  severity: Severity;
  confidence: number;
  trusted_source: string | null;
  explanation: string;
  recommended_correction: string | null;
  missing_evidence: string[];
  policy_notes: string[];
  adjudicator: string;
  evidence: Evidence[];
}

export interface Finding {
  id: string;
  type: string;
  severity: Severity;
  title: string;
  description: string;
  recommendation: string;
  locators: string[];
  quotes: string[];
  hallucination_kind: string | null;
  detector: string;
}

export interface RemediationItem {
  order: number;
  severity: Severity;
  blocking: boolean;
  title: string;
  reason: string;
  action: string;
  locators: string[];
}

export interface ExecutiveSummary {
  total_claims: number;
  verified_claims: number;
  false_claims: number;
  unsupported_claims: number;
  ambiguous_claims: number;
  outdated_claims: number;
  needs_human_review_claims: number;
  contradictions: number;
  hallucinations: number;
  critical_errors: number;
  warnings: number;
  truth_score: number;
  publication_recommendation: string;
  coverage_ratio: number;
  unverified_source_warning: string | null;
}

export interface ReportSummary {
  id: string;
  run_id: string;
  document_id: string;
  dealer_slug: string;
  title: string;
  truth_score: number;
  review_status: ReviewStatus;
  created_at: string;
  version: number;
}

export interface ReportDetail {
  id: string;
  run_id: string;
  dealer_slug: string;
  dealer_name: string;
  brand: string;
  document_title: string;
  content_type: string;
  generated_at: string;
  engine_version: string;
  review_status: ReviewStatus;
  summary: ExecutiveSummary;
  verdicts: Verdict[];
  findings: Finding[];
  remediation: RemediationItem[];
  remediation_summary: string;
  blocking_count: number;
  degradations: string[];
}

export interface ApiError {
  error: { code: string; message: string; details: Record<string, unknown> };
}
