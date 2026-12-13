import { useEffect, useMemo, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { ExternalLink, Lock, Mail, Plus, ShieldCheck, X } from "lucide-react";
import { api, ApiError, type RFQDetail, type Vendor } from "../api/client";
import { cx } from "../lib/format";
import { Badge, Button, Empty, Panel, Toggle, inputCls } from "@/components/ui/primitives";

type Drafts = Record<string, { subject: string; body: string }>;

function ScoreBar({ score }: { score: number }) {
  const tone = score >= 75 ? "bg-emerald" : score >= 50 ? "bg-work" : "bg-ink-faint";
  return (
    <div className="flex items-center gap-2" aria-label={`Bulk fit ${score} out of 100`}>
      <div className="h-1.5 w-16 overflow-hidden rounded-full bg-line">
        <div className={cx("h-full rounded-full", tone)} style={{ width: `${score}%` }} />
      </div>
      <span className="num w-7 text-right text-xs text-ink-muted">{score}</span>
    </div>
  );
}

function EmailCell({ rfqId, v, onSaved }: { rfqId: string; v: Vendor; onSaved: (v: Vendor) => void }) {
  const [val, setVal] = useState(v.contact_email ?? "");
  const [state, setState] = useState<"idle" | "saving" | "error">("idle");
  useEffect(() => setVal(v.contact_email ?? ""), [v.contact_email]);

  const save = async () => {
    const next = val.trim().toLowerCase();
    if (next === (v.contact_email ?? "") || !next) return;
    setState("saving");
    try {
      onSaved(await api.patchVendor(rfqId, v.vendor_id, { contact_email: next }));
      setState("idle");
    } catch {
      setState("error");
    }
  };
  return (
    <div className="min-w-[210px]">
      <input
        type="email"
        value={val}
        aria-label={`Contact email for ${v.name}`}
        placeholder="Add a contact email"
        onChange={(e) => setVal(e.target.value)}
        onBlur={save}
        onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
        className={cx(inputCls, "h-8 py-1 text-[13px]", !v.contact_email && "border-accent/50", state === "error" && "border-rose")}
      />
      <p className="mt-1 truncate text-[11px] text-ink-faint">
        {state === "error"
          ? "That doesn't look like a valid email"
          : v.contact_source_url && v.contact_source_url.startsWith("http")
            ? <>Found on <a className="underline decoration-dotted hover:text-ink" href={v.contact_source_url} target="_blank" rel="noreferrer">{new URL(v.contact_source_url).pathname || "/"}</a></>
            : v.contact_source_url ?? "No published email found"}
      </p>
    </div>
  );
}

export function VendorApprovalPanel({ rfq, onChanged, sandboxLocked }: { rfq: RFQDetail; onChanged: () => void; sandboxLocked?: boolean }) {
  const [vendors, setVendors] = useState<Vendor[]>(rfq.vendors);
  const [selected, setSelected] = useState<Set<string>>(() => new Set(rfq.vendors.filter((v) => v.contact_email && v.bulk_fit_score >= 60).map((v) => v.vendor_id)));
  const [sandbox, setSandbox] = useState(Boolean(rfq.sandbox_redirect_email) || !!sandboxLocked);
  const [redirect, setRedirect] = useState(rfq.sandbox_redirect_email ?? "");
  const [adding, setAdding] = useState(false);
  const [newV, setNewV] = useState({ name: "", contact_email: "", website: "" });
  const [drafts, setDrafts] = useState<Drafts | null>(null);
  const [loadingDrafts, setLoadingDrafts] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => setVendors(rfq.vendors), [rfq.vendors]);

  const chosen = useMemo(() => vendors.filter((v) => selected.has(v.vendor_id)), [vendors, selected]);
  const missingEmail = chosen.filter((v) => !v.contact_email);

  const toggle = (id: string) =>
    setSelected((s) => {
      const n = new Set(s);
      n.has(id) ? n.delete(id) : n.add(id);
      return n;
    });

  const replaceVendor = (nv: Vendor) => setVendors((vs) => vs.map((v) => (v.vendor_id === nv.vendor_id ? nv : v)));

  const addVendor = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const v = await api.addVendor(rfq.id, { name: newV.name, contact_email: newV.contact_email, website: newV.website || undefined });
      setVendors((vs) => [...vs.filter((x) => x.vendor_id !== v.vendor_id), v]);
      setSelected((s) => new Set(s).add(v.vendor_id));
      setNewV({ name: "", contact_email: "", website: "" });
      setAdding(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't add that vendor");
    }
  };

  const preview = async () => {
    setLoadingDrafts(true);
    setError(null);
    try {
      const d = await api.previewDrafts(rfq.id, [...selected]);
      setDrafts(Object.fromEntries(Object.entries(d).map(([k, v]) => [k, { subject: v.subject, body: v.body }])));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't draft the emails");
    } finally {
      setLoadingDrafts(false);
    }
  };

  const approve = async () => {
    setError(null);
    if (!chosen.length) return setError("Pick at least one vendor.");
    if (missingEmail.length) return setError(`Add a contact email for ${missingEmail.map((v) => v.name).join(", ")}.`);
    if (sandbox && !redirect.includes("@")) return setError("Enter the test inbox for Sandbox Safe Mode.");
    setSending(true);
    try {
      await api.approveVendors(rfq.id, {
        vendor_ids: [...selected],
        drafts: Object.fromEntries(Object.entries(drafts ?? {}).filter(([k]) => selected.has(k))),
        sandbox_enabled: sandbox,
        sandbox_redirect_email: sandbox ? redirect.trim() : null,
      });
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't send the RFQs");
    } finally {
      setSending(false);
    }
  };

  return (
    <Panel
      tone="accent"
      title={
        <span className="flex flex-wrap items-center gap-2">
          Choose who gets this RFQ
          <Badge tone="accent">Waiting for you</Badge>
        </span>
      }
      actions={
        <Button size="sm" variant="ghost" onClick={() => setAdding((a) => !a)}>
          {adding ? <X className="size-4" aria-hidden /> : <Plus className="size-4" aria-hidden />}
          {adding ? "Cancel" : "Add vendor"}
        </Button>
      }
    >
      <AnimatePresence initial={false}>
        {adding && (
          <motion.form
            onSubmit={addVendor}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            className="grid gap-2 overflow-hidden border-b border-line px-4 py-3 sm:grid-cols-[1fr_1fr_1fr_auto]"
          >
            <input required aria-label="Company name" placeholder="Company name" value={newV.name} onChange={(e) => setNewV({ ...newV, name: e.target.value })} className={inputCls} />
            <input required type="email" aria-label="Sales email" placeholder="sales@company.com" value={newV.contact_email} onChange={(e) => setNewV({ ...newV, contact_email: e.target.value })} className={inputCls} />
            <input aria-label="Website (optional)" placeholder="https://company.com (optional)" value={newV.website} onChange={(e) => setNewV({ ...newV, website: e.target.value })} className={inputCls} />
            <Button type="submit" variant="secondary">Add</Button>
          </motion.form>
        )}
      </AnimatePresence>

      {vendors.length === 0 ? (
        <Empty icon={<Mail className="size-8" />} title="No suppliers found in live search">
          Add vendors you already know with the button above, or start a new request with a broader description or location.
        </Empty>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] text-sm">
            <thead className="text-left text-[12px] text-ink-faint">
              <tr className="border-b border-line">
                <th className="w-10 px-4 py-2 font-medium"><span className="sr-only">Select</span></th>
                <th className="px-2 py-2 font-medium">Vendor</th>
                <th className="px-2 py-2 font-medium">Bulk fit</th>
                <th className="px-2 py-2 font-medium">Why it fits</th>
                <th className="px-2 py-2 pr-4 font-medium">Send to</th>
              </tr>
            </thead>
            <tbody>
              {vendors.map((v) => {
                const on = selected.has(v.vendor_id);
                return (
                  <tr key={v.vendor_id} className={cx("border-b border-line/60 align-top transition-colors", on ? "bg-accent/[0.05]" : "hover:bg-ink/[0.02]")}>
                    <td className="px-4 py-3">
                      <input
                        type="checkbox"
                        checked={on}
                        onChange={() => toggle(v.vendor_id)}
                        aria-label={`Send RFQ to ${v.name}`}
                        className="size-4 cursor-pointer accent-accent"
                      />
                    </td>
                    <td className="px-2 py-3">
                      <div className="font-medium">{v.name}</div>
                      <a href={v.website ?? `https://${v.domain}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-[12px] text-ink-muted hover:text-work-ink">
                        {v.domain} <ExternalLink className="size-3" aria-hidden />
                      </a>
                      {v.manually_added && <Badge className="ml-2">Added by you</Badge>}
                    </td>
                    <td className="px-2 py-3"><ScoreBar score={v.bulk_fit_score} /></td>
                    <td className="max-w-[300px] px-2 py-3 text-[13px] leading-snug text-ink-muted">
                      {v.fit_reasoning}
                      {v.source_urls.length > 0 && (
                        <div className="mt-1 flex flex-wrap gap-x-2 text-[11px]">
                          {v.source_urls.slice(0, 3).map((u, i) => (
                            <a key={u} href={u} target="_blank" rel="noreferrer" className="text-ink-faint underline decoration-dotted hover:text-ink">
                              source {i + 1}
                            </a>
                          ))}
                        </div>
                      )}
                    </td>
                    <td className="px-2 py-3 pr-4"><EmailCell rfqId={rfq.id} v={v} onSaved={replaceVendor} /></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <AnimatePresence>
        {drafts && (
          <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="space-y-3 border-t border-line px-4 py-4">
            <div className="flex items-center justify-between">
              <p className="font-medium">Email drafts</p>
              <Button size="sm" variant="ghost" onClick={() => setDrafts(null)}>Use generated emails</Button>
            </div>
            {chosen.filter((v) => drafts[v.vendor_id]).map((v) => (
              <details key={v.vendor_id} className="group rounded-lg border border-line bg-canvas/60">
                <summary className="cursor-pointer list-none px-3 py-2 text-sm">
                  <span className="font-medium">{v.name}</span>
                  <span className="ml-2 text-ink-faint">{drafts[v.vendor_id].subject}</span>
                </summary>
                <div className="space-y-2 border-t border-line p-3">
                  <input
                    aria-label={`Subject for ${v.name}`}
                    value={drafts[v.vendor_id].subject}
                    onChange={(e) => setDrafts({ ...drafts, [v.vendor_id]: { ...drafts[v.vendor_id], subject: e.target.value } })}
                    className={inputCls}
                  />
                  <textarea
                    aria-label={`Body for ${v.name}`}
                    rows={12}
                    value={drafts[v.vendor_id].body}
                    onChange={(e) => setDrafts({ ...drafts, [v.vendor_id]: { ...drafts[v.vendor_id], body: e.target.value } })}
                    className={inputCls + " num text-[12.5px] leading-relaxed"}
                  />
                </div>
              </details>
            ))}
          </motion.div>
        )}
      </AnimatePresence>

      <footer className="flex flex-col gap-4 border-t border-line px-4 py-4 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex flex-wrap items-center gap-3">
          <Toggle id="sandbox-approve" checked={sandbox || !!sandboxLocked} onChange={setSandbox} label="Sandbox Safe Mode" disabled={sandboxLocked} />
          <label htmlFor="sandbox-approve" className="flex cursor-pointer items-center gap-1.5 text-sm">
            <ShieldCheck className={cx("size-4", sandbox ? "text-emerald" : "text-ink-faint")} aria-hidden /> Sandbox Safe Mode
          </label>
          {sandbox ? (
            <input type="email" aria-label="Test inbox" value={redirect} onChange={(e) => setRedirect(e.target.value)} placeholder="test inbox" className={inputCls + " h-8 w-60 py-1 text-[13px]"} />
          ) : (
            <span className="text-[13px] text-accent-ink">Real vendors will be emailed</span>
          )}
          {sandboxLocked && (
            <span className="flex items-center gap-1 text-[12px] text-ink-faint">
              <Lock className="size-3.5" aria-hidden /> Live sending locked
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {error && <p role="alert" className="mr-2 text-sm text-rose">{error}</p>}
          <Button variant="secondary" onClick={preview} loading={loadingDrafts} disabled={!selected.size}>
            Preview emails
          </Button>
          <Button variant="accent" onClick={approve} loading={sending} disabled={!selected.size}>
            Approve & send {selected.size || ""} RFQ{selected.size === 1 ? "" : "s"}
          </Button>
        </div>
      </footer>
    </Panel>
  );
}
