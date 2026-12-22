import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { navigate } from "@/lib/router";
import { AnimatePresence, motion } from "motion/react";
import { AlertTriangle, Loader2, Menu, PanelRightOpen, Plus, RotateCcw, Trash2, X } from "lucide-react";
import { ApiError, api, type GmailStatus, type Health, type RFQDetail, type RFQSummary } from "../api/client";
import { AlertFeed } from "../components/AlertFeed";
import { DemoBanner, SimulateReply } from "../components/DemoControls";
import { ExceptionReviewPanel } from "../components/ExceptionReviewPanel";
import { GmailConnectButton } from "../components/GmailConnectButton";
import { PipelineStepper } from "../components/PipelineStepper";
import { QuoteComparisonMatrix } from "../components/QuoteComparisonMatrix";
import { RequestRecord } from "../components/RequestRecord";
import { RFQIntakeForm } from "../components/RFQIntakeForm";
import { VendorApprovalPanel } from "../components/VendorApprovalPanel";
import { Badge, Button, Dot, Panel } from "@/components/ui/primitives";
import { GoogleG } from "@/components/ui/google-g";
import { useAlertStream } from "../hooks/useLive";
import { STATUS_LABEL, cx, money, statusTone } from "../lib/format";

const ACTIVE = new Set(["INTAKE", "DISCOVERING", "SENDING", "AWAITING_QUOTES", "AWAITING_VENDOR_APPROVAL", "EXCEPTION_REVIEW"]);

function SetupNotice({ health }: { health: Health | null }) {
  if (!health) return null;
  const missing: string[] = [];
  if (!health.database) missing.push("a reachable DATABASE_URL");
  if (!health.config.encryption) missing.push("ENCRYPTION_KEY");
  if (!health.config.gemini) missing.push("GEMINI_API_KEY");
  if (!health.config.tavily) missing.push("TAVILY_API_KEY");
  if (!health.config.google_oauth) missing.push("Google OAuth client ID and secret");
  if (!missing.length && !health.startup_error) return null;
  return (
    <div role="status" className="flex items-start gap-2 border-b border-accent/30 bg-accent/10 px-4 py-2 text-[13px] text-accent-ink">
      <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
      <span>
        {missing.length ? <>Add {missing.join(", ")} to <code className="num">backend/.env</code> and restart the API. </> : null}
        {health.startup_error && <>Startup error: {health.startup_error}</>}
      </span>
    </div>
  );
}

function SpecStrip({ rfq }: { rfq: RFQDetail }) {
  const s = rfq.rfq_spec;
  if (!s?.item) return null;
  const facts: [string, string][] = [
    ["Quantity", `${s.quantity?.toLocaleString("en-IN")} ${s.unit ?? ""}`],
    ["Budget / unit", s.target_budget_per_unit ? money(s.target_budget_per_unit, s.currency) : "Not set"],
    ["Deliver within", s.deadline_days ? `${s.deadline_days} days` : "Not set"],
    ["Deliver to", s.delivery_location ?? "Not set"],
  ];
  return (
    <div className="pg-card grid gap-px overflow-hidden !bg-line sm:grid-cols-2 xl:grid-cols-[1.4fr_repeat(4,1fr)]">
      <div className="bg-surface px-4 py-3">
        <p className="text-[12px] text-ink-faint">Item</p>
        <p className="font-semibold">{s.item}</p>
        {s.specs && s.specs.length > 0 && (
          <p className="mt-1 text-[12px] text-ink-muted">{s.specs.map((x) => `${x.name} ${x.value}`).join(", ")}</p>
        )}
      </div>
      {facts.map(([k, v]) => (
        <div key={k} className="bg-surface px-4 py-3">
          <p className="text-[12px] text-ink-faint">{k}</p>
          <p className="num text-[15px]">{v}</p>
        </div>
      ))}
    </div>
  );
}

