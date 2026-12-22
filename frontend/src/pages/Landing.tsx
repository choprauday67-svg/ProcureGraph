import { useEffect, useState } from "react";
import {
  ArrowRight,
  BadgeIndianRupee,
  Check,
  FileSpreadsheet,
  Globe,
  Inbox,
  MailCheck,
  Plus,
  ScrollText,
  ShieldCheck,
  Sparkles,
  TriangleAlert,
  UserCheck,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { api } from "@/api/client";
import { TryDemoButton } from "@/components/TryDemoButton";
import ProcureHero, { BrandLink, FlipLabel, NAV_LINKS } from "@/components/ui/procure-hero";
import { PLANS } from "@/config/pricing";
import { navigate } from "@/lib/router";
import { cn } from "@/lib/utils";

const STEPS: { title: string; body: string; icon: LucideIcon; you?: boolean }[] = [
  { title: "Describe it", body: "Type what you need the way you'd say it: item, quantity, specs, city, deadline and budget.", icon: Sparkles },
  { title: "We find suppliers", body: "A live web search turns up distributors and bulk sellers with a published sales contact. No paid directories.", icon: Globe },
  { title: "You approve", body: "Pick who gets contacted and check every email address before anything leaves your Gmail.", icon: UserCheck, you: true },
  { title: "Quotes come in", body: "Replies are read automatically, whatever the format, and turned into the same comparable fields.", icon: Inbox },
  { title: "Compare and decide", body: "Every quote ranked by landed cost, with budget and deadline risks flagged for your review.", icon: BadgeIndianRupee, you: true },
];

const FEATURES: { title: string; body: string; icon: LucideIcon }[] = [
  { title: "Sent from your own Gmail", body: "RFQs go out from your address and replies come back to your inbox, so vendors deal with you, not a bot.", icon: MailCheck },
  { title: "Any quote format", body: "PDF quotations, Excel price sheets, CSV, JSON or a two-line email. Each one is read and normalised.", icon: FileSpreadsheet },
  { title: "True landed cost", body: "Unit price × quantity, plus tax and freight, worked out in code. Missing terms are flagged, never guessed.", icon: BadgeIndianRupee },
  { title: "Exceptions come to you", body: "Over budget, too slow, missing a warranty or asking a question: you see it and approve the follow-up.", icon: TriangleAlert },
  { title: "Safe by default", body: "Sandbox mode sends every RFQ to your own inbox first, so you can try the full flow without emailing anyone.", icon: ShieldCheck },
  { title: "Full audit trail", body: "Every search, approval, email and quote is recorded with a timestamp, ready for finance or an auditor.", icon: ScrollText },
];

const FAQ: { q: string; a: string }[] = [
  {
    q: "Will ProcureGraph email vendors without asking me?",
    a: "No. The run stops after vendor discovery and waits for you to approve each vendor and email address. Follow-ups wait for your approval too.",
  },
  {
    q: "Why does it need my Gmail?",
    a: "RFQs are sent from your address so replies reach you directly, and ProcureGraph reads only the replies to the RFQs it sent. Your Google tokens are stored encrypted and you can disconnect at any time.",
  },
  {
    q: "Where do the vendors come from?",
    a: "From a live web search run for your request: authorised distributors, wholesalers and bulk suppliers near your delivery location. Only contacts published on the vendor's own site are used.",
  },
  {
    q: "What if a vendor sends a PDF or a spreadsheet?",
    a: "That's expected. PDF, Excel, CSV, JSON, HTML tables and plain email text are all read and converted into the same fields: unit price, tax, shipping, lead time, warranty and payment terms.",
  },
  {
    q: "How is the best quote chosen?",
    a: "By total landed cost across each vendor's latest quote. Quotes missing tax or shipping aren't ranked on a guess; they're flagged so you can ask the vendor.",
  },
  {
    q: "Can I cancel Pro?",
    a: "Yes. Pro is billed monthly and you can go back to Free at any time.",
  },
];

const inr = (n: number) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 }).format(n);

