"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import { getWorkCounters, type WorkCounters as Counters } from "@/lib/api/admin";
import { useIsMobile } from "@/hooks/use-is-mobile";
import { useVisiblePolling } from "@/hooks/use-visible-polling";
import { Link } from "@/i18n/navigation";

interface RowDef {
  key: keyof Counters;
  label: string;
  hint: string;
  href: string;
  // Rare problems: the row is hidden while the count is zero.
  hideWhenZero?: boolean;
}

// Order matters: the most frequent operator task first.
const ROWS: RowDef[] = [
  // label/hint - admin.counters.<key>.{label,hint}
  { key: "payment_review",       label: "payment_review",       hint: "payment_review",       href: "/dashboard/admin/orders?status=payment_under_review" },
  { key: "awaiting_dispatch",    label: "awaiting_dispatch",    hint: "awaiting_dispatch",    href: "/dashboard/admin/orders?status=paid,dispatch_queued" },
  { key: "cancellation_pending", label: "cancellation_pending", hint: "cancellation_pending", href: "/dashboard/admin/cancellations" },
  { key: "dispatch_failed",      label: "dispatch_failed",      hint: "dispatch_failed",      href: "/dashboard/admin/orders?status=dispatch_failed" },
  { key: "orphan_waybills",      label: "orphan_waybills",      hint: "orphan_waybills",      href: "/dashboard/admin/orders?orphan=1",  hideWhenZero: true },
  { key: "stuck_dispatch_jobs",  label: "stuck_dispatch_jobs",  hint: "stuck_dispatch_jobs",  href: "/dashboard/admin/dispatch-queue",   hideWhenZero: true },
  { key: "tariff_requests_pending", label: "tariff_requests_pending", hint: "tariff_requests_pending", href: "/dashboard/admin/carriers", hideWhenZero: true },
];

const NAVY = "#0B2545";
const MUTED = "#94a3b8";
const BORDER = "#E2E8EE";

/** «Требует внимания» — things that need a human (audit T6). */
export default function WorkCounters() {
  const isMobile = useIsMobile();
  const t = useTranslations("admin.counters");
  const [counters, setCounters] = useState<Counters | null>(null);
  const [error, setError] = useState<string | null>(null);

  const aliveRef = useRef(true);
  useEffect(() => () => { aliveRef.current = false; }, []);
  // Keep the desk fresh while it is open — a new proof shows up without a reload.
  // Hidden tab → no polling; coming back refreshes at once.
  useVisiblePolling(
    () =>
      getWorkCounters()
        .then((c) => { if (aliveRef.current) { setCounters(c); setError(null); } })
        .catch((e: Error) => { if (aliveRef.current) setError(e.message); }),
    60_000,
    { immediate: true },
  );

  const rows = ROWS.filter((r) => !r.hideWhenZero || (counters?.[r.key] ?? 0) > 0);
  const columns = isMobile ? 1 : 2;

  return (
    <section style={{ marginBottom: 32 }}>
      <div style={{ fontSize: 13, fontWeight: 600, color: "#64748b", textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 10 }}>
        {t("title")}
      </div>

      {error && (
        <div style={{ fontSize: 13, color: "#64748b", marginBottom: 10 }}>{t("loadFailed", { error })}</div>
      )}

      <div
        style={{
          background: "#ffffff",
          border: `1px solid ${BORDER}`,
          borderRadius: 16,
          overflow: "hidden",
          display: "grid",
          gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
        }}
      >
        {rows.map((r, i) => {
          const value = counters?.[r.key];
          const active = (value ?? 0) > 0;
          const lastRow = i >= rows.length - (rows.length % columns || columns);
          const rowStyle: React.CSSProperties = {
            display: "flex",
            alignItems: "center",
            gap: 12,
            padding: isMobile ? "14px 16px" : "16px 20px",
            textDecoration: "none",
            borderBottom: lastRow ? "none" : `1px solid ${BORDER}`,
            borderRight: columns > 1 && i % columns === 0 ? `1px solid ${BORDER}` : "none",
            transition: "background 0.15s",
          };
          const content = (
            <>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 14, fontWeight: 600, color: active ? NAVY : "#64748b" }}>{t(`${r.label}.label`)}</div>
                <div style={{ fontSize: 12, color: MUTED, marginTop: 2 }}>{t(`${r.hint}.hint`)}</div>
              </div>
              <div style={{ fontSize: 22, fontWeight: 700, color: active ? NAVY : "#CBD5E1", minWidth: 24, textAlign: "right" }}>
                {value ?? "–"}
              </div>
              <span aria-hidden style={{ color: active ? "#94a3b8" : "transparent", fontSize: 18, lineHeight: 1 }}>›</span>
            </>
          );
          // Nothing to open while the count is zero — a plain row, no link.
          if (!active) {
            return <div key={r.key} style={rowStyle}>{content}</div>;
          }
          return (
            <Link
              key={r.key}
              href={r.href}
              style={rowStyle}
              onMouseEnter={(e) => { e.currentTarget.style.background = "#F8FAFC"; }}
              onMouseLeave={(e) => { e.currentTarget.style.background = "transparent"; }}
            >
              {content}
            </Link>
          );
        })}
      </div>
    </section>
  );
}
