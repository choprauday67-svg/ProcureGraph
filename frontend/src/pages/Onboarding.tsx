import { useEffect, useState } from "react";
import { ArrowLeft, ArrowRight, Check, Inbox, Loader2, Mail, Send, ShieldCheck } from "lucide-react";
import { api, type Health } from "@/api/client";
import { RFQIntakeForm } from "@/components/RFQIntakeForm";
import { BrandLink, FlipLabel, HeroFloor } from "@/components/ui/procure-hero";
import { inputCls } from "@/components/ui/primitives";
import { navigate } from "@/lib/router";
import { cn } from "@/lib/utils";

const STEPS = ["Your email", "Your requirement", "Approve vendors", "Compare quotes"];

const GoogleG = () => (
  <svg viewBox="0 0 48 48" className="size-5" aria-hidden>
    <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
    <path fill="#FF3D00" d="m6.3 14.7 6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
    <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" />
    <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
  </svg>
);

function Steps({ current }: { current: number }) {
  return (
    <ol className="flex flex-wrap gap-x-6 gap-y-3" aria-label="Setup progress">
      {STEPS.map((s, i) => {
        const done = i < current;
        const active = i === current;
        return (
          <li key={s} aria-current={active ? "step" : undefined} className="flex items-center gap-2.5 text-[13.5px]">
            <span
              className={cn(
                "grid size-6 place-items-center rounded-full border text-[11.5px] font-semibold tabular-nums",
                done && "border-pg-ink bg-pg-ink text-white",
                active && "border-pg-accent bg-pg-accent text-white shadow-[0_0_0_4px_rgb(255_122_47/0.15)]",
                !done && !active && "border-pg-line bg-white text-pg-grey",
              )}
            >
              {done ? <Check className="size-3.5" strokeWidth={2.6} /> : i + 1}
            </span>
            <span className={cn(active ? "font-medium text-pg-ink" : "text-pg-grey")}>{s}</span>
          </li>
        );
      })}
    </ol>
  );
}

const PERMISSIONS = [
  { icon: Send, text: "Send RFQs and follow-ups from your address, only after you approve them" },
  { icon: Inbox, text: "Read the replies to those RFQs, and nothing else in your inbox" },
  { icon: ShieldCheck, text: "Your Google tokens are stored encrypted; disconnect any time" },
];

function EmailStep({ health, error }: { health: Health | null; error: string | null }) {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const configured = health?.config.google_oauth !== false;

  const go = (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const hint = email.includes("@") ? `?login_hint=${encodeURIComponent(email.trim())}` : "";
    window.location.href = `${api.gmailConnectUrl}${hint}`;
  };

  return (
    <form onSubmit={go} className="pg-card max-w-xl space-y-6 p-6 sm:p-8">
      <div>
        <label htmlFor="work-email" className="text-[15px] font-medium">
          Work email
        </label>
        <p className="mt-1 text-[13.5px] text-pg-grey">The Gmail or Google Workspace address your RFQs should come from.</p>
        <div className="relative mt-3">
          <Mail className="pointer-events-none absolute left-3.5 top-1/2 size-4 -translate-y-1/2 text-pg-grey" aria-hidden />
          <input
            id="work-email"
            type="email"
            autoComplete="email"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="you@yourcompany.com"
            className={inputCls + " h-12 pl-10 text-[15px]"}
          />
        </div>
      </div>

      <ul className="space-y-3 rounded-2xl border border-line bg-canvas/70 p-4">
        {PERMISSIONS.map(({ icon: Icon, text }) => (
          <li key={text} className="flex gap-3 text-[13.5px] text-ink-muted">
            <Icon className="mt-0.5 size-4 shrink-0 text-pg-accent" strokeWidth={1.8} aria-hidden />
            {text}
          </li>
        ))}
      </ul>

      {error && (
        <p role="alert" className="rounded-xl bg-rose/8 px-3 py-2 text-[13.5px] text-rose">
          Google sign-in didn't finish ({error}). Try again.
        </p>
      )}
      {!configured && (
        <p role="alert" className="rounded-xl bg-accent/10 px-3 py-2 text-[13.5px] text-accent-ink">
          Google sign-in isn't set up on this server yet: add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to backend/.env.
        </p>
      )}

      <button
        type="submit"
        disabled={busy || !configured}
        className="pg-flip inline-flex h-12 w-full cursor-pointer items-center justify-center rounded-full border border-pg-line bg-white px-6 text-[15px] font-medium text-pg-ink shadow-[0_1px_2px_rgb(60_50_40/0.06)] disabled:cursor-not-allowed disabled:opacity-60"
      >
        <FlipLabel className="gap-3">
          {busy ? <Loader2 className="size-5 animate-spin" aria-hidden /> : <GoogleG />}
          Continue with Google
        </FlipLabel>
      </button>
      <p className="text-center text-[12.5px] text-pg-grey">Google will ask you to confirm these permissions.</p>
    </form>
  );
}

