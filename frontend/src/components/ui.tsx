import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { Loader2 } from "lucide-react";
import { cx } from "../lib/format";

type Variant = "primary" | "secondary" | "ghost" | "amber" | "danger";

const VARIANTS: Record<Variant, string> = {
  primary: "bg-indigo text-white hover:bg-indigo-soft disabled:bg-indigo/40",
  secondary: "bg-raised text-ink border border-line hover:border-line-strong hover:bg-[#1b2846]",
  ghost: "text-ink-muted hover:text-ink hover:bg-raised",
  amber: "bg-amber text-[#1a1203] hover:bg-amber-soft disabled:bg-amber/40",
  danger: "text-rose hover:bg-rose/10",
};

interface BtnProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  loading?: boolean;
  size?: "sm" | "md";
}

export const Button = forwardRef<HTMLButtonElement, BtnProps>(function Button(
  { variant = "secondary", loading, size = "md", className, children, disabled, ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      disabled={disabled || loading}
      className={cx(
        "inline-flex cursor-pointer items-center justify-center gap-2 rounded-lg font-medium transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-70",
        size === "sm" ? "h-8 px-3 text-[13px]" : "h-10 px-4 text-sm",
        VARIANTS[variant],
        className,
      )}
      {...rest}
    >
      {loading && <Loader2 className="size-4 animate-spin" aria-hidden />}
      {children}
    </button>
  );
});

type Tone = "indigo" | "emerald" | "amber" | "rose" | "muted";
const TONES: Record<Tone, string> = {
  indigo: "bg-indigo/12 text-indigo-soft ring-indigo/30",
  emerald: "bg-emerald/12 text-emerald-soft ring-emerald/30",
  amber: "bg-amber/12 text-amber-soft ring-amber/35",
  rose: "bg-rose/12 text-[#fb7185] ring-rose/30",
  muted: "bg-white/5 text-ink-muted ring-white/10",
};

export function Badge({ tone = "muted", children, className }: { tone?: Tone; children: ReactNode; className?: string }) {
  return (
    <span className={cx("inline-flex items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-0.5 text-xs font-medium ring-1 ring-inset", TONES[tone], className)}>
      {children}
    </span>
  );
}

export function Dot({ tone, pulse }: { tone: Tone; pulse?: boolean }) {
  const color = { indigo: "text-indigo", emerald: "text-emerald", amber: "text-amber", rose: "text-rose", muted: "text-ink-faint" }[tone];
  return (
    <span className={cx("relative inline-block size-2 shrink-0 rounded-full bg-current", color, pulse && "pulse-ring")} aria-hidden />
  );
}

export function Panel({ title, actions, children, className, tone }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; tone?: "amber" }) {
  return (
    <section
      className={cx(
        "rounded-xl border bg-surface/90 backdrop-blur-sm",
        tone === "amber" ? "border-amber/40 shadow-[0_0_0_1px_rgb(245_158_11/0.12),0_12px_40px_-16px_rgb(245_158_11/0.35)]" : "border-line",
        className,
      )}
    >
      {(title || actions) && (
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-3">
          <div className="min-w-0 text-[15px] font-semibold">{title}</div>
          {actions && <div className="flex items-center gap-2">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function Field({ label, hint, children, htmlFor }: { label: string; hint?: string; children: ReactNode; htmlFor?: string }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={htmlFor} className="block text-[13px] font-medium text-ink-muted">
        {label}
      </label>
      {children}
      {hint && <p className="text-xs text-ink-faint">{hint}</p>}
    </div>
  );
}

export const inputCls =
  "w-full rounded-lg border border-line bg-canvas px-3 py-2 text-sm text-ink placeholder:text-ink-faint outline-none transition-colors focus:border-indigo focus:ring-2 focus:ring-indigo/25";

export function Toggle({ checked, onChange, label, id, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; id: string; disabled?: boolean }) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cx(
        "relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full transition-colors duration-200 disabled:cursor-not-allowed disabled:opacity-60",
        checked ? "bg-emerald" : "bg-line-strong",
      )}
    >
      <span className={cx("inline-block size-5 rounded-full bg-white shadow transition-transform duration-200", checked ? "translate-x-5" : "translate-x-0.5")} />
    </button>
  );
}

export function Empty({ icon, title, children }: { icon?: ReactNode; title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-6 py-12 text-center">
      {icon && <div className="text-ink-faint">{icon}</div>}
      <p className="font-medium">{title}</p>
      {children && <div className="max-w-md text-sm text-ink-muted">{children}</div>}
    </div>
  );
}
