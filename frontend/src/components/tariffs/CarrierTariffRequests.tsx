"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import ExportXlsxButton from "@/components/ui/ExportXlsxButton";
import { intlLocale } from "@/i18n/runtime";
import { errorMessage } from "@/lib/api/client";
import {
  createTariffRequest,
  getCurrentGrid,
  getTariffRequestSettings,
  listMyTariffRequests,
  parseGridExcel,
  withdrawTariffRequest,
  type TariffRequest,
  type TariffRequestStatus,
} from "@/lib/api/tariff_requests";
import GridDiff from "./GridDiff";
import GridEditor, { fromEditable, toEditable, type EditableRow } from "./GridEditor";

/* Кабинет перевозчика → «Тарифы»: предложить изменения сетки и следить за заявками. */

export const STATUS_COLORS: Record<TariffRequestStatus, { bg: string; color: string }> = {
  pending: { bg: "#FEF3C7", color: "#92400E" },
  approved: { bg: "#DCFCE7", color: "#166534" },
  approved_with_changes: { bg: "#E0F2FE", color: "#075985" },
  rejected: { bg: "#FEE2E2", color: "#991B1B" },
  withdrawn: { bg: "#F1F5F9", color: "#475569" },
};

const card: React.CSSProperties = { background: "#fff", border: "1px solid #E2E8EE", borderRadius: 16, padding: "18px 20px", marginTop: 16 };
const btn = (primary: boolean, busy = false): React.CSSProperties => ({
  padding: "10px 18px", borderRadius: 10, fontSize: 14, fontWeight: 600, fontFamily: "inherit",
  cursor: busy ? "not-allowed" : "pointer", opacity: busy ? 0.6 : 1,
  border: primary ? "none" : "1px solid #CFDCEA", background: primary ? "#0B2545" : "#fff", color: primary ? "#fff" : "#0B2545",
});

const today = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const fmtDate = (v: string | null) => (v ? new Date(`${v.slice(0, 10)}T00:00:00`).toLocaleDateString(intlLocale()) : "—");

