import { useEffect, useState } from "react";
import { ArrowRight, Lock, ShieldCheck } from "lucide-react";
import { api, ApiError, type RFQSummary } from "@/api/client";
import { FlipLabel } from "@/components/ui/procure-hero";
import { Field, Toggle, inputCls } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";

const EXAMPLES = [
  { label: "500 business laptops", text: "Need 500 business laptops, 16GB RAM, 512GB SSD, Windows 11 Pro, delivered to Bengaluru within 3 weeks, budget ₹55,000/unit" },
  { label: "1,200 office chairs", text: "1,200 ergonomic office chairs with lumbar support and 5-year warranty for our Pune campus, needed in 30 days, ₹9,500 per chair" },
  { label: "300 4K monitors", text: "300 x 27-inch 4K monitors with USB-C power delivery, delivery to Gurugram in 2 weeks, budget ₹26,000 each" },
];

/** The requirement form: a plain-English request plus where the RFQs go. Used in onboarding and for new requests. */
export function RFQIntakeForm({
  onCreated,
  gmailEmail,
  sandboxLocked,
  className,
}: {
  onCreated: (r: RFQSummary) => void;
  gmailEmail?: string;
  sandboxLocked?: boolean;
  className?: string;
}) {
  const [prompt, setPrompt] = useState("");
  const [sandbox, setSandbox] = useState(true);
  const [redirect, setRedirect] = useState(gmailEmail ?? "");
  useEffect(() => {
    if (gmailEmail && !redirect) setRedirect(gmailEmail);
  }, [gmailEmail]); // eslint-disable-line react-hooks/exhaustive-deps
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const safe = sandbox || !!sandboxLocked;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (prompt.trim().length < 10) return setError("Describe what you need to buy: item, quantity, where, by when and budget.");
    if (safe && !redirect.includes("@")) return setError("Sandbox mode needs an inbox to send the RFQs to.");
    setBusy(true);
    try {
      onCreated(await api.createRfq(prompt.trim(), safe ? redirect.trim() : null));
      setPrompt("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't reach the ProcureGraph API. Is the backend running on port 8000?");
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className={cn("pg-card space-y-5 p-5 sm:p-7", className)}>
      <Field label="What do you need to buy?" htmlFor="prompt">
        <textarea
          id="prompt"
          rows={4}
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder="e.g. 500 business laptops, 16GB RAM, 512GB SSD, delivered to Bengaluru within 3 weeks, budget ₹55,000/unit"
          className={inputCls + " resize-y text-[15px] leading-relaxed"}
        />
      </Field>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs text-ink-faint">Try:</span>
        {EXAMPLES.map((ex) => (
          <button
            key={ex.label}
            type="button"
            onClick={() => setPrompt(ex.text)}
            className="cursor-pointer rounded-full border border-line bg-white px-3 py-1 text-xs text-ink-muted transition-colors hover:border-accent/50 hover:text-ink"
            title={ex.text}
          >
            {ex.label}
          </button>
        ))}
      </div>

      <div className="rounded-2xl border border-line bg-canvas/70 p-4">
        <div className="flex items-start justify-between gap-4">
          <div className="flex gap-3">
            <ShieldCheck className="mt-0.5 size-5 shrink-0 text-emerald" aria-hidden />
            <div>
              <label htmlFor="sandbox" className="cursor-pointer font-medium">Sandbox mode</label>
              <p className="text-[13px] text-ink-muted">
                RFQs go to this inbox instead of real companies. Reply to them as the vendor to try the whole flow.
              </p>
            </div>
          </div>
          <Toggle id="sandbox" checked={safe} onChange={setSandbox} label="Sandbox mode" disabled={sandboxLocked} />
        </div>
        {safe ? (
          <input
            type="email"
            aria-label="Inbox that receives the RFQs"
            value={redirect}
            onChange={(e) => setRedirect(e.target.value)}
            placeholder="you@yourcompany.com"
            className={inputCls + " mt-3"}
          />
        ) : (
          <p className="mt-3 rounded-lg bg-accent/10 px-3 py-2 text-[13px] text-accent-ink">
            Live mode: approved vendors will receive real emails from your Gmail.
          </p>
        )}
        {sandboxLocked && (
          <p className="mt-2 flex items-center gap-1.5 text-[12px] text-ink-faint">
            <Lock className="size-3.5" aria-hidden /> Live sending is locked on this server. Only your own inbox can receive RFQs.
          </p>
        )}
      </div>

      {error && <p role="alert" className="text-sm text-rose">{error}</p>}
      <button
        type="submit"
        disabled={busy}
        className="pg-flip inline-flex h-12 w-full cursor-pointer items-center justify-center rounded-full bg-accent px-7 text-[15px] font-medium text-white disabled:cursor-wait disabled:opacity-70 sm:w-auto"
      >
        <FlipLabel className="gap-2">
          {busy ? "Reading your request…" : "Start sourcing"}
          <ArrowRight className="size-4" strokeWidth={1.8} aria-hidden />
        </FlipLabel>
      </button>
    </form>
  );
}
