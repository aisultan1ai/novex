"use client";

import { useCallback, useEffect, useState } from "react";
import { useTranslations } from "next-intl";

import BatchStateBadge from "@/components/batches/BatchStateBadge";
import { Link } from "@/i18n/navigation";
import { intlLocale } from "@/i18n/runtime";
import {
  adminApproveBatch,
  adminGetBatch,
  adminListBatches,
  adminRejectBatch,
  type AdminBatch,
  type AdminBatchListItem,
} from "@/lib/api/batches";
import { errorMessage } from "@/lib/api/client";
import { orderStatusColors, useOrderStatusLabel } from "@/lib/status-labels";

/* Админка: пакеты «Несколько отправлений» — один чек за весь пакет, одно решение. */

function money(v: string | number) {
  return `${new Intl.NumberFormat(intlLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(v))} ₸`;
}

const btn = (bg: string, color: string, border = "none"): React.CSSProperties => ({
  padding: "10px 18px", borderRadius: 10, border, background: bg, color, fontSize: 14, fontWeight: 600, cursor: "pointer", fontFamily: "inherit",
});

export default function AdminBatchesPage() {
  const t = useTranslations("admin.batches");
  const statusLabel = useOrderStatusLabel();
  const [tab, setTab] = useState<"payment_under_review" | "all">("payment_under_review");
  const [items, setItems] = useState<AdminBatchListItem[] | null>(null);
  const [open, setOpen] = useState<AdminBatch | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setItems(null);
    adminListBatches(tab).then(setItems).catch((e) => setError(errorMessage(e, t("loadFailed"))));
  }, [tab, t]);

  useEffect(() => { load(); }, [load]);

  async function openBatch(id: number) {
    setError(null);
    setReason("");
    try {
      setOpen(await adminGetBatch(id));
    } catch (e) {
      setError(errorMessage(e, t("loadFailed")));
    }
  }

  async function decide(action: "approve" | "reject") {
    if (!open) return;
    if (action === "reject" && reason.trim().length < 3) { setError(t("reasonRequired")); return; }
    if (action === "approve" && !window.confirm(t("approveConfirm", { n: open.orders.filter((o) => o.status === "payment_under_review").length, sum: money(open.amount_due) }))) return;
    setBusy(true);
    setError(null);
    try {
      if (action === "approve") await adminApproveBatch(open.id);
      else await adminRejectBatch(open.id, reason.trim());
      setOpen(null);
      load();
    } catch (e) {
      setError(errorMessage(e, t("actionFailed")));
    } finally {
      setBusy(false);
    }
  }

  const underReviewSum = open
    ? open.orders.filter((o) => o.status === "payment_under_review").reduce((s, o) => s + Number(o.price), 0)
    : 0;

  return (
    <>
      <div style={{ marginBottom: 16 }}>
        <h1 style={{ margin: "0 0 4px", fontSize: 22, fontWeight: 700, color: "#0B2545" }}>{t("title")}</h1>
        <p style={{ margin: 0, fontSize: 14, color: "#64748b" }}>{t("subtitle")}</p>
      </div>

      <div style={{ display: "flex", gap: 8, marginBottom: 16 }}>
        {(["payment_under_review", "all"] as const).map((k) => (
          <button key={k} type="button" onClick={() => { setTab(k); setOpen(null); }} style={tab === k ? btn("#0B2545", "#fff") : btn("#fff", "#475569", "1px solid #E2E8EE")}>
            {t(`tabs.${k}`)}
          </button>
        ))}
      </div>

      {error && <div role="alert" style={{ padding: "12px 16px", borderRadius: 10, background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c", marginBottom: 16, fontSize: 14 }}>{error}</div>}

      <div style={{ background: "#fff", border: "1px solid #E2E8EE", borderRadius: 16, overflow: "hidden", marginBottom: 20 }}>
        {items === null ? (
          <div style={{ padding: 32, textAlign: "center", color: "#64748b", fontSize: 14 }}>{t("loading")}</div>
        ) : items.length === 0 ? (
          <div style={{ padding: 32, textAlign: "center", color: "#94a3b8", fontSize: 14 }}>{t("empty")}</div>
        ) : (
          items.map((b) => (
            <button
              key={b.id}
              type="button"
              onClick={() => void openBatch(b.id)}
              style={{ display: "flex", width: "100%", justifyContent: "space-between", gap: 12, flexWrap: "wrap", alignItems: "center", padding: "14px 20px", border: "none", borderBottom: "1px solid #F1F5F9", background: open?.id === b.id ? "#F8FAFC" : "#fff", cursor: "pointer", fontFamily: "inherit", textAlign: "left" }}
            >
              <span>
                <span style={{ fontSize: 15, fontWeight: 700, color: "#0B2545" }}>#{b.id} · {b.client}</span>
                <span style={{ display: "block", fontSize: 13, color: "#64748b" }}>
                  {new Date(b.created_at).toLocaleDateString(intlLocale())} · {t("orders", { n: b.orders_count })} · {b.payment_reference}
                </span>
              </span>
              <span style={{ display: "flex", gap: 12, alignItems: "center" }}>
                <span style={{ fontSize: 15, fontWeight: 700, color: "#0B2545" }}>{money(b.total_amount)}</span>
                <BatchStateBadge state={b.state} />
              </span>
            </button>
          ))
        )}
      </div>

      {open && (
        <div style={{ background: "#fff", border: "1.5px solid #0B2545", borderRadius: 16, padding: "20px 22px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap", alignItems: "center", marginBottom: 12 }}>
            <h2 style={{ margin: 0, fontSize: 17, fontWeight: 700, color: "#0B2545" }}>
              #{open.id} · <Link href={`/dashboard/admin/users/${open.user_id}`} style={{ color: "#0B2545" }}>{open.client}</Link>
            </h2>
            <BatchStateBadge state={open.state} />
          </div>
          <div style={{ fontSize: 14, color: "#475569", marginBottom: 12 }}>
            {t("reference")}: <b>{open.payment_reference}</b> · {t("underReviewSum")}: <b>{money(underReviewSum)}</b>
          </div>
          {open.carrier_pickup_status && (
            <div style={{ fontSize: 13, marginBottom: 12, padding: "8px 12px", borderRadius: 8,
              background: open.carrier_pickup_status === "failed" ? "#FEF2F2" : "#F8FAFC",
              color: open.carrier_pickup_status === "failed" ? "#991B1B" : "#475569" }}>
              {t(`groupPickup.${open.carrier_pickup_status}`, { number: open.carrier_pickup_number ?? "" })}
              {open.carrier_pickup_error && <div style={{ marginTop: 4, fontFamily: "monospace", fontSize: 12 }}>{open.carrier_pickup_error}</div>}
            </div>
          )}
          {open.proof ? (
            <div style={{ padding: "12px 14px", background: "#F8FAFC", borderRadius: 10, marginBottom: 14, fontSize: 14 }}>
              <a href={open.proof.file_url} target="_blank" rel="noopener noreferrer" style={{ fontWeight: 600, color: "#0B2545" }}>
                {t("openProof")}: {open.proof.file_name} ↗
              </a>
              {open.proof.comment && <div style={{ color: "#64748b", marginTop: 4 }}>{open.proof.comment}</div>}
            </div>
          ) : (
            <div style={{ fontSize: 13, color: "#94a3b8", marginBottom: 14 }}>{t("noProof")}</div>
          )}

          <div style={{ border: "1px solid #E2E8EE", borderRadius: 12, overflow: "hidden", marginBottom: 16 }}>
            {open.orders.map((o) => {
              const sc = orderStatusColors(o.status);
              return (
                <div key={o.id} style={{ display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap", padding: "10px 14px", borderBottom: "1px solid #F1F5F9", fontSize: 13, alignItems: "center" }}>
                  <span>
                    <Link href={`/dashboard/admin/orders?order=${o.id}`} style={{ fontWeight: 700, color: "#0B2545" }}>#{o.id}</Link>
                    {" · "}{o.recipient_name} · {o.to_city} · {o.carrier_name}
                  </span>
                  <span style={{ display: "flex", gap: 10, alignItems: "center" }}>
                    <b style={{ color: "#0B2545" }}>{money(o.price)}</b>
                    <span style={{ padding: "2px 8px", borderRadius: 999, fontSize: 11, fontWeight: 600, background: sc.bg, color: sc.color }}>{statusLabel(o.status)}</span>
                  </span>
                </div>
              );
            })}
          </div>

          {open.state === "payment_under_review" && (
            <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
              <button type="button" disabled={busy} onClick={() => void decide("approve")} style={{ ...btn("#15803d", "#fff"), opacity: busy ? 0.6 : 1 }}>
                {t("approve")}
              </button>
              <input
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                maxLength={500}
                placeholder={t("reasonPlaceholder")}
                aria-label={t("reasonPlaceholder")}
                style={{ flex: 1, minWidth: 220, border: "1px solid #E2E8EE", borderRadius: 10, padding: "10px 12px", fontSize: 14, fontFamily: "inherit" }}
              />
              <button type="button" disabled={busy} onClick={() => void decide("reject")} style={{ ...btn("#fff", "#b91c1c", "1px solid #fecaca"), opacity: busy ? 0.6 : 1 }}>
                {t("reject")}
              </button>
            </div>
          )}
        </div>
      )}
    </>
  );
}