export default function Onboarding() {
  const [health, setHealth] = useState<Health | null>(null);
  const [apiDown, setApiDown] = useState(false);
  const [error] = useState(() => {
    const p = new URLSearchParams(location.search);
    return p.get("gmail") === "error" ? p.get("reason") || "unknown error" : null;
  });

  useEffect(() => {
    if (location.search) history.replaceState(null, "", location.pathname);
    api.health().then(setHealth).catch(() => setApiDown(true));
  }, []);

  const email = health?.gmail?.connected ? health.gmail.email : undefined;
  const step = email ? 1 : 0;

  return (
    <div className="pg-root pg-bg min-h-dvh text-pg-ink">
      <div className="relative isolate min-h-dvh overflow-x-clip">
        <HeroFloor />
        <header className="pg-frame mx-auto flex h-18 max-w-360 items-center justify-between lg:h-24">
          <BrandLink />
          <a href="/" className="inline-flex items-center gap-1.5 text-[15px] text-pg-grey transition-colors hover:text-pg-ink">
            <ArrowLeft className="size-4" aria-hidden /> Back to site
          </a>
        </header>

        <main className="pg-frame mx-auto max-w-360 pb-20 pt-6 lg:pt-10">
          <Steps current={step} />

          {apiDown && (
            <p role="alert" className="mt-8 max-w-xl rounded-xl bg-rose/8 px-4 py-3 text-[14px] text-rose">
              Can't reach the ProcureGraph API on port 8000. Start it with <code className="num">python run.py</code> in{" "}
              <code className="num">backend</code>.
            </p>
          )}

          {!health && !apiDown ? (
            <div className="mt-16 text-pg-grey">
              <Loader2 className="size-6 animate-spin" aria-label="Loading" />
            </div>
          ) : step === 0 ? (
            <div className="pg-rise mt-10 grid gap-10 lg:grid-cols-[minmax(0,0.85fr)_minmax(0,1fr)] lg:gap-16">
              <div>
                <h1 className="pg-h1 font-normal">
                  First, where should <span className="text-pg-accent">quotes</span> arrive?
                </h1>
                <p className="mt-6 max-w-[30rem] text-[17px] leading-[1.6] text-pg-grey">
                  Sign in with the Google account you buy from. RFQs go out from it, and vendors reply straight to it.
                </p>
              </div>
              <EmailStep health={health} error={error} />
            </div>
          ) : (
            <div className="pg-rise mt-10 grid gap-10 lg:grid-cols-[minmax(0,0.85fr)_minmax(0,1fr)] lg:gap-16">
              <div>
                <p className="inline-flex items-center gap-2 rounded-full border border-pg-line bg-white/70 px-3 py-1.5 text-[13px] text-pg-grey">
                  <span className="size-2 rounded-full bg-emerald" aria-hidden />
                  Signed in as <span className="font-medium text-pg-ink">{email}</span>
                </p>
                <h1 className="pg-h1 mt-6 font-normal">
                  Now, what do you need to <span className="text-pg-accent">buy?</span>
                </h1>
                <p className="mt-6 max-w-[30rem] text-[17px] leading-[1.6] text-pg-grey">
                  Write it the way you'd brief a colleague. Include the quantity, key specs, delivery city, deadline and your budget per
                  unit, and we'll ask if anything's missing.
                </p>
                <button
                  type="button"
                  onClick={() => navigate("/app")}
                  className="mt-8 inline-flex cursor-pointer items-center gap-1.5 text-[15px] text-pg-grey transition-colors hover:text-pg-ink"
                >
                  Skip to your requests <ArrowRight className="size-4" aria-hidden />
                </button>
              </div>
              <RFQIntakeForm
                className="max-w-2xl"
                gmailEmail={email}
                sandboxLocked={health?.config.sandbox_only !== false}
                onCreated={(r) => navigate(`/app?rfq=${encodeURIComponent(r.id)}`)}
              />
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