export default function CarrierTariffRequests({ serviceId, serviceName }: { serviceId: number; serviceName: string }) {
  const t = useTranslations("carrier.tariffRequests");
  const [canRequest, setCanRequest] = useState<boolean | null>(null);
  const [requests, setRequests] = useState<TariffRequest[]>([]);
  const [editing, setEditing] = useState(false);
  const [rows, setRows] = useState<EditableRow[]>([]);
  const [from, setFrom] = useState(today());
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const excelInput = useRef<HTMLInputElement>(null);

  const load = useCallback(() => {
    listMyTariffRequests().then(setRequests).catch(() => setRequests([]));
  }, []);

  useEffect(() => {
    getTariffRequestSettings().then((s) => setCanRequest(s.can_request)).catch(() => setCanRequest(false));
    load();
  }, [load]);

  useEffect(() => { setEditing(false); setError(null); }, [serviceId]);

  const pending = requests.find((r) => r.service_id === serviceId && r.status === "pending");

  async function startEditing() {
    setError(null);
    try {
      const g = await getCurrentGrid(serviceId);
      setRows(toEditable(g.rows));
      setFrom(today());
      setComment("");
      setEditing(true);
    } catch (e) {
      setError(errorMessage(e, t("errors.load")));
    }
  }

  async function importExcel(file: File) {
    setError(null);
    try {
      setRows(toEditable((await parseGridExcel(file)).rows));
    } catch (e) {
      setError(errorMessage(e, t("errors.excel")));
    } finally {
      if (excelInput.current) excelInput.current.value = "";
    }
  }

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await createTariffRequest({ service_id: serviceId, effective_from: from, rows: fromEditable(rows), comment: comment.trim() || null });
      setEditing(false);
      load();
    } catch (e) {
      setError(errorMessage(e, t("errors.submit")));
    } finally {
      setBusy(false);
    }
  }

  async function withdraw(id: number) {
    if (!window.confirm(t("withdrawConfirm"))) return;
    try {
      await withdrawTariffRequest(id);
      load();
    } catch (e) {
      setError(errorMessage(e, t("errors.withdraw")));
    }
  }

  if (canRequest === false) {
    return <div style={{ ...card, fontSize: 13, color: "#64748b" }}>{t("apiPriced")}</div>;
  }

  return (
    <>
      <div style={card}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          <div>
            <div style={{ fontSize: 15, fontWeight: 700, color: "#0B2545" }}>{t("title", { service: serviceName })}</div>
            <div style={{ fontSize: 13, color: "#64748b", marginTop: 2 }}>{t("subtitle")}</div>
          </div>
          {!editing && !pending && (
            <button type="button" style={btn(true)} onClick={() => void startEditing()} disabled={canRequest === null}>
              {t("propose")}
            </button>
          )}
        </div>

        {pending && !editing && (
          <div style={{ marginTop: 12, padding: "10px 14px", background: "#FFFBEB", border: "1px solid #FDE68A", borderRadius: 10, fontSize: 13, color: "#92400E", display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap", alignItems: "center" }}>
            <span>{t("pendingBanner", { id: pending.id, date: fmtDate(pending.effective_from) })}</span>
            <button type="button" style={btn(false)} onClick={() => void withdraw(pending.id)}>{t("withdraw")}</button>
          </div>
        )}

        {error && <div role="alert" style={{ marginTop: 12, padding: "10px 14px", borderRadius: 10, background: "#FEF2F2", border: "1px solid #FECACA", color: "#B91C1C", fontSize: 13 }}>{error}</div>}

        {editing && (
          <div style={{ marginTop: 14, display: "flex", flexDirection: "column", gap: 12 }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <ExportXlsxButton endpoint="/carrier/tariff-requests/grid.xlsx" query={`service_id=${serviceId}`} label={t("downloadExcel")} />
              <button type="button" style={btn(false)} onClick={() => excelInput.current?.click()}>{t("uploadExcel")}</button>
              <input ref={excelInput} type="file" accept=".xlsx" style={{ display: "none" }} onChange={(e) => { const f = e.target.files?.[0]; if (f) void importExcel(f); }} />
            </div>
            <GridEditor rows={rows} onChange={setRows} />
            <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end" }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b" }}>
                {t("effectiveFrom")}
                <input type="date" min={today()} value={from} onChange={(e) => setFrom(e.target.value)} style={{ border: "1px solid #E2E8EE", borderRadius: 8, padding: "8px 10px", fontFamily: "inherit" }} />
              </label>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b", flex: 1, minWidth: 220 }}>
                {t("comment")}
                <input maxLength={2000} value={comment} onChange={(e) => setComment(e.target.value)} style={{ border: "1px solid #E2E8EE", borderRadius: 8, padding: "8px 10px", fontFamily: "inherit" }} />
              </label>
            </div>
            <div style={{ display: "flex", gap: 10 }}>
              <button type="button" style={btn(true, busy)} disabled={busy || rows.length === 0} onClick={() => void submit()}>
                {busy ? t("sending") : t("send")}
              </button>
              <button type="button" style={btn(false)} onClick={() => setEditing(false)}>{t("cancel")}</button>
            </div>
          </div>
        )}
      </div>

      <div style={card}>
        <div style={{ fontSize: 15, fontWeight: 700, color: "#0B2545", marginBottom: 10 }}>{t("myRequests")}</div>
        {requests.length === 0 ? (
          <div style={{ fontSize: 13, color: "#94a3b8" }}>{t("noRequests")}</div>
        ) : (
          requests.map((r) => {
            const c = STATUS_COLORS[r.status];
            return (
              <div key={r.id} style={{ borderTop: "1px solid #F1F5F9", padding: "10px 0" }}>
                <button
                  type="button"
                  onClick={() => setOpen(open === r.id ? null : r.id)}
                  aria-expanded={open === r.id}
                  style={{ display: "flex", width: "100%", justifyContent: "space-between", gap: 12, flexWrap: "wrap", alignItems: "center", border: "none", background: "none", padding: 0, cursor: "pointer", fontFamily: "inherit", textAlign: "left" }}
                >
                  <span style={{ fontSize: 14, color: "#0B2545" }}>
                    <b>#{r.id}</b> · {r.service_name} · {t("from", { date: fmtDate(r.applied_from ?? r.effective_from) })}
                  </span>
                  <span style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, background: c.bg, color: c.color }}>{t(`status.${r.status}`)}</span>
                </button>
                {r.admin_comment && <div style={{ fontSize: 13, color: "#475569", marginTop: 4 }}>{t("adminComment")}: {r.admin_comment}</div>}
                {open === r.id && (
                  <div style={{ marginTop: 10 }}>
                    <GridDiff before={r.base_rows} after={r.applied_rows ?? r.proposed_rows} />
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </>
  );
}
