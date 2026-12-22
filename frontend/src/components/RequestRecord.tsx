import type { ReactNode } from "react";
import type { RFQDetail } from "@/api/client";
import { Badge } from "@/components/ui/primitives";
import { timeAgo } from "@/lib/format";

const EVENT_LABEL: Record<string, string> = {
  rfq_created: "Request created",
  spec_parsed: "Requirements extracted",
  vendor_edited: "Vendor edited",
  vendor_added: "Vendor added",
  vendors_approved: "Vendors approved",
  rfqs_sent: "RFQs sent",
  reply_captured: "Reply received",
  quote_parsed: "Quote parsed",
  exceptions_resolved: "Review decided",
  followup_approved: "Follow-up approved",
  run_retried: "Run retried",
  rfq_closed_manually: "Request closed",
};

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="pg-card overflow-hidden">
      <summary className="cursor-pointer px-4 py-3 text-sm text-ink-muted">{title}</summary>
      <div className="max-h-[28rem] divide-y divide-line overflow-y-auto border-t border-line text-[13px]">{children}</div>
    </details>
  );
}

/** What happened on a request: who was considered, what was sent, what came back, and every step with its time. */
export function RequestRecord({ rfq }: { rfq: RFQDetail }) {
  const name = (id: string) => rfq.vendors.find((v) => v.vendor_id === id)?.name ?? "Vendor";
  return (
    <>
      <Section title={`Vendors considered (${rfq.vendors.length} found, ${rfq.vendors.filter((v) => v.approved).length} approved)`}>
        {rfq.vendors.map((v) => (
          <div key={v.vendor_id} className="grid gap-x-4 gap-y-1 px-4 py-3 sm:grid-cols-[minmax(0,14rem)_minmax(0,1fr)_auto]">
            <div>
              <p className="font-medium">{v.name}</p>
              <p className="text-ink-faint">Fit score <span className="num">{v.bulk_fit_score}</span>/100</p>
            </div>
            <p className="text-ink-muted">{v.fit_reasoning}</p>
            <div><Badge tone={v.approved ? "emerald" : "muted"}>{v.approved ? "Approved" : "Not contacted"}</Badge></div>
          </div>
        ))}
      </Section>

      <Section title={`Sent RFQs and replies (${rfq.sent_threads.length} sent, ${rfq.inbound_messages.length} received)`}>
        {rfq.sent_threads.map((t) => (
          <details key={t.vendor_id} className="px-4 py-2">
            <summary className="cursor-pointer">
              <span className="inline-flex w-[calc(100%-1.25rem)] flex-wrap items-center justify-between gap-2 align-middle">
                <span>{name(t.vendor_id)}</span>
                <span className="text-ink-muted">{t.intended && t.intended !== t.to ? `${t.intended}, redirected to ${t.to}` : t.to}</span>
                <Badge tone={t.status === "SENT" ? "emerald" : t.status === "FAILED" ? "rose" : "muted"}>{t.status.toLowerCase()}</Badge>
              </span>
            </summary>
            <p className="mt-2 font-medium">{t.subject}</p>
            <pre className="mt-1 whitespace-pre-wrap rounded-xl bg-canvas p-3 font-sans leading-relaxed text-ink-muted">{t.body}</pre>
          </details>
        ))}
        {rfq.inbound_messages.map((m) => (
          <div key={m.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2">
            <span className="truncate">Reply from {m.from}</span>
            <span className="text-ink-muted">{m.attachments.map((a) => a.filename).join(", ") || "no attachments"}</span>
            <span className="text-ink-faint">{timeAgo(m.received_at)}</span>
          </div>
        ))}
      </Section>

      <Section title={`Audit trail (${rfq.audit.length} events)`}>
        {rfq.audit.map((a) => (
          <div key={a.id} className="grid gap-x-4 gap-y-0.5 px-4 py-2 sm:grid-cols-[10rem_4.5rem_minmax(0,1fr)_auto]">
            <span className="font-medium">{EVENT_LABEL[a.event] ?? a.event.replaceAll("_", " ")}</span>
            <span className="text-ink-faint">{a.actor === "human" ? "You" : a.actor === "vendor" ? "Vendor" : "System"}</span>
            <span className="break-words text-ink-muted">{a.detail}</span>
            <time dateTime={a.at} title={new Date(a.at).toLocaleString()} className="text-ink-faint">{timeAgo(a.at)}</time>
          </div>
        ))}
      </Section>
    </>
  );
}
