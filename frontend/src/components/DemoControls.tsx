import { useState } from "react";
import { FlaskConical, MailPlus, RotateCcw } from "lucide-react";
import { api, ApiError } from "@/api/client";
import { Button } from "@/components/ui/primitives";
import { GoogleG } from "@/components/ui/google-g";
import { navigate } from "@/lib/router";

const messageOf = (err: unknown) => (err instanceof ApiError ? err.message : "That didn't work. Please try again.");

export function DemoBanner() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reset = async () => {
    setBusy(true);
    setError(null);
    try {
      const { rfq_id } = await api.demoReset();
      location.assign(`/app?rfq=${encodeURIComponent(rfq_id)}`); // full reload: clears the old activity feed too
    } catch (err) {
      setError(messageOf(err));
      setBusy(false);
    }
  };

  return (
    <div role="status" className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-line bg-white px-4 py-2 text-[13px] text-ink-muted">
      <p className="flex min-w-0 flex-1 basis-72 items-start gap-2">
        <FlaskConical className="mt-0.5 size-4 shrink-0 text-accent" aria-hidden />
        <span>
          <span className="font-medium text-ink">Demo Mode</span> — Viewing a pre-loaded procurement workspace with simulated Gmail
          replies. Sign in with Google to run live RFQs.
          {error && <span role="alert" className="ml-2 text-rose">{error}</span>}
        </span>
      </p>
      <div className="flex items-center gap-2">
        <Button size="sm" variant="ghost" onClick={reset} loading={busy}>
          {!busy && <RotateCcw className="size-3.5" aria-hidden />} Reset demo
        </Button>
        <Button size="sm" variant="secondary" onClick={() => navigate("/start")}>
          <GoogleG className="size-4" /> Sign in with Google
        </Button>
      </div>
    </div>
  );
}

/** Delivers the next sample vendor reply and says what to look for in the table. */
export function SimulateReply({ onDone }: { onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ from: string; caption: string; remaining: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const finished = note?.remaining === 0;

  const play = async () => {
    setBusy(true);
    setError(null);
    try {
      setNote(await api.simulateReply());
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
      onDone();
    }
  };

  return (
    <section className="pg-card flex flex-wrap items-center gap-x-5 gap-y-3 px-5 py-4" aria-label="Simulate a vendor reply">
      <div className="min-w-0 flex-1 basis-80 text-[13.5px]" aria-live="polite">
        {note ? (
          <>
            <p className="font-medium">{note.from ? `Received from ${note.from.replace(/\s*<.*/, "")}` : "Reply received"}</p>
            <p className="mt-0.5 text-ink-muted">{note.caption}</p>
          </>
        ) : (
          <>
            <p className="font-medium">See a reply arrive</p>
            <p className="mt-0.5 text-ink-muted">
              A sample vendor email goes through the real matching, parsing and landed-cost code. Only the email and the AI's reading of it are pre-recorded.
            </p>
          </>
        )}
        {error && <p role="alert" className="mt-1 text-rose">{error}</p>}
      </div>
      <Button variant="primary" onClick={play} loading={busy} disabled={finished}>
        {!busy && <MailPlus className="size-4" aria-hidden />}
        {finished ? "All replies played" : busy ? "Reading the reply…" : note ? "Simulate another reply" : "Simulate Vendor Reply"}
      </Button>
    </section>
  );
}
