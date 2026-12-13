import { useMemo, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { api, ApiError, type RFQDetail } from "../api/client";
import { cx } from "../lib/format";
import { Badge, Button, Panel, inputCls } from "@/components/ui/primitives";

type Decision = { action: "send" | "skip"; subject: string; body: string };

export function ExceptionReviewPanel({ rfq, onChanged }: { rfq: RFQDetail; onChanged: () => void }) {
  const drafts = useMemo(() => rfq.follow_ups.filter((f) => f.status === "DRAFT"), [rfq.follow_ups]);
  const [decisions, setDecisions] = useState<Record<string, Decision>>(() =>
    Object.fromEntries(drafts.map((f) => [f.followup_id, { action: "send", subject: f.subject, body: f.body }])),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const vendorName = (id: string) => rfq.vendors.find((v) => v.vendor_id === id)?.name ?? "Vendor";
  const set = (id: string, patch: Partial<Decision>) => setDecisions((d) => ({ ...d, [id]: { ...d[id], ...patch } }));

  const sendCount = Object.values(decisions).filter((d) => d.action === "send").length;

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.resolveExceptions(
        rfq.id,
        drafts.map((f) => ({ followup_id: f.followup_id, ...(decisions[f.followup_id] ?? { action: "skip" }) })),
      );
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't submit your decisions");
    } finally {
      setBusy(false);
    }
  };

  if (!drafts.length) return null;

  return (
    <Panel
      tone="accent"
      title={
        <span className="flex flex-wrap items-center gap-2">
          {drafts.length} quote{drafts.length > 1 ? "s" : ""} need{drafts.length > 1 ? "" : "s"} a decision
          <Badge tone="accent">Waiting for you</Badge>
        </span>
      }
    >
      <div className="divide-y divide-line">
        {drafts.map((f) => {
          const d = decisions[f.followup_id];
          return (
            <div key={f.followup_id} className="grid gap-4 p-4 lg:grid-cols-[minmax(0,280px)_minmax(0,1fr)]">
              <div>
                <p className="font-medium">{vendorName(f.vendor_id)}</p>
                <ul className="mt-2 space-y-1.5">
                  {f.reasons.map((r) => (
                    <li key={r} className="flex gap-2 text-[13px] text-ink-muted">
                      <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-accent" aria-hidden />
                      {r}
                    </li>
                  ))}
                </ul>
                <div className="mt-3 inline-flex rounded-lg border border-line p-0.5" role="radiogroup" aria-label={`Action for ${vendorName(f.vendor_id)}`}>
                  {(["send", "skip"] as const).map((a) => (
                    <button
                      key={a}
                      role="radio"
                      aria-checked={d.action === a}
                      onClick={() => set(f.followup_id, { action: a })}
                      className={cx(
                        "cursor-pointer rounded-md px-3 py-1 text-[13px] transition-colors",
                        d.action === a ? (a === "send" ? "bg-work text-white" : "bg-raised text-ink") : "text-ink-muted hover:text-ink",
                      )}
                    >
                      {a === "send" ? "Send follow-up" : "Accept as is"}
                    </button>
                  ))}
                </div>
              </div>
              <div className={cx("space-y-2 transition-opacity", d.action === "skip" && "pointer-events-none opacity-40")}>
                <input aria-label="Follow-up subject" value={d.subject} onChange={(e) => set(f.followup_id, { subject: e.target.value })} className={inputCls} />
                <textarea aria-label="Follow-up body" rows={8} value={d.body} onChange={(e) => set(f.followup_id, { body: e.target.value })} className={inputCls + " leading-relaxed"} />
              </div>
            </div>
          );
        })}
      </div>
      <footer className="flex flex-wrap items-center justify-end gap-3 border-t border-line px-4 py-4">
        {error && <p role="alert" className="mr-auto text-sm text-rose">{error}</p>}
        <Button variant="accent" onClick={submit} loading={busy}>
          {sendCount ? `Send ${sendCount} follow-up${sendCount > 1 ? "s" : ""}` : "Accept quotes as they are"}
        </Button>
      </footer>
    </Panel>
  );
}
