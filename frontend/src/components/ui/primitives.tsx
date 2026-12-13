import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { Loader2 } from "lucide-react";
import { cx } from "@/lib/format";

type Variant = "primary" | "secondary" | "ghost" | "accent" | "danger";

const VARIANTS: Record<Variant, string> = {
  primary: "bg-accent text-white shadow-[0_6px_16px_-8px_rgb(255_122_47/0.7)] hover:bg-[#f26a1d] disabled:bg-accent/50",
  secondary: "bg-white text-ink border border-line shadow-[0_1px_2px_rgb(60_50_40/0.05)] hover:border-line-strong hover:bg-canvas",
  ghost: "text-ink-muted hover:text-ink hover:bg-raised",
  accent: "bg-ink text-white hover:bg-work-ink disabled:bg-ink/40",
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
        "inline-flex cursor-pointer items-center justify-center gap-2 rounded-full font-medium transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-70",
        size === "sm" ? "h-8 px-3.5 text-[13px]" : "h-10 px-5 text-sm",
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

type Tone = "work" | "emerald" | "accent" | "rose" | "muted";
const TONES: Record<Tone, string> = {
  work: "bg-ink/6 text-ink ring-ink/12",
  emerald: "bg-emerald/10 text-emerald-ink ring-emerald/25",
  accent: "bg-accent/12 text-accent-ink ring-accent/30",
  rose: "bg-rose/8 text-rose ring-rose/25",
  muted: "bg-ink/5 text-ink-muted ring-ink/10",
};

export function Badge({ tone = "muted", children, className }: { tone?: Tone; children: ReactNode; className?: string }) {
  return (
    <span className={cx("inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset", TONES[tone], className)}>
      {children}
    </span>
  );
}

export function Dot({ tone, pulse }: { tone: Tone; pulse?: boolean }) {
  const color = { work: "text-work", emerald: "text-emerald", accent: "text-accent", rose: "text-rose", muted: "text-ink-faint" }[tone];
  return (
    <span className={cx("relative inline-block size-2 shrink-0 rounded-full bg-current", color, pulse && "pulse-ring")} aria-hidden />
  );
}

export function Panel({ title, actions, children, className, tone }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; tone?: "accent" }) {
  return (
    <section
      className={cx(
        "pg-card",
        tone === "accent" && "pg-card-lit",
        className,
      )}
    >
      {(title || actions) && (
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line/80 px-5 py-3.5">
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
  "w-full rounded-xl border border-line bg-white px-3.5 py-2.5 text-sm text-ink placeholder:text-ink-faint outline-none transition-colors focus:border-accent focus:ring-4 focus:ring-accent/15";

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
        checked ? "bg-accent" : "bg-line-strong",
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