function StoppedRun({ rfq, refresh }: { rfq: RFQDetail; refresh: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const retry = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.retryRfq(rfq.id);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't retry. Please try again.");
    } finally {
      setBusy(false);
      refresh();
    }
  };
  return (
    <Panel title="This run stopped">
      <div className="flex flex-wrap items-center gap-4 px-4 py-4">
        <div className="min-w-0 flex-1 basis-80 text-sm">
          <p className="break-words text-rose">{rfq.error || "Unknown error"}</p>
          <p className="mt-1 text-ink-muted">Retry continues from the step that stopped. No email is sent twice.</p>
          {error && <p role="alert" className="mt-1 text-rose">{error}</p>}
        </div>
        <Button variant="primary" onClick={retry} loading={busy}>
          {!busy && <RotateCcw className="size-4" aria-hidden />} Retry
        </Button>
      </div>
    </Panel>
  );
}

function Workspace({ rfq, refresh, sandboxLocked, demo }: { rfq: RFQDetail; refresh: () => void; sandboxLocked: boolean; demo: boolean }) {
  // New drafts can replace the old ones without the panel closing in between, so its form state is tied to them.
  const draftIds = rfq.follow_ups.filter((f) => f.status === "DRAFT").map((f) => f.followup_id).join();
  const working = rfq.busy && ["INTAKE", "DISCOVERING", "SENDING"].includes(rfq.status);
  return (
    <div className="space-y-4">
      {rfq.status === "NEEDS_CLARIFICATION" && (
        <Panel tone="accent" title="We need a bit more detail">
          <div className="space-y-2 px-4 py-4 text-sm">
            <ul className="list-disc space-y-1 pl-5">
              {(rfq.rfq_spec.clarifications_needed ?? []).map((q) => <li key={q}>{q}</li>)}
            </ul>
            <p className="text-ink-muted">Start a new request with these answers included.</p>
          </div>
        </Panel>
      )}
      {rfq.status === "FAILED" && (
        <StoppedRun key={rfq.id} rfq={rfq} refresh={refresh} />
      )}
      {working && (
        <div className="pg-card flex items-center gap-3 px-5 py-3.5 text-sm">
          <Loader2 className="size-4 animate-spin text-accent" aria-hidden />
          {rfq.status === "INTAKE" && "Reading your request and pulling out the specs…"}
          {rfq.status === "DISCOVERING" && "Searching the web for distributors and bulk suppliers, then checking each one for a published sales contact…"}
          {rfq.status === "SENDING" && "Drafting and sending RFQs from your Gmail…"}
        </div>
      )}
      {demo && <SimulateReply onDone={refresh} />}
      {rfq.paused_at === "draft_and_send_rfqs" && <VendorApprovalPanel rfq={rfq} onChanged={refresh} sandboxLocked={sandboxLocked} />}
      {rfq.status === "EXCEPTION_REVIEW" && rfq.paused_at === "exception_review" && <ExceptionReviewPanel key={draftIds} rfq={rfq} onChanged={refresh} />}
      {rfq.sent_threads.length > 0 && <QuoteComparisonMatrix rfq={rfq} />}
      {rfq.sent_threads.length > 0 && <RequestRecord rfq={rfq} />}
    </div>
  );
}

