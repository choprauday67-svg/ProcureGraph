import { useState } from "react";
import { FlaskConical, Loader2 } from "lucide-react";
import { api, ApiError } from "@/api/client";
import { FlipLabel } from "@/components/ui/procure-hero";
import { navigate } from "@/lib/router";
import { cn } from "@/lib/utils";

/** Opens a private sample workspace. No account, no email access. */
export function TryDemoButton({ className, errorClassName }: { className?: string; errorClassName?: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const go = async () => {
    setBusy(true);
    setError(null);
    try {
      const { rfq_id } = await api.startDemo();
      navigate(`/app?rfq=${encodeURIComponent(rfq_id)}`);
    } catch (err) {
      setError(err instanceof ApiError && err.status === 429 ? err.message : "The demo couldn't start. Please try again.");
      setBusy(false);
    }
  };

  return (
    <>
      <button
        type="button"
        onClick={go}
        disabled={busy}
        aria-busy={busy}
        className={cn(
          "pg-flip inline-flex h-13 cursor-pointer items-center justify-center rounded-full bg-pg-accent px-7 text-[16px] font-medium text-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-pg-ink disabled:cursor-wait disabled:opacity-80 sm:h-14",
          className,
        )}
      >
        <FlipLabel className="gap-2.5">
          {busy ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <FlaskConical className="size-4" strokeWidth={1.8} aria-hidden />}
          {busy ? "Opening the demo…" : "Try Live Demo (No Sign-In)"}
        </FlipLabel>
      </button>
      {error && <p role="alert" className={cn("w-full text-[13.5px] text-rose", errorClassName)}>{error}</p>}
    </>
  );
}
