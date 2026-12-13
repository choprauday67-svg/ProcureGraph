import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Alert } from "../api/client";

/**
 * Live alerts over SSE, with a 5s polling fallback if the stream drops.
 * `onRfqEvent` fires whenever the backend reports an RFQ changed so views can refetch.
 */
export function useAlertStream(onRfqEvent?: (rfqId: string) => void) {
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [mode, setMode] = useState<"connecting" | "live" | "polling">("connecting");
  const cb = useRef(onRfqEvent);
  cb.current = onRfqEvent;

  const merge = useCallback((incoming: Alert[]) => {
    setAlerts((prev) => {
      const seen = new Map(prev.map((a) => [a.id, a]));
      for (const a of incoming) seen.set(a.id, a);
      return [...seen.values()].sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 150);
    });
  }, []);

  useEffect(() => {
    let es: EventSource | null = null;
    let poll: number | undefined;
    let closed = false;

    const startPolling = () => {
      if (poll) return;
      setMode("polling");
      poll = window.setInterval(() => api.listAlerts().then(merge).catch(() => {}), 5000);
    };

    api.listAlerts().then(merge).catch(() => {});
    try {
      es = new EventSource("/api/alerts/stream");
      es.addEventListener("ready", () => {
        setMode("live");
        if (poll) {
          window.clearInterval(poll);
          poll = undefined;
        }
      });
      es.addEventListener("alert", (e) => {
        const a = JSON.parse((e as MessageEvent).data) as Alert;
        merge([a]);
        if (a.rfq_id) cb.current?.(a.rfq_id);
      });
      es.addEventListener("rfq", (e) => {
        const d = JSON.parse((e as MessageEvent).data) as { rfq_id: string };
        cb.current?.(d.rfq_id);
      });
      es.onerror = () => {
        if (!closed) startPolling();
      };
    } catch {
      startPolling();
    }
    return () => {
      closed = true;
      es?.close();
      if (poll) window.clearInterval(poll);
    };
  }, [merge]);

  return { alerts, mode, setAlerts };
}

export function usePrefersReducedMotion() {
  const [reduced, setReduced] = useState(
    () => typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  );
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const fn = () => setReduced(mq.matches);
    mq.addEventListener("change", fn);
    return () => mq.removeEventListener("change", fn);
  }, []);
  return reduced;
}
