import type { QuoteStatus, RFQStatus, SourceFormat } from "../api/client";

export function money(n: number | null | undefined, currency = "INR", compact = false) {
  if (n == null) return "—";
  try {
    return new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en-US", {
      style: "currency",
      currency,
      maximumFractionDigits: compact ? 1 : 0,
      notation: compact ? "compact" : "standard",
    }).format(n);
  } catch {
    return `${currency} ${n.toLocaleString()}`;
  }
}

export function timeAgo(iso: string | null | undefined) {
  if (!iso) return "";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

export const STATUS_LABEL: Record<RFQStatus, string> = {
  INTAKE: "Reading request",
  NEEDS_CLARIFICATION: "Needs detail",
  DISCOVERING: "Finding vendors",
  AWAITING_VENDOR_APPROVAL: "Your approval",
  SENDING: "Sending RFQs",
  AWAITING_QUOTES: "Waiting on quotes",
  EXCEPTION_REVIEW: "Your review",
  COMPLETED: "Complete",
  FAILED: "Failed",
};

/** amber = needs you, indigo = agent working, emerald = done, rose = broken */
export function statusTone(s: RFQStatus): "amber" | "indigo" | "emerald" | "rose" | "muted" {
  if (s === "AWAITING_VENDOR_APPROVAL" || s === "EXCEPTION_REVIEW" || s === "NEEDS_CLARIFICATION") return "amber";
  if (s === "COMPLETED") return "emerald";
  if (s === "FAILED") return "rose";
  if (s === "AWAITING_QUOTES") return "muted";
  return "indigo";
}

export const FORMAT_LABEL: Record<SourceFormat, string> = {
  unstructured_text: "Email text",
  json: "JSON",
  csv: "CSV",
  html_table: "Table",
  pdf: "PDF",
  excel: "Excel",
  mixed: "Mixed",
};

export const QUOTE_STATUS_LABEL: Record<QuoteStatus, string> = {
  complete_quote: "Complete",
  partial_quote: "Partial",
  clarification_needed: "Has questions",
  declined: "Declined",
};

export const FIELD_LABEL: Record<string, string> = {
  unit_price: "unit price",
  tax_rate_percent: "tax rate",
  shipping_cost: "shipping",
  lead_time_days: "lead time",
  warranty_terms: "warranty",
  payment_terms: "payment terms",
};

export function cx(...c: (string | false | null | undefined)[]) {
  return c.filter(Boolean).join(" ");
}
