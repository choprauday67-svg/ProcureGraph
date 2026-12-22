import { Fragment, useMemo, useState } from "react";
import { motion } from "motion/react";
import { ChevronDown, FileSpreadsheet, FileText, FileJson, Mail, Table2, Layers, Trophy } from "lucide-react";
import type { NormalizedQuote, RFQDetail, SourceFormat } from "../api/client";
import { FIELD_LABEL, FORMAT_LABEL, QUOTE_STATUS_LABEL, cx, money, timeAgo } from "../lib/format";
import { Badge, Empty, Panel } from "@/components/ui/primitives";

const FORMAT_ICON: Record<SourceFormat, typeof Mail> = {
  unstructured_text: Mail,
  json: FileJson,
  csv: FileSpreadsheet,
  html_table: Table2,
  pdf: FileText,
  excel: FileSpreadsheet,
  mixed: Layers,
};

export function QuoteComparisonMatrix({ rfq }: { rfq: RFQDetail }) {
  const [open, setOpen] = useState<string | null>(null);
  const spec = rfq.rfq_spec;
  const budget = spec.target_budget_per_unit ?? null;
  const deadline = spec.deadline_days ?? null;

  // The server decides which version is current, what is comparable, and the order.
  const rows = useMemo(
    () =>
      rfq.quotes
        .filter((q) => q.is_latest)
        .sort((a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity) || Number(a.quote_status === "declined") - Number(b.quote_status === "declined")),
    [rfq.quotes],
  );
  /** Every version from the same sender, oldest first. */
  const history = (q: NormalizedQuote) =>
    rfq.quotes.filter((x) => x.vendor_id === q.vendor_id && x.vendor_name === q.vendor_name).sort((a, b) => a.version - b.version);
  const best = rows.find((r) => r.is_best);
  const awaiting = rfq.sent_threads.filter((t) => t.status === "SENT" && !rows.some((r) => r.vendor_id === t.vendor_id));
  const vendorName = (id: string) => rfq.vendors.find((v) => v.vendor_id === id)?.name ?? "Vendor";

  return (
    <Panel
      title={
        <span className="flex flex-wrap items-center gap-2">
          Quotes
          <span className="num text-sm font-normal text-ink-muted">{rows.filter((q) => q.sender_verified !== false).length} of {rfq.sent_threads.filter((t) => t.status === "SENT").length} replied</span>
        </span>
      }
      actions={
        best?.total_landed_cost != null && (
          <Badge tone="emerald">
            <Trophy className="size-3.5" aria-hidden /> Best landed: <span className="num">{money(best.total_landed_cost, best.currency, true)}</span>
          </Badge>
        )
      }
    >
      {rows.length === 0 ? (
        <Empty icon={<Mail className="size-8" />} title="No replies yet">
          We check your Gmail every 30 seconds. Replies can be plain text, a table, JSON, CSV, or an attached PDF or Excel file.
        </Empty>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[1080px] text-sm">
            <thead className="whitespace-nowrap text-left text-[12px] text-ink-faint">
              <tr className="border-b border-line">
                <th className="sticky left-0 z-[1] min-w-[230px] bg-surface px-4 py-2 font-medium">Vendor</th>
                <th className="px-2 py-2 font-medium">Status</th>
                <th className="px-2 py-2 text-right font-medium">Unit price</th>
                <th className="px-2 py-2 text-right font-medium">Tax</th>
                <th className="px-2 py-2 text-right font-medium">Shipping</th>
                <th className="px-2 py-2 text-right font-medium">Landed total</th>
                <th className="px-2 py-2 text-right font-medium">Lead time</th>
                <th className="px-2 py-2 font-medium">Warranty</th>
                <th className="px-2 py-2 font-medium">Payment</th>
                <th className="px-2 py-2 font-medium">Source</th>
                <th className="w-10 px-2 py-2" />
              </tr>
            </thead>
            <tbody>
              {rows.map((q, i) => {
                const isBest = best?.quote_id === q.quote_id;
                const overBudget = budget != null && q.unit_price != null && q.currency === q.base_currency && q.unit_price > budget;
                const late = deadline != null && q.lead_time_days != null && q.lead_time_days > deadline;
                const Icon = FORMAT_ICON[q.source_format];
                const expanded = open === q.quote_id;
                const versions = history(q);
                const before = versions[versions.length - 2];
                const repriced = q.version > 1 && before?.unit_price != null && q.unit_price != null && before.currency === q.currency && before.unit_price !== q.unit_price;
                return (
                  <Fragment key={q.quote_id}>
                    <motion.tr
                      initial={{ opacity: 0, backgroundColor: "rgba(15,159,110,0.14)" }}
                      animate={{ opacity: 1, backgroundColor: isBest ? "rgba(15,159,110,0.06)" : "rgba(0,0,0,0)" }}
                      transition={{ duration: 1.2, delay: i * 0.04 }}
                      className={cx("border-b border-line/60", q.quote_status === "declined" && "opacity-55", isBest && "shadow-[inset_3px_0_0_#0f9f6e]")}
                    >
                      <td className={cx("sticky left-0 z-[1] bg-surface px-4 py-3", isBest && "shadow-[inset_3px_0_0_#0f9f6e]")}>
                        <div className="font-medium leading-snug">{q.vendor_name}</div>
                        <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-ink-faint">
                          {isBest && <Badge tone="emerald">Best landed cost</Badge>}
                          {q.sender_verified === false && <Badge tone="accent">Unknown sender</Badge>}
                          {q.version > 1 && <Badge tone="work">Revised, v{q.version}</Badge>}
                          {timeAgo(q.created_at)}
                        </div>
                      </td>
                      <td className="px-2 py-3">
                        <Badge tone={q.quote_status === "complete_quote" ? "emerald" : q.quote_status === "declined" ? "muted" : "accent"}>
                          {QUOTE_STATUS_LABEL[q.quote_status]}
                        </Badge>
                      </td>
                      <td className={cx("num whitespace-nowrap px-2 py-3 text-right", overBudget && "text-accent-ink")}>
                        {money(q.unit_price, q.currency)}
                        {repriced && <div className="text-[11px] text-ink-faint">was <s>{money(before.unit_price, before.currency)}</s></div>}
                        {overBudget && budget && <div className="text-[11px]">+{(((q.unit_price! - budget) / budget) * 100).toFixed(1)}% vs budget</div>}
                      </td>
                      <td className="num whitespace-nowrap px-2 py-3 text-right">{q.tax_rate_percent == null ? "Not specified" : q.tax_status === "included" ? "Included" : `${q.tax_rate_percent}%`}</td>
                      <td className="num whitespace-nowrap px-2 py-3 text-right">{q.shipping_cost == null ? "Not specified" : q.shipping_status === "included" ? "Included" : money(q.shipping_cost, q.currency)}</td>
                      <td className={cx("num whitespace-nowrap px-2 py-3 text-right font-semibold", isBest ? "text-emerald-ink" : "text-ink")}>
                        {money(q.total_landed_cost, q.currency)}
                        {q.currency !== q.base_currency && q.total_in_base_currency != null && (
                          <div className="text-[11px] font-normal text-ink-faint">≈ {money(q.total_in_base_currency, q.base_currency)}</div>
                        )}
                        {q.rank == null && q.total_landed_cost != null && q.not_comparable_reason && (
                          <div className="text-[11px] font-normal text-accent-ink" title={q.not_comparable_reason}>Not ranked</div>
                        )}
                      </td>
                      <td className={cx("num whitespace-nowrap px-2 py-3 text-right", late && "text-accent-ink")}>
                        {q.lead_time_days != null ? `${q.lead_time_days} d` : "—"}
                        {late && <div className="text-[11px]">{q.lead_time_days! - deadline!} d late</div>}
                      </td>
                      <td className="max-w-[160px] truncate px-2 py-3 text-[13px] text-ink-muted" title={q.warranty_terms ?? ""}>{q.warranty_terms ?? "—"}</td>
                      <td className="max-w-[140px] truncate px-2 py-3 text-[13px] text-ink-muted" title={q.payment_terms ?? ""}>{q.payment_terms ?? "—"}</td>
                      <td className="px-2 py-3">
                        <Badge tone="work"><Icon className="size-3.5" aria-hidden />{FORMAT_LABEL[q.source_format]}</Badge>
                        <div className="num mt-1 text-[11px] text-ink-faint">{Math.round(q.confidence_score * 100)}% sure</div>
                      </td>
                      <td className="px-2 py-3">
                        <button
                          onClick={() => setOpen(expanded ? null : q.quote_id)}
                          aria-expanded={expanded}
                          aria-label={`Details for ${q.vendor_name}`}
                          className="grid size-8 cursor-pointer place-items-center rounded-md text-ink-muted hover:bg-raised hover:text-ink"
                        >
                          <ChevronDown className={cx("size-4 transition-transform", expanded && "rotate-180")} />
                        </button>
                      </td>
                    </motion.tr>
                    {expanded && (
                      <tr className="border-b border-line/60 bg-canvas/50">
                        <td colSpan={11} className="px-4 py-3 text-[13px]">
                          {versions.length > 1 && (
                            <div className="mb-4">
                              <p className="mb-1 text-ink-faint">Price history</p>
                              <ol className="space-y-0.5">
                                {versions.map((v) => (
                                  <li key={v.quote_id} className={cx("flex flex-wrap gap-x-4", !v.is_latest && "text-ink-muted")}>
                                    <span className="num w-6">v{v.version}</span>
                                    <span className="num">{money(v.unit_price, v.currency)} per unit</span>
                                    <span className="num">{v.total_landed_cost != null ? `${money(v.total_landed_cost, v.currency)} landed` : "no landed total"}</span>
                                    <span className="text-ink-faint">{FORMAT_LABEL[v.source_format]}, {timeAgo(v.created_at)}{v.is_latest ? ", current" : ""}</span>
                                  </li>
                                ))}
                              </ol>
                            </div>
                          )}
                          <div className="grid gap-4 md:grid-cols-3">
                            <div>
                              <p className="mb-1 text-ink-faint">Specs</p>
                              <p>{q.specs_matched ? "Meets every listed spec" : "Doesn't confirm all specs"}</p>
                            </div>
                            <div>
                              <p className="mb-1 text-ink-faint">Missing</p>
                              <p>{q.missing_fields.length ? q.missing_fields.map((f) => FIELD_LABEL[f] ?? f).join(", ") : "Nothing"}</p>
                              {q.not_comparable_reason && <p className="mt-1 text-ink-muted">Not ranked: {q.not_comparable_reason}</p>}
                            </div>
                            <div>
                              <p className="mb-1 text-ink-faint">Notes</p>
                              {q.anomalies_or_notes.length ? (
                                <ul className="list-disc space-y-0.5 pl-4 text-ink-muted">{q.anomalies_or_notes.map((n) => <li key={n}>{n}</li>)}</ul>
                              ) : (
                                <p className="text-ink-muted">None</p>
                              )}
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
              {awaiting.map((t) => (
                <tr key={t.vendor_id} className="border-b border-line/60 text-ink-faint">
                  <td className="sticky left-0 z-[1] bg-surface px-4 py-3">{vendorName(t.vendor_id)}</td>
                  <td className="px-2 py-3" colSpan={10}>{rfq.status === "COMPLETED" ? `No reply (RFQ sent ${timeAgo(t.sent_at)})` : `Waiting for a reply, sent ${timeAgo(t.sent_at)}`}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}
