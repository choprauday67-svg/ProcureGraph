import { useState } from "react";
import { LogOut, Mail } from "lucide-react";
import { api, type GmailStatus } from "../api/client";
import { cx } from "../lib/format";
import { Dot } from "@/components/ui/primitives";

export function GmailConnectButton({ status, onChange }: { status: GmailStatus | null; onChange: () => void }) {
  const [busy, setBusy] = useState(false);

  if (status?.connected) {
    return (
      <div className="flex items-center gap-2 rounded-2xl border border-line bg-white px-3 py-2">
        <Dot tone="emerald" />
        <div className="min-w-0 flex-1">
          <p className="text-[11px] text-ink-faint">Sending from</p>
          <p className="truncate text-[13px]" title={status.email}>{status.email}</p>
        </div>
        <button
          aria-label="Disconnect Gmail"
          title="Disconnect Gmail"
          disabled={busy}
          onClick={async () => {
            if (!confirm("Disconnect Gmail? ProcureGraph will stop sending RFQs and reading replies until you reconnect.")) return;
            setBusy(true);
            await api.gmailDisconnect().catch(() => {});
            setBusy(false);
            onChange();
          }}
          className="grid size-8 cursor-pointer place-items-center rounded-md text-ink-faint hover:bg-raised hover:text-ink"
        >
          <LogOut className="size-4" />
        </button>
      </div>
    );
  }

  const configured = status?.configured !== false;
  return (
    <a
      href={configured ? api.gmailConnectUrl : undefined}
      aria-disabled={!configured}
      className={cx(
        "flex items-center justify-center gap-2 rounded-full px-3 py-2.5 text-sm font-medium transition-colors",
        configured ? "cursor-pointer bg-ink text-white hover:bg-work-ink" : "cursor-not-allowed bg-raised text-ink-faint",
      )}
      title={configured ? "Connect your Gmail with Google sign-in" : "Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to backend/.env first"}
    >
      <Mail className="size-4" aria-hidden />
      {configured ? "Connect Gmail" : "Gmail not configured"}
    </a>
  );
}
