// Typed client for the ProcureGraph FastAPI backend. Types mirror the Pydantic models.

export type RFQStatus =
  | "INTAKE"
  | "NEEDS_CLARIFICATION"
  | "DISCOVERING"
  | "AWAITING_VENDOR_APPROVAL"
  | "SENDING"
  | "AWAITING_QUOTES"
  | "EXCEPTION_REVIEW"
  | "COMPLETED"
  | "FAILED";

export type SourceFormat = "unstructured_text" | "json" | "csv" | "html_table" | "pdf" | "excel" | "mixed";
export type QuoteStatus = "complete_quote" | "partial_quote" | "clarification_needed" | "declined";

export interface SpecItem { name: string; value: string }
export interface RFQSpec {
  item: string;
  category: string;
  quantity: number;
  unit: string;
  specs: SpecItem[];
  preferred_brands: string[];
  deadline_days: number | null;
  target_budget_per_unit: number | null;
  currency: string;
  delivery_location: string | null;
  additional_requirements: string[];
  clarifications_needed: string[];
}

export interface RFQSummary {
  id: string;
  raw_prompt: string;
  status: RFQStatus;
  rfq_spec: Partial<RFQSpec>;
  sandbox_redirect_email: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface Vendor {
  vendor_id: string;
  name: string;
  website: string | null;
  domain: string;
  contact_email: string | null;
  contact_source_url: string | null;
  bulk_fit_score: number;
  fit_reasoning: string | null;
  source_urls: string[];
  approved: boolean;
  approved_at: string | null;
  manually_added: boolean;
}

export interface NormalizedQuote {
  quote_id: string;
  vendor_id: string;
  vendor_name: string;
  source_format: SourceFormat;
  quote_status: QuoteStatus;
  unit_price: number | null;
  currency: string;
  tax_rate_percent: number | null;
  shipping_cost: number | null;
  total_landed_cost: number | null;
  lead_time_days: number | null;
  warranty_terms: string | null;
  payment_terms: string | null;
  specs_matched: boolean;
  missing_fields: string[];
  anomalies_or_notes: string[];
  confidence_score: number;
  created_at: string;
  // Versioning and ranking are computed by the server (services/costing.py)
  version: number;
  is_latest: boolean;
  rank: number | null;
  is_best: boolean;
  /** False when the reply came from someone who was never sent this RFQ. */
  sender_verified?: boolean;
  not_comparable_reason: string | null;
  base_currency: string;
  total_in_base_currency: number | null;
  // Absent on quotes stored before these fields existed
  tax_status?: "charged" | "included" | "exempt" | "not_stated";
  shipping_status?: "charged" | "included" | "not_stated";
  incoterms?: string | null;
}

export interface FollowUp {
  followup_id: string;
  vendor_id: string;
  quote_id: string | null;
  reasons: string[];
  subject: string;
  body: string;
  status: "DRAFT" | "APPROVED" | "SENT" | "SKIPPED" | "FAILED";
  approved_at: string | null;
  sent_at: string | null;
}

export interface SentThread {
  vendor_id: string;
  to: string;
  intended: string | null;
  subject: string;
  body: string;
  status: "PENDING" | "SENT" | "FAILED";
  gmail_thread_id: string | null;
  sent_at: string | null;
  error: string | null;
}

export interface InboundMessage {
  id: string;
  vendor_id: string | null;
  from: string;
  subject: string;
  received_at: string | null;
  detected_format: SourceFormat | null;
  attachments: { filename: string; mime_type: string; size: number; kind?: string; parsed?: boolean }[];
  processed: boolean;
}

export interface AuditEntry {
  id: string;
  actor: string;
  event: string;
  at: string;
  detail: string;
}

export interface RFQDetail extends RFQSummary {
  paused_at: string | null;
  busy: boolean;
  interrupts: unknown[];
  vendors: Vendor[];
  sent_threads: SentThread[];
  quotes: NormalizedQuote[];
  follow_ups: FollowUp[];
  inbound_messages: InboundMessage[];
  audit: AuditEntry[];
}

export interface Alert {
  id: string;
  rfq_id: string | null;
  level: "info" | "success" | "warning" | "critical";
  kind: string;
  message: string;
  payload: Record<string, unknown>;
  read: boolean;
  created_at: string;
}

export interface GmailStatus {
  connected: boolean;
  configured: boolean;
  /** A guest in the demo workspace: no Gmail behind it. */
  demo?: boolean;
  email?: string;
  connected_at?: string;
  error?: string;
}

export interface Health {
  status: "ok" | "degraded";
  database: boolean;
  checkpointer: boolean;
  startup_error: string | null;
  gmail: GmailStatus;
  listener: { running: boolean; last_poll: string | null; last_error: string | null; messages_captured: number };
  config: { gemini: boolean; gemini_model: string; tavily: boolean; google_oauth: boolean; encryption: boolean; sandbox_only?: boolean; demo?: boolean };
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (res.status === 401 && location.pathname.startsWith("/app") && path !== "/api/auth/me") {
    // Session expired or signed out in another tab: back to sign-in.
    history.replaceState(null, "", "/start");
    window.dispatchEvent(new PopStateEvent("popstate"));
  }
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const body = await res.json();
      msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg);
  }
  return res.json() as Promise<T>;
}

