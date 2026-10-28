"use client";

import { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { useTranslations } from "next-intl";

import { STATUS_COLORS } from "@/components/tariffs/CarrierTariffRequests";
import GridDiff from "@/components/tariffs/GridDiff";
import GridEditor, { fromEditable, toEditable, type EditableRow } from "@/components/tariffs/GridEditor";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { intlLocale } from "@/i18n/runtime";
import { ApiError, errorMessage } from "@/lib/api/client";
import {
  adminApproveTariffRequest,
  adminListTariffRequests,
  adminRejectTariffRequest,
  type AdminTariffRequest,
} from "@/lib/api/tariff_requests";

/* Админка → Перевозчики → карточка → «Заявки на тарифы»: «было → стало»,
   одобрить / одобрить с правками / отклонить, предупреждение о конфликте. */

const card: React.CSSProperties = { background: "#fff", border: "1px solid #E2E8EE", borderRadius: 16, padding: "18px 20px", marginBottom: 16 };
const btn = (bg: string, color: string, border = "none", busy = false): React.CSSProperties => ({
  padding: "10px 18px", borderRadius: 10, border, background: bg, color, fontSize: 14, fontWeight: 600,
  cursor: busy ? "not-allowed" : "pointer", opacity: busy ? 0.6 : 1, fontFamily: "inherit",
});
const fmtDate = (v: string | null) => (v ? new Date(`${v.slice(0, 10)}T00:00:00`).toLocaleDateString(intlLocale()) : "—");

function PendingRequest({ req, onDone }: { req: AdminTariffRequest; onDone: () => void }) {
  const t = useTranslations("admin.tariffRequests");
  const isAdmin = useIsAdmin();
  const [editRows, setEditRows] = useState<EditableRow[] | null>(null);
  const [from, setFrom] = useState(req.effective_from);
  const [comment, setComment] = useState("");
  const [force, setForce] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(req.conflict);

  async function approve() {
    setBusy(true);
    setError(null);
    try {
      await adminApproveTariffRequest(req.id, {
        rows: editRows ? fromEditable(editRows) : null,
        effective_from: from,
        comment: comment.trim() || null,
        force,
      });
      onDone();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setConflict(true);
      setError(errorMessage(e, t("errors.action")));
    } finally {
      setBusy(false);
    }
  }

  async function reject() {
    if (comment.trim().length < 3) { setError(t("errors.reason")); return; }
    setBusy(true);
    setError(null);
    try {
      await adminRejectTariffRequest(req.id, comment.trim());
      onDone();
    } catch (e) {
      setError(errorMessage(e, t("errors.action")));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ ...card, borderColor: "#FDE68A" }}>
      <div style={{ display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap", marginBottom: 10 }}>
        <div>
          <div style={{ fontSize: 16, fontWeight: 700, color: "#0B2545" }}>#{req.id} · {req.service_name}</div>
          <div style={{ fontSize: 13, color: "#64748b" }}>
            {t("submitted", { date: fmtDate(req.created_at) })} · {t("wantsFrom", { date: fmtDate(req.effective_from) })}
          </div>
          {req.carrier_comment && <div style={{ fontSize: 13, color: "#475569", marginTop: 4 }}>«{req.carrier_comment}»</div>}
        </div>
        <span style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, height: "fit-content", background: STATUS_COLORS.pending.bg, color: STATUS_COLORS.pending.color }}>{t("status.pending")}</span>
      </div>

      {conflict && (
        <div role="alert" style={{ padding: "10px 14px", background: "#FEF2F2", border: "1px solid #FECACA", borderRadius: 10, fontSize: 13, color: "#991B1B", marginBottom: 12 }}>
          {t("conflict")}
          <label style={{ display: "flex", gap: 8, alignItems: "center", marginTop: 8, fontWeight: 600 }}>
            <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
            {t("forceApply")}
          </label>
        </div>
      )}

      <div style={{ fontSize: 13, fontWeight: 600, color: "#475569", margin: "4px 0 8px" }}>{t("diffTitle")}</div>
      <GridDiff before={req.current_rows ?? req.base_rows} after={editRows ? fromEditable(editRows) : req.proposed_rows} />

      {isAdmin && (
        <>
          {editRows && (
            <div style={{ marginTop: 14 }}>
              <div style={{ fontSize: 13, fontWeight: 600, color: "#475569", marginBottom: 8 }}>{t("editTitle")}</div>
              <GridEditor rows={editRows} onChange={setEditRows} />
            </div>
          )}
          {error && <div role="alert" style={{ marginTop: 12, padding: "10px 14px", borderRadius: 10, background: "#FEF2F2", border: "1px solid #FECACA", color: "#B91C1C", fontSize: 13 }}>{error}</div>}
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end", marginTop: 14 }}>
            <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b" }}>
              {t("applyFrom")}
              <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} style={{ border: "1px solid #E2E8EE", borderRadius: 8, padding: "8px 10px", fontFamily: "inherit" }} />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b", flex: 1, minWidth: 220 }}>
              {t("comment")}
              <input value={comment} maxLength={2000} onChange={(e) => setComment(e.target.value)} placeholder={t("commentPlaceholder")} style={{ border: "1px solid #E2E8EE", borderRadius: 8, padding: "8px 10px", fontFamily: "inherit" }} />
            </label>
          </div>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginTop: 12 }}>
            <button type="button" disabled={busy || (conflict && !force)} onClick={() => void approve()} style={btn("#15803d", "#fff", "none", busy || (conflict && !force))}>
              {editRows ? t("approveWithChanges") : t("approve")}
            </button>
            {!editRows && (
              <button type="button" disabled={busy} onClick={() => setEditRows(toEditable(req.proposed_rows))} style={btn("#fff", "#0B2545", "1px solid #CFDCEA", busy)}>
                {t("edit")}
              </button>
            )}
            {editRows && (
              <button type="button" disabled={busy} onClick={() => setEditRows(null)} style={btn("#fff", "#475569", "1px solid #E2E8EE", busy)}>
                {t("discardEdits")}
              </button>
            )}
            <button type="button" disabled={busy} onClick={() => void reject()} style={btn("#fff", "#b91c1c", "1px solid #fecaca", busy)}>
              {t("reject")}
            </button>
          </div>
        </>
      )}
    </div>
  );
}