function Eyebrow({ children }: { children: string }) {
  return (
    <p className="flex items-center gap-3 text-[12px] font-medium uppercase tracking-[0.22em] text-pg-grey">
      <span aria-hidden className="pg-dot size-2 rounded-full bg-pg-accent" />
      {children}
    </p>
  );
}

function HowItWorks() {
  return (
    <section id="how-it-works" className="scroll-mt-24 border-t border-pg-line/70 py-20 lg:py-28">
      <div className="pg-frame mx-auto max-w-360">
        <div className="grid gap-6 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)] lg:gap-12">
          <div>
            <Eyebrow>How it works</Eyebrow>
            <h2 className="pg-h2 mt-6 font-normal">
              From one sentence to a <span className="text-pg-accent">ranked shortlist.</span>
            </h2>
          </div>
          <p className="max-w-[34rem] self-end text-[17px] leading-[1.6] text-pg-grey">
            ProcureGraph runs the sourcing loop for you and stops at the two moments that need a person: who to contact, and what to do
            about a quote that doesn't fit.
          </p>
        </div>

        <ol className="mt-14 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {STEPS.map((s, i) => (
            <li key={s.title} className={cn("pg-card relative flex flex-col p-5", s.you && "pg-card-lit")}>
              <div className="flex items-center justify-between">
                <span className="text-[13px] font-medium tabular-nums text-pg-grey">{String(i + 1).padStart(2, "0")}</span>
                {s.you && <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-pg-accent">You decide</span>}
              </div>
              <s.icon className="mt-6 size-7 text-pg-accent" strokeWidth={1.5} aria-hidden />
              <h3 className="mt-4 text-[17px] font-semibold tracking-[-0.015em]">{s.title}</h3>
              <p className="mt-2 text-[14px] leading-[1.55] text-pg-grey">{s.body}</p>
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}

/** A static picture of the comparison table, labelled as an example. */
function ExampleTable() {
  const rows = [
    { v: "Vendor A", fmt: "PDF", unit: 51800, lead: "16 days", total: 30712000, best: true },
    { v: "Vendor B", fmt: "Email", unit: 52000, lead: "14 days", total: 30880000 },
    { v: "Vendor C", fmt: "Excel", unit: 53200, lead: "28 days", total: 31568000, flag: "Misses deadline" },
  ];
  return (
    <div className="pg-card overflow-hidden" aria-label="Example quote comparison">
      <div className="flex items-center justify-between border-b border-pg-line/70 px-5 py-3.5">
        <p className="text-[14px] font-semibold">500 business laptops · Bengaluru</p>
        <span className="rounded-full bg-[#f3f1ec] px-2.5 py-1 text-[11px] font-medium text-pg-grey">Example</span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[520px] text-left text-[13.5px]">
          <thead className="text-[12px] text-pg-grey">
            <tr>
              <th className="px-5 py-2.5 font-medium">Vendor</th>
              <th className="px-3 py-2.5 font-medium">Format</th>
              <th className="px-3 py-2.5 text-right font-medium">Unit price</th>
              <th className="px-3 py-2.5 font-medium">Lead time</th>
              <th className="px-5 py-2.5 text-right font-medium">Landed cost</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.v} className={cn("border-t border-pg-line/60", r.best && "bg-emerald/[0.06]")}>
                <td className="px-5 py-3">
                  <span className="font-medium">{r.v}</span>
                  {r.best && <span className="ml-2 rounded-full bg-emerald px-2 py-0.5 text-[11px] font-semibold text-white">Best</span>}
                  {r.flag && <span className="ml-2 text-[12px] text-accent-ink">{r.flag}</span>}
                </td>
                <td className="px-3 py-3 text-pg-grey">{r.fmt}</td>
                <td className="num px-3 py-3 text-right">{inr(r.unit)}</td>
                <td className="px-3 py-3">{r.lead}</td>
                <td className={cn("num px-5 py-3 text-right", r.best && "font-semibold text-emerald-ink")}>{inr(r.total)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Features() {
  return (
    <section id="features" className="scroll-mt-24 border-t border-pg-line/70 py-20 lg:py-28">
      <div className="pg-frame mx-auto grid max-w-360 grid-cols-1 gap-12 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] lg:gap-16 [&>*]:min-w-0">
        <div>
          <Eyebrow>Built for buyers</Eyebrow>
          <h2 className="pg-h2 mt-6 font-normal">
            Every quote, <span className="text-pg-accent">side by side.</span>
          </h2>
          <p className="mt-6 max-w-[32rem] text-[17px] leading-[1.6] text-pg-grey">
            No more copying prices out of attachments into a spreadsheet. ProcureGraph reads each reply, works out what you'd really
            pay, and tells you which quote wins and which ones need a follow-up.
          </p>
          <div className="mt-10">
            <ExampleTable />
          </div>
        </div>
        <ul className="grid content-start gap-3 sm:grid-cols-2">
          {FEATURES.map((f) => (
            <li key={f.title} className="pg-card p-5">
              <span className="grid size-10 place-items-center rounded-xl border border-pg-line bg-white">
                <f.icon className="size-5 text-pg-accent" strokeWidth={1.6} aria-hidden />
              </span>
              <h3 className="mt-4 text-[16px] font-semibold tracking-[-0.01em]">{f.title}</h3>
              <p className="mt-1.5 text-[14px] leading-[1.55] text-pg-grey">{f.body}</p>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

function Pricing({ onStart }: { onStart: () => void }) {
  return (
    <section id="pricing" className="scroll-mt-24 border-t border-pg-line/70 py-20 lg:py-28">
      <div className="pg-frame mx-auto max-w-360">
        <div className="mx-auto max-w-2xl text-center">
          <div className="flex justify-center">
            <Eyebrow>Pricing</Eyebrow>
          </div>
          <h2 className="pg-h2 mt-6 font-normal">
            Start free. <span className="text-pg-accent">Upgrade when you buy more.</span>
          </h2>
          <p className="mt-5 text-[17px] leading-[1.6] text-pg-grey">Prices in Indian rupees, excluding GST.</p>
        </div>

        <div className="mx-auto mt-14 grid max-w-4xl gap-4 md:grid-cols-2">
          {PLANS.map((p) => (
            <div key={p.id} className={cn("pg-card relative flex flex-col p-7 sm:p-8", p.featured && "pg-card-lit")}>
              {p.featured && (
                <span className="absolute right-6 top-6 rounded-full bg-pg-accent px-2.5 py-1 text-[11px] font-semibold uppercase tracking-[0.1em] text-white">
                  Popular
                </span>
              )}
              <h3 className="text-[20px] font-semibold tracking-[-0.02em]">{p.name}</h3>
              <p className="mt-1 text-[14px] text-pg-grey">{p.blurb}</p>
              <p className="mt-6 flex items-baseline gap-1.5">
                <span className="text-[44px] font-medium leading-none tracking-[-0.04em]">{inr(p.price)}</span>
                <span className="text-[14px] text-pg-grey">/ month</span>
              </p>
              <ul className="mt-7 flex-1 space-y-3">
                {p.features.map((f) => (
                  <li key={f} className="flex gap-3 text-[14.5px]">
                    <Check className="mt-0.5 size-4 shrink-0 text-pg-accent" strokeWidth={2.2} aria-hidden />
                    {f}
                  </li>
                ))}
              </ul>
              <button
                type="button"
                onClick={onStart}
                className={cn(
                  "pg-flip mt-8 inline-flex h-12 cursor-pointer items-center justify-center rounded-full px-6 text-[15px] font-medium",
                  p.featured ? "bg-pg-accent text-white" : "border border-pg-line bg-white text-pg-ink",
                )}
              >
                <FlipLabel className="gap-2">
                  {p.cta}
                  <ArrowRight className="size-4" strokeWidth={1.8} aria-hidden />
                </FlipLabel>
              </button>
              {p.note && <p className="mt-3 text-center text-[12.5px] text-pg-grey">{p.note}</p>}
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

function Faq() {
  return (
    <section id="faq" className="scroll-mt-24 border-t border-pg-line/70 py-20 lg:py-28">
      <div className="pg-frame mx-auto grid max-w-360 gap-10 lg:grid-cols-[minmax(0,0.8fr)_minmax(0,1.2fr)] lg:gap-16">
        <div>
          <Eyebrow>Questions</Eyebrow>
          <h2 className="pg-h2 mt-6 font-normal">
            Before you <span className="text-pg-accent">start.</span>
          </h2>
        </div>
        <div className="divide-y divide-pg-line border-y border-pg-line">
          {FAQ.map((f) => (
            <details key={f.q} className="group py-5">
              <summary className="flex cursor-pointer list-none items-center justify-between gap-6 text-[17px] font-medium [&::-webkit-details-marker]:hidden">
                {f.q}
                <Plus className="size-5 shrink-0 text-pg-grey transition-transform duration-300 group-open:rotate-45" strokeWidth={1.6} aria-hidden />
              </summary>
              <p className="mt-3 max-w-[40rem] text-[15px] leading-[1.6] text-pg-grey">{f.a}</p>
            </details>
          ))}
        </div>
      </div>
    </section>
  );
}

function Closing({ onStart, signedIn, demo }: { onStart: () => void; signedIn: boolean; demo: boolean }) {
  return (
    <section className="border-t border-pg-line/70 py-20 lg:py-24">
      <div className="pg-frame mx-auto max-w-360">
        <div className="relative overflow-hidden rounded-[2rem] bg-pg-ink px-6 py-14 text-center text-white sm:px-12 lg:py-20">
          <div aria-hidden className="absolute inset-0 bg-[radial-gradient(ellipse_50%_80%_at_50%_120%,rgb(255_122_47/0.35),transparent_70%)]" />
          <h2 className="pg-h2 relative mx-auto max-w-3xl font-normal">
            Your next bulk order, sourced <span className="text-pg-accent">by tonight.</span>
          </h2>
          <p className="relative mx-auto mt-5 max-w-xl text-[17px] leading-[1.6] text-white/70">
            {demo ? "Look around the demo first, or sign in with Google and describe what you need." : "Sign in with Google, describe what you need, and watch the quotes line up."}
          </p>
          <div className="relative mt-9 flex flex-wrap items-center justify-center gap-3">
            {demo && <TryDemoButton errorClassName="order-last text-white" />}
            <button
              type="button"
              onClick={onStart}
              className={cn("pg-flip inline-flex h-14 cursor-pointer items-center rounded-full px-8 text-[16px] font-medium", demo ? "bg-white text-pg-ink" : "bg-pg-accent text-white")}
            >
              <FlipLabel className="gap-2.5">
                {signedIn ? "Open the app" : demo ? "Sign in with Google" : "Start free"}
                <ArrowRight className="size-4" strokeWidth={1.8} aria-hidden />
              </FlipLabel>
            </button>
          </div>
        </div>
      </div>
    </section>
  );
}

function Footer() {
  return (
    <footer className="pg-frame mx-auto flex max-w-360 flex-col gap-6 py-10 text-[14px] text-pg-grey sm:flex-row sm:items-center sm:justify-between">
      <BrandLink className="[&_img]:size-7 [&_span]:text-[18px]" />
      <nav aria-label="Footer" className="flex flex-wrap gap-x-8 gap-y-2">
        {NAV_LINKS.map((l) => (
          <a key={l.href} href={l.href} className="transition-colors hover:text-pg-ink">
            {l.label}
          </a>
        ))}
      </nav>
      <p>© {new Date().getFullYear()} ProcureGraph</p>
    </footer>
  );
}

export default function Landing() {
  const [signedIn, setSignedIn] = useState(false);
  const [demoOn, setDemoOn] = useState(true);
  useEffect(() => {
    api.health().then((h) => {
      setSignedIn(!!h.gmail?.connected);
      setDemoOn(h.config.demo !== false);
    }).catch(() => {});
  }, []);
  const demo = demoOn && !signedIn;
  const onStart = () => navigate(signedIn ? "/app" : "/start");

  return (
    <ProcureHero onStart={onStart} signedIn={signedIn} demo={demo ? <TryDemoButton /> : undefined}>
      <HowItWorks />
      <Features />
      <Pricing onStart={onStart} />
      <Faq />
      <Closing onStart={onStart} signedIn={signedIn} demo={demo} />
      <Footer />
    </ProcureHero>
  );
}