const post = <T,>(path: string, body?: unknown) => req<T>(path, { method: "POST", body: body ? JSON.stringify(body) : undefined });

export const api = {
  health: () => req<Health>("/api/health"),
  gmailStatus: () => req<GmailStatus>("/api/auth/gmail/status"),
  gmailConnectUrl: "/api/auth/gmail/start",
  gmailDisconnect: () => post<{ connected: false }>("/api/auth/gmail/disconnect"),
  me: () => req<{ email: string; plan: string; gmail: GmailStatus }>("/api/auth/me"),
  startDemo: () => post<{ email: string; demo: true; rfq_id: string }>("/api/auth/demo"),
  demoReset: () => post<{ rfq_id: string }>("/api/demo/reset"),
  simulateReply: () => post<{ rfq_id: string; from: string; caption: string; remaining: number }>("/api/demo/simulate-reply"),
  logout: () => post<{ signed_in: false }>("/api/auth/logout"),

  listRfqs: () => req<RFQSummary[]>("/api/rfqs"),
  getRfq: (id: string) => req<RFQDetail>(`/api/rfqs/${id}`),
  createRfq: (prompt: string, sandbox_redirect_email: string | null) =>
    post<RFQSummary>("/api/rfqs", { prompt, sandbox_redirect_email }),
  deleteRfq: (id: string) => req<{ ok: true }>(`/api/rfqs/${id}`, { method: "DELETE" }),
  retryRfq: (id: string) => post<{ ok: true }>(`/api/rfqs/${id}/retry`),
  completeRfq: (id: string) => post<{ ok: true }>(`/api/rfqs/${id}/complete`),

  patchVendor: (rfqId: string, vendorId: string, body: { contact_email?: string; name?: string }) =>
    req<Vendor>(`/api/rfqs/${rfqId}/vendors/${vendorId}`, { method: "PATCH", body: JSON.stringify(body) }),
  addVendor: (rfqId: string, body: { name: string; contact_email: string; website?: string }) =>
    post<Vendor>(`/api/rfqs/${rfqId}/vendors`, body),
  previewDrafts: (rfqId: string, vendor_ids: string[]) =>
    post<Record<string, { to: string; subject: string; body: string }>>(`/api/rfqs/${rfqId}/preview-drafts`, { vendor_ids }),
  approveVendors: (
    rfqId: string,
    body: { vendor_ids: string[]; drafts: Record<string, { subject: string; body: string }>; sandbox_enabled: boolean; sandbox_redirect_email: string | null },
  ) => post<{ ok: true; approved: number }>(`/api/rfqs/${rfqId}/approve-vendors`, body),
  resolveExceptions: (
    rfqId: string,
    decisions: { followup_id: string; action: "send" | "skip"; subject?: string; body?: string }[],
  ) => post<{ ok: true }>(`/api/rfqs/${rfqId}/exceptions/resolve`, { decisions }),

  listAlerts: (rfqId?: string) => req<Alert[]>(`/api/alerts${rfqId ? `?rfq_id=${encodeURIComponent(rfqId)}` : ""}`),
  markAllRead: () => post<{ ok: true }>("/api/alerts/read-all"),
};