export default function CarrierTariffRequestsAdminPage() {
  const t = useTranslations("admin.tariffRequests");
  const { id } = useParams<{ id: string }>();
  const carrierId = Number(id);
  const [items, setItems] = useState<AdminTariffRequest[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);

  const load = useCallback(() => {
    adminListTariffRequests({ carrier_id: carrierId })
      .then(setItems)
      .catch((e) => setError(errorMessage(e, t("errors.load"))));
  }, [carrierId, t]);

  useEffect(() => { load(); }, [load]);

  if (error) return <div style={{ padding: "12px 16px", borderRadius: 10, background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c" }}>{error}</div>;
  if (!items) return <div style={{ padding: 32, color: "#64748b" }}>{t("loading")}</div>;

  const pending = items.filter((r) => r.status === "pending");
  const history = items.filter((r) => r.status !== "pending");

  return (
    <>
      {pending.length === 0 && <div style={{ ...card, color: "#64748b", fontSize: 14 }}>{t("noPending")}</div>}
      {pending.map((r) => (
        <PendingRequest
          key={r.id}
          req={r}
          onDone={() => { load(); window.dispatchEvent(new Event("novex:tariffRequestsChanged")); }}
        />
      ))}

      {history.length > 0 && (
        <div style={card}>
          <div style={{ fontSize: 15, fontWeight: 700, color: "#0B2545", marginBottom: 8 }}>{t("history")}</div>
          {history.map((r) => {
            const c = STATUS_COLORS[r.status];
            return (
              <div key={r.id} style={{ borderTop: "1px solid #F1F5F9", padding: "10px 0" }}>
                <button
                  type="button"
                  aria-expanded={open === r.id}
                  onClick={() => setOpen(open === r.id ? null : r.id)}
                  style={{ display: "flex", width: "100%", justifyContent: "space-between", gap: 12, flexWrap: "wrap", border: "none", background: "none", padding: 0, cursor: "pointer", fontFamily: "inherit", textAlign: "left" }}
                >
                  <span style={{ fontSize: 14, color: "#0B2545" }}>
                    <b>#{r.id}</b> · {r.service_name} · {r.applied_from ? t("appliedFrom", { date: fmtDate(r.applied_from) }) : fmtDate(r.created_at)}
                  </span>
                  <span style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, background: c.bg, color: c.color }}>{t(`status.${r.status}`)}</span>
                </button>
                {r.admin_comment && <div style={{ fontSize: 13, color: "#475569", marginTop: 4 }}>{r.admin_comment}</div>}
                {open === r.id && <div style={{ marginTop: 10 }}><GridDiff before={r.base_rows} after={r.applied_rows ?? r.proposed_rows} /></div>}
              </div>
            );
          })}
        </div>
      )}
    </>
  );
}
