import { Suspense, lazy, useEffect, useState } from "react";
import { Lock, ShieldCheck } from "lucide-react";
import { api, ApiError, type RFQSummary } from "../api/client";
import { usePrefersReducedMotion } from "../hooks/useLive";
import { Button, Field, Toggle, inputCls } from "./ui";
import { TiltCard } from "./TiltCard";

const GraphHero3D = lazy(() => import("./GraphHero3D"));

const EXAMPLES = [
  { label: "500 business laptops", text: "Need 500 business laptops, 16GB RAM, 512GB SSD, Windows 11 Pro, delivered to Bengaluru within 3 weeks, budget ₹55,000/unit" },
  { label: "1,200 office chairs", text: "1,200 ergonomic office chairs with lumbar support and 5-year warranty for our Pune campus, needed in 30 days, ₹9,500 per chair" },
  { label: "300 4K monitors", text: "300 x 27-inch 4K monitors with USB-C power delivery, delivery to Gurugram in 2 weeks, budget ₹26,000 each" },
];

export function RFQIntakeForm({ onCreated, gmailEmail, sandboxLocked }: { onCreated: (r: RFQSummary) => void; gmailEmail?: string; sandboxLocked?: boolean }) {
  const reduced = usePrefersReducedMotion();
  const [prompt, setPrompt] = useState("");
  const [sandbox, setSandbox] = useState(true);
  const [redirect, setRedirect] = useState(gmailEmail ?? "");
  useEffect(() => {
    if (gmailEmail && !redirect) setRedirect(gmailEmail);
  }, [gmailEmail]); // eslint-disable-line react-hooks/exhaustive-deps
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (prompt.trim().length < 10) return setError("Describe what you need to buy: item, quantity, where, by when and budget.");
    if (sandbox && !redirect.includes("@")) return setError("Sandbox Safe Mode needs a test inbox to send RFQs to.");
    setBusy(true);
    try {
      onCreated(await api.createRfq(prompt.trim(), sandbox ? redirect.trim() : null));
      setPrompt("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't reach the ProcureGraph API. Is the backend running on port 8000?");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="relative h-full min-h-0 overflow-y-auto">
      {/* the graph lives behind the form, fading out toward the copy */}
      <div
        aria-hidden
        className="pointer-events-none absolute inset-y-0 right-0 w-full opacity-50 md:w-[68%] md:opacity-100"
      >
        <Suspense fallback={null}>
          <GraphHero3D animate={!reduced} />
        </Suspense>
        {/* gradient overlay instead of a CSS mask: masks can blank WebGL canvases in some browsers */}
        <div className="absolute inset-y-0 left-0 w-1/2 bg-gradient-to-r from-canvas via-canvas/70 to-transparent" />
      </div>
      <div className="relative z-10 max-w-2xl p-4 sm:p-8 xl:p-12">
        <h1 className="max-w-xl text-3xl font-semibold leading-[1.15] tracking-tight sm:text-[36px]">
          Tell us what you need to buy. We'll find suppliers, send the RFQs and line up the quotes.
        </h1>
        <p className="mt-4 max-w-lg text-ink-muted">
          Every vendor comes from a live web search, every RFQ goes out from your Gmail, and every reply, in whatever
          format, lands in one comparison table. You approve who gets contacted and anything that looks off.
        </p>

        <TiltCard className="mt-8 max-w-xl rounded-2xl" max={4}>
          <form onSubmit={submit} className="space-y-5 rounded-2xl border border-line bg-surface/95 p-5 shadow-[0_30px_80px_-30px_rgb(99_102_241/0.45)]">
            <Field label="What do you need?" htmlFor="prompt">
              <textarea
                id="prompt"
                rows={4}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder="e.g. 500 business laptops, 16GB RAM, 512GB SSD, delivered to Bengaluru within 3 weeks, budget ₹55,000/unit"
                className={inputCls + " resize-y leading-relaxed"}
              />
            </Field>
            <div className="flex flex-wrap gap-2">
              <span className="py-1 text-xs text-ink-faint">Try:</span>
              {EXAMPLES.map((ex) => (
                <button
                  key={ex.label}
                  type="button"
                  onClick={() => setPrompt(ex.text)}
                  className="cursor-pointer rounded-full border border-line px-3 py-1 text-xs text-ink-muted transition-colors hover:border-indigo/60 hover:text-ink"
                  title={ex.text}
                >
                  {ex.label}
                </button>
              ))}
            </div>

            <div className="rounded-xl border border-line bg-canvas/60 p-4">
              <div className="flex items-start justify-between gap-4">
                <div className="flex gap-3">
                  <ShieldCheck className="mt-0.5 size-5 shrink-0 text-emerald" aria-hidden />
                  <div>
                    <label htmlFor="sandbox" className="cursor-pointer font-medium">Sandbox Safe Mode</label>
                    <p className="text-[13px] text-ink-muted">
                      RFQs go to your test inbox instead of real companies. Reply to them as the vendor to try the whole flow.
                    </p>
                  </div>
                </div>
                <Toggle id="sandbox" checked={sandbox || !!sandboxLocked} onChange={setSandbox} label="Sandbox Safe Mode" disabled={sandboxLocked} />
              </div>
              {sandbox ? (
                <input
                  type="email"
                  aria-label="Test inbox"
                  value={redirect}
                  onChange={(e) => setRedirect(e.target.value)}
                  placeholder="test-inbox@yourcompany.com"
                  className={inputCls + " mt-3"}
                />
              ) : (
                <p className="mt-3 rounded-lg bg-amber/10 px-3 py-2 text-[13px] text-amber-soft">
                  Live mode: approved vendors will receive real emails from your Gmail.
                </p>
              )}
              {sandboxLocked && (
                <p className="mt-2 flex items-center gap-1.5 text-[12px] text-ink-faint">
                  <Lock className="size-3.5" aria-hidden /> Live sending is locked on the server (SANDBOX_ONLY). Only your own inbox can receive mail.
                </p>
              )}
            </div>

            {error && <p role="alert" className="text-sm text-[#fb7185]">{error}</p>}
            <Button type="submit" variant="primary" loading={busy} className="w-full sm:w-auto">
              Start sourcing
            </Button>
          </form>
        </TiltCard>
      </div>
    </div>
  );
}
