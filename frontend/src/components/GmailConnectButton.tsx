import { useState } from "react";
import { LogOut, Mail } from "lucide-react";
import { api, type GmailStatus } from "@/api/client";
import { Dot } from "@/components/ui/primitives";
import { navigate } from "@/lib/router";
import { cn } from "@/lib/utils";

/** The signed-in account at the foot of the sidebar: who you are, sign out, or revoke Gmail access. */
export function GmailConnectButton({ status, onChange }: { status: GmailStatus | null; onChange: () => void }) {
  const [busy, setBusy] = useState(false);

  if (status?.connected || status?.demo) {
    return (
      <div className="rounded-2xl border border-line bg-white px-3 py-2">
        <div className="flex items-center gap-2">
          <Dot tone="emerald" />
          <div className="min-w-0 flex-1">
            <p className="text-[11px] text-ink-faint">{status.demo ? "Demo guest" : "Signed in as"}</p>
            <p className="truncate text-[13px]" title={status.email}>{status.email}</p>
          </div>
          <button
            aria-label={status.demo ? "Leave demo" : "Sign out"}
            title={status.demo ? "Leave demo" : "Sign out"}
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              await api.logout().catch(() => {});
              navigate("/");
            }}
            className="grid size-8 cursor-pointer place-items-center rounded-full text-ink-faint hover:bg-raised hover:text-ink"
          >
            <LogOut className="size-4" />
          </button>
        </div>
        {!status.demo && <button
          disabled={busy}
          onClick={async () => {
            if (!confirm("Disconnect Gmail? ProcureGraph will stop sending RFQs and reading replies for your account, and you'll be signed out. Your requests are kept.")) return;
            setBusy(true);
            await api.gmailDisconnect().catch(() => {});
            onChange();
            navigate("/");
          }}
          className="mt-1 cursor-pointer pl-4 text-[11.5px] text-ink-faint underline-offset-2 hover:text-rose hover:underline"
        >
          Disconnect Gmail
        </button>}
      </div>
    );
  }

  const configured = status?.configured !== false;
  return (
    <button
      onClick={() => navigate("/start")}
      disabled={!configured}
      className={cn(
        "flex w-full items-center justify-center gap-2 rounded-full px-3 py-2.5 text-sm font-medium transition-colors",
        configured ? "cursor-pointer bg-ink text-white hover:bg-work-ink" : "cursor-not-allowed bg-raised text-ink-faint",
      )}
      title={configured ? "Sign in with Google" : "Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to backend/.env first"}
    >
      <Mail className="size-4" aria-hidden />
      {configured ? "Sign in with Google" : "Google sign-in not configured"}
    </button>
  );
}
