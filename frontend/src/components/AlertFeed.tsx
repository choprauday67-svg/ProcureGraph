import { AnimatePresence, motion } from "framer-motion";
import { AlertOctagon, AlertTriangle, CheckCircle2, Info, Radio } from "lucide-react";
import type { Alert } from "../api/client";
import { cx, timeAgo } from "../lib/format";

const ICON = { info: Info, success: CheckCircle2, warning: AlertTriangle, critical: AlertOctagon };
const COLOR = { info: "text-indigo-soft", success: "text-emerald", warning: "text-amber", critical: "text-rose" };

export function AlertFeed({
  alerts,
  mode,
  onSelectRfq,
  activeRfq,
}: {
  alerts: Alert[];
  mode: "connecting" | "live" | "polling";
  onSelectRfq: (id: string) => void;
  activeRfq: string | null;
}) {
  return (
    <aside className="flex h-full min-h-0 flex-col" aria-label="Live activity">
      <header className="flex items-center justify-between border-b border-line px-4 py-3">
        <h2 className="text-[15px] font-semibold">Activity</h2>
        <span className="flex items-center gap-1.5 text-xs text-ink-muted" title={mode === "live" ? "Streaming from the server" : "Checking every 5 seconds"}>
          <Radio className={cx("size-3.5", mode === "live" ? "text-emerald" : "text-ink-faint")} aria-hidden />
          {mode === "live" ? "Live" : mode === "polling" ? "Polling" : "Connecting"}
        </span>
      </header>
      <ol className="min-h-0 flex-1 space-y-1 overflow-y-auto p-2" aria-live="polite">
        {alerts.length === 0 && <li className="px-3 py-8 text-center text-sm text-ink-faint">Vendor replies and anything that needs you will show up here.</li>}
        <AnimatePresence initial={false}>
          {alerts.map((a) => {
            const Icon = ICON[a.level];
            const clickable = a.rfq_id && a.rfq_id !== activeRfq;
            return (
              <motion.li
                key={a.id}
                layout
                initial={{ opacity: 0, x: 24 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0 }}
                transition={{ type: "spring", stiffness: 380, damping: 32 }}
              >
                <button
                  disabled={!clickable}
                  onClick={() => a.rfq_id && onSelectRfq(a.rfq_id)}
                  className={cx(
                    "flex w-full gap-3 rounded-lg px-3 py-2.5 text-left transition-colors",
                    clickable ? "cursor-pointer hover:bg-raised" : "cursor-default",
                    (a.level === "warning" || a.level === "critical") && !a.read && "bg-amber/[0.06]",
                  )}
                >
                  <Icon className={cx("mt-0.5 size-4 shrink-0", COLOR[a.level])} aria-hidden />
                  <span className="min-w-0">
                    <span className="block text-[13px] leading-snug">{a.message}</span>
                    <span className="mt-0.5 block text-[11px] text-ink-faint">
                      {a.rfq_id && <span className="num mr-2">{a.rfq_id}</span>}
                      {timeAgo(a.created_at)}
                    </span>
                  </span>
                </button>
              </motion.li>
            );
          })}
        </AnimatePresence>
      </ol>
    </aside>
  );
}
