import { motion } from "motion/react";
import type { RFQStatus } from "../api/client";
import { cx } from "../lib/format";

/** The LangGraph run as a node graph: agent steps in ink, human checkpoints in the orange accent. */
const STEPS: { key: string; label: string; human?: boolean; statuses: RFQStatus[] }[] = [
  { key: "intake", label: "Read request", statuses: ["INTAKE", "NEEDS_CLARIFICATION"] },
  { key: "discover", label: "Find vendors", statuses: ["DISCOVERING"] },
  { key: "approve", label: "You approve", human: true, statuses: ["AWAITING_VENDOR_APPROVAL"] },
  { key: "send", label: "Send RFQs", statuses: ["SENDING"] },
  { key: "quotes", label: "Collect quotes", statuses: ["AWAITING_QUOTES"] },
  { key: "review", label: "You review", human: true, statuses: ["EXCEPTION_REVIEW"] },
  { key: "done", label: "Compare", statuses: ["COMPLETED"] },
];

function activeIndex(status: RFQStatus, pausedAt: string | null): number {
  if (status === "FAILED") {
    if (pausedAt === "draft_and_send_rfqs") return 2;
    return -1;
  }
  return STEPS.findIndex((s) => s.statuses.includes(status));
}

export function PipelineStepper({ status, pausedAt, busy }: { status: RFQStatus; pausedAt: string | null; busy: boolean }) {
  const idx = activeIndex(status, pausedAt);
  const done = status === "COMPLETED";
  const W = 100 / STEPS.length;

  return (
    <div className="relative px-2 pb-1 pt-2" role="list" aria-label="Pipeline progress">
      {/* connecting lines */}
      <svg className="absolute left-2 top-[11px] h-2 w-[calc(100%-1rem)] overflow-visible" preserveAspectRatio="none" aria-hidden>
        {STEPS.slice(0, -1).map((s, i) => {
          const reached = done || i < idx;
          const flowing = i === idx - 1 && busy;
          return (
            <line
              key={s.key}
              x1={`${(i + 0.5) * W + 1.2}%`}
              x2={`${(i + 1.5) * W - 1.2}%`}
              y1="4"
              y2="4"
              strokeWidth={3}
              strokeLinecap="round"
              className={cx(flowing && "flow-line")}
              stroke={reached ? (STEPS[i + 1].human ? "#ff7a2f" : "#2b2926") : "#e2ddd4"}
              style={{ transition: "stroke 400ms ease" }}
            />
          );
        })}
      </svg>

      <ol className="relative grid" style={{ gridTemplateColumns: `repeat(${STEPS.length}, minmax(0, 1fr))` }}>
        {STEPS.map((s, i) => {
          const isDone = done || i < idx;
          const isActive = !done && i === idx;
          const tone = s.human ? "accent" : "work";
          const fill = isDone ? (s.human ? "#ff7a2f" : i === STEPS.length - 1 ? "#0f9f6e" : "#2b2926") : "#ffffff";
          return (
            <li key={s.key} role="listitem" aria-current={isActive ? "step" : undefined} className="flex flex-col items-center gap-2 text-center">
              <motion.span
                initial={false}
                animate={{ scale: isActive ? 1.15 : 1 }}
                transition={{ type: "spring", stiffness: 300, damping: 20 }}
                className={cx("relative grid size-[18px] place-items-center rounded-full border-[3px]", isActive && "pulse-ring", isActive && (tone === "accent" ? "text-accent" : "text-work"))}
                style={{
                  background: isActive ? "#fff" : fill,
                  borderColor: isActive ? (tone === "accent" ? "#ff7a2f" : "#2b2926") : isDone ? fill : "#d6d1c7",
                  boxShadow: isActive ? `0 0 0 5px ${tone === "accent" ? "rgb(255 122 47 / .16)" : "rgb(43 41 38 / .1)"}` : undefined,
                }}
              />
              <span
                className={cx(
                  "hidden text-[12px] leading-tight sm:block",
                  isActive ? (s.human ? "font-semibold text-accent-ink" : "font-semibold text-ink") : isDone ? "text-ink-muted" : "text-ink-faint",
                )}
              >
                {s.label}
              </span>
            </li>
          );
        })}
      </ol>
      <p className="mt-1 text-center text-xs text-ink-muted sm:hidden">
        {idx >= 0 ? `Step ${idx + 1} of ${STEPS.length}: ${STEPS[idx].label}` : status === "FAILED" ? "Stopped" : ""}
      </p>
    </div>
  );
}