export default function Dashboard() {
  const [rfqs, setRfqs] = useState<RFQSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(() => new URLSearchParams(location.search).get("rfq"));
  const [detail, setDetail] = useState<RFQDetail | null>(null);
  const [gmail, setGmail] = useState<GmailStatus | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [navOpen, setNavOpen] = useState(false);
  const [feedOpen, setFeedOpen] = useState(false);
  const [apiDown, setApiDown] = useState(false);
  const selRef = useRef(selected);
  selRef.current = selected;

  const loadList = useCallback(() => api.listRfqs().then((r) => { setRfqs(r); setApiDown(false); }).catch(() => setApiDown(true)), []);
  const loadDetail = useCallback((id: string | null = selRef.current) => {
    if (!id) return setDetail(null);
    api.getRfq(id).then((d) => selRef.current === id && setDetail(d)).catch(() => {});
  }, []);
  const loadHealth = useCallback(() => {
    api
      .health()
      .then((h) => {
        // Signing in is connecting Gmail; without it there's nothing to send from.
        if (h.config.google_oauth && !h.gmail?.connected && !h.gmail?.demo) return navigate("/start", { replace: true });
        setHealth(h);
        setGmail(h.gmail);
        setApiDown(false);
      })
      .catch(() => setApiDown(true));
  }, []);

  const { alerts, mode } = useAlertStream((rfqId) => {
    loadList();
    if (rfqId === selRef.current) loadDetail(rfqId);
  });

  useEffect(() => {
    loadList();
    loadHealth();
    const p = new URLSearchParams(location.search);
    if (p.get("gmail")) {
      p.delete("gmail");
      p.delete("reason");
      history.replaceState(null, "", `${location.pathname}${p.toString() ? `?${p}` : ""}`);
    }
  }, [loadList, loadHealth]);

  useEffect(() => {
    const url = new URL(location.href);
    selected ? url.searchParams.set("rfq", selected) : url.searchParams.delete("rfq");
    history.replaceState(null, "", url);
    setDetail(null);
    loadDetail(selected);
  }, [selected, loadDetail]);

  // Safety-net polling while the selected RFQ is moving (SSE does most of the work).
  useEffect(() => {
    if (!detail || !ACTIVE.has(detail.status)) return;
    const t = window.setInterval(() => loadDetail(), 5000);
    return () => window.clearInterval(t);
  }, [detail, loadDetail]);

  const demo = !!gmail?.demo;
  // A guest has one request, so open it for them the first time instead of an empty page.
  const opened = useRef(selected != null);
  useEffect(() => {
    if (!demo || opened.current || !rfqs[0]) return;
    opened.current = true;
    setSelected(rfqs[0].id);
  }, [demo, rfqs]);
  const needsYou = useMemo(() => rfqs.filter((r) => statusTone(r.status) === "accent").length, [rfqs]);

  const select = (id: string | null) => {
    setSelected(id);
    setNavOpen(false);
  };

  const sidebar = (
    <nav className="flex h-full min-h-0 flex-col bg-raised/70" aria-label="Requests">
      <a href="/" className="flex items-center gap-2.5 px-4 py-5" aria-label="ProcureGraph home">
        <img src="/logo.svg" alt="" className="size-8" />
        <span className="text-[19px] font-medium tracking-[-0.035em]">ProcureGraph</span>
      </a>
      <div className="px-3">
        <Button variant="primary" className="w-full" onClick={() => select(null)}>
          <Plus className="size-4" aria-hidden /> New request
        </Button>
      </div>
      <div className="mt-5 flex items-center justify-between px-4 pb-2 text-[12px] text-ink-faint">
        <span>Requests</span>
        {needsYou > 0 && <Badge tone="accent">{needsYou} need you</Badge>}
      </div>
      <ul className="min-h-0 flex-1 space-y-0.5 overflow-y-auto px-2">
        {rfqs.map((r) => {
          const tone = statusTone(r.status);
          return (
            <li key={r.id}>
              <button
                onClick={() => select(r.id)}
                aria-current={selected === r.id ? "page" : undefined}
                className={cx(
                  "w-full cursor-pointer rounded-lg px-3 py-2.5 text-left transition-colors",
                  selected === r.id ? "bg-white shadow-[0_1px_2px_rgb(60_50_40/0.06),0_8px_20px_-14px_rgb(90_78_62/0.35)] ring-1 ring-line" : "hover:bg-white/60",
                )}
              >
                <span className="flex items-center gap-2">
                  <Dot tone={tone} pulse={tone === "accent"} />
                  <span className="min-w-0 flex-1 truncate text-[13.5px] font-medium">{r.rfq_spec?.item || r.raw_prompt}</span>
                </span>
                <span className="mt-0.5 flex items-center justify-between pl-4 text-[11.5px] text-ink-faint">
                  <span className={cx(tone === "accent" && "text-accent-ink")}>{STATUS_LABEL[r.status]}</span>
                  <span className="num">{r.id}</span>
                </span>
              </button>
            </li>
          );
        })}
        {rfqs.length === 0 && <li className="px-3 py-6 text-[13px] text-ink-faint">Your requests will appear here.</li>}
      </ul>
      <div className="border-t border-line p-3">
        <GmailConnectButton status={gmail} onChange={loadHealth} />
      </div>
    </nav>
  );

  return (
    <div className="flex h-dvh flex-col bg-canvas">
      {apiDown && (
        <div role="alert" className="border-b border-rose/30 bg-rose/10 px-4 py-2 text-[13px] text-rose">
          Can't reach the API at port 8000. Start it with <code className="num">python run.py</code> in <code className="num">backend</code>.
        </div>
      )}
      {demo ? <DemoBanner /> : <SetupNotice health={health} />}
      <div className="grid min-h-0 flex-1 lg:grid-cols-[264px_minmax(0,1fr)] xl:grid-cols-[264px_minmax(0,1fr)_320px]">
        <div className="hidden min-h-0 border-r border-line lg:block">{sidebar}</div>

        <main className="pg-paper flex min-h-0 min-w-0 flex-col">
          <div className="flex items-center gap-2 border-b border-line bg-canvas/80 px-3 py-2 backdrop-blur lg:hidden">
            <button aria-label="Open requests" onClick={() => setNavOpen(true)} className="grid size-10 cursor-pointer place-items-center rounded-lg hover:bg-raised">
              <Menu className="size-5" />
            </button>
            <img src="/logo.svg" alt="" className="size-6" />
            <span className="font-semibold">ProcureGraph</span>
            <button aria-label="Open activity" onClick={() => setFeedOpen(true)} className="ml-auto grid size-10 cursor-pointer place-items-center rounded-lg hover:bg-raised xl:hidden">
              <PanelRightOpen className="size-5" />
            </button>
          </div>
          <div className="hidden justify-end border-b border-line px-3 py-1.5 lg:flex xl:hidden">
            <Button size="sm" variant="ghost" onClick={() => setFeedOpen(true)}><PanelRightOpen className="size-4" aria-hidden /> Activity</Button>
          </div>

          {!selected ? (
            <div className="min-h-0 flex-1 overflow-y-auto p-4 sm:p-8 xl:p-12">
              <div className="max-w-2xl">
                <p className="flex items-center gap-3 text-[12px] font-medium uppercase tracking-[0.22em] text-ink-muted">
                  <span aria-hidden className="pg-dot size-2 rounded-full bg-accent" />
                  New request
                </p>
                <h1 className="mt-5 text-[clamp(1.9rem,1.2rem+1.6vw,2.75rem)] font-normal leading-[1.08] tracking-[-0.03em]">
                  What do you need to <span className="text-accent">buy?</span>
                </h1>
                <p className="mt-4 max-w-xl text-[16px] leading-[1.6] text-ink-muted">
                  We'll find suppliers, draft the RFQs for your approval and line up every quote by landed cost.
                </p>
                {demo ? (
                  <div className="pg-card mt-8 space-y-4 p-6">
                    <p className="text-[15px] text-ink-muted">
                      New requests search the web and send email, so they need your own Google account. The sample request shows every step after that.
                    </p>
                    <div className="flex flex-wrap gap-3">
                      <Button variant="secondary" onClick={() => navigate("/start")}><GoogleG className="size-4" /> Sign in with Google</Button>
                      {rfqs[0] && <Button variant="ghost" onClick={() => select(rfqs[0].id)}>Back to the sample request</Button>}
                    </div>
                  </div>
                ) : (
                  <RFQIntakeForm
                    className="mt-8"
                    gmailEmail={gmail?.email}
                    sandboxLocked={health?.config.sandbox_only !== false}
                    onCreated={(r) => { setRfqs((x) => [r, ...x]); select(r.id); }}
                  />
                )}
              </div>
            </div>
          ) : !detail ? (
            <div className="grid flex-1 place-items-center text-ink-muted"><Loader2 className="size-6 animate-spin" aria-label="Loading" /></div>
          ) : (
            <motion.div key={detail.id} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 sm:p-6">
              <header className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2 text-[13px] text-ink-muted">
                    <span className="num">{detail.id}</span>
                    <Badge tone={statusTone(detail.status)}>{STATUS_LABEL[detail.status]}</Badge>
                    {detail.sandbox_redirect_email && <Badge tone="emerald">Sandbox: {detail.sandbox_redirect_email}</Badge>}
                  </div>
                  <p className="mt-1.5 max-w-3xl text-[15px] leading-snug text-ink">{detail.raw_prompt}</p>
                </div>
                <div className="flex gap-2">
                  {ACTIVE.has(detail.status) && detail.sent_threads.length > 0 && (
                    <Button size="sm" variant="secondary" onClick={() => api.completeRfq(detail.id).then(() => { loadDetail(); loadList(); })}>
                      Close request
                    </Button>
                  )}
                  {!demo && <Button
                    size="sm"
                    variant="danger"
                    aria-label="Delete request"
                    onClick={async () => {
                      if (!confirm(`Delete ${detail.id} and its vendors, quotes and history? This can't be undone.`)) return;
                      await api.deleteRfq(detail.id).catch(() => {});
                      select(null);
                      loadList();
                    }}
                  >
                    <Trash2 className="size-4" aria-hidden />
                  </Button>}
                </div>
              </header>
              <div className="pg-card px-4 py-5">
                <PipelineStepper status={detail.status} pausedAt={detail.paused_at} busy={detail.busy} />
              </div>
              <SpecStrip rfq={detail} />
              <Workspace rfq={detail} demo={demo} sandboxLocked={health?.config.sandbox_only !== false} refresh={() => { loadDetail(); loadList(); }} />
            </motion.div>
          )}
        </main>

        <div className="hidden min-h-0 border-l border-line bg-raised/70 xl:block">
          <AlertFeed alerts={alerts} mode={mode} activeRfq={selected} onSelectRfq={select} />
        </div>
      </div>

      {/* mobile drawers */}
      <AnimatePresence>
        {(navOpen || feedOpen) && (
          <motion.div className="fixed inset-0 z-40 bg-ink/25" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onClick={() => { setNavOpen(false); setFeedOpen(false); }} />
        )}
        {navOpen && (
          <motion.div key="nav" className="fixed inset-y-0 left-0 z-50 w-[280px] max-w-[85vw] border-r border-line bg-canvas" initial={{ x: "-100%" }} animate={{ x: 0 }} exit={{ x: "-100%" }} transition={{ type: "spring", stiffness: 400, damping: 40 }}>
            <button aria-label="Close" onClick={() => setNavOpen(false)} className="absolute right-2 top-3 z-10 grid size-10 cursor-pointer place-items-center rounded-lg hover:bg-raised"><X className="size-5" /></button>
            {sidebar}
          </motion.div>
        )}
        {feedOpen && (
          <motion.div key="feed" className="fixed inset-y-0 right-0 z-50 w-[340px] max-w-[90vw] border-l border-line bg-canvas" initial={{ x: "100%" }} animate={{ x: 0 }} exit={{ x: "100%" }} transition={{ type: "spring", stiffness: 400, damping: 40 }}>
            <button aria-label="Close" onClick={() => setFeedOpen(false)} className="absolute right-2 top-2 z-10 grid size-10 cursor-pointer place-items-center rounded-lg hover:bg-raised"><X className="size-5" /></button>
            <AlertFeed alerts={alerts} mode={mode} activeRfq={selected} onSelectRfq={(id) => { select(id); setFeedOpen(false); }} />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
