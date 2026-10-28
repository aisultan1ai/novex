"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";

import { useIsAdmin } from "@/hooks/use-is-admin";
import { Link } from "@/i18n/navigation";
import { intlLocale } from "@/i18n/runtime";
import { errorMessage } from "@/lib/api/client";
import {
  getCustomerContract,
  saveCustomerContract,
  type Contract,
  type ContractPayload,
} from "@/lib/api/contracts";

/** Договор клиента в карточке пользователя (админка): просмотр, включение, изменение. */

const EMPTY: ContractPayload = {
  contract_number: "",
  contract_date: new Date().toISOString().slice(0, 10),
  valid_until: null,
  payment_terms_days: null,
  status: "active",
  comment: null,
};

const input: React.CSSProperties = {
  width: "100%",
  border: "1px solid #E2E8EE",
  borderRadius: 8,
  padding: "9px 12px",
  fontSize: 14,
  fontFamily: "inherit",
  boxSizing: "border-box",
  background: "#fff",
};

const labelStyle: React.CSSProperties = {
  display: "block",
  fontSize: 12,
  fontWeight: 600,
  color: "#64748b",
  marginBottom: 4,
};

function money(v: string) {
  return new Intl.NumberFormat(intlLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(v));
}

function date(v: string | null) {
  return v ? new Date(`${v}T00:00:00`).toLocaleDateString(intlLocale()) : "-";
}

export default function ContractCard({ userId }: { userId: number }) {
  const t = useTranslations("admin.contract");
  const isAdmin = useIsAdmin();
  const [contract, setContract] = useState<Contract | null>(null);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<ContractPayload>(EMPTY);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getCustomerContract(userId)
      .then((r) => setContract(r.contract))
      .catch((e) => setError(errorMessage(e, t("loadFailed"))))
      .finally(() => setLoading(false));
  }, [userId, t]);

  function startEdit() {
    setForm(contract ? {
      contract_number: contract.contract_number,
      contract_date: contract.contract_date,
      valid_until: contract.valid_until,
      payment_terms_days: contract.payment_terms_days,
      status: contract.status,
      comment: contract.comment,
    } : EMPTY);
    setError(null);
    setEditing(true);
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const r = await saveCustomerContract(userId, form);
      setContract(r.contract);
      setEditing(false);
    } catch (err) {
      setError(errorMessage(err, t("saveFailed")));
    } finally {
      setSaving(false);
    }
  }

  const set = <K extends keyof ContractPayload>(k: K, v: ContractPayload[K]) => setForm((f) => ({ ...f, [k]: v }));

  return (
    <div style={{ background: "#ffffff", border: "1px solid #E2E8EE", borderRadius: 16, padding: "20px 24px", marginBottom: 24 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 12 }}>
        <h2 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: "#0B2545" }}>{t("title")}</h2>
        {isAdmin && !editing && !loading && (
          <button
            type="button"
            onClick={startEdit}
            style={{ padding: "8px 16px", borderRadius: 10, border: "1px solid #0B2545", background: "#fff", color: "#0B2545", fontSize: 13, fontWeight: 600, cursor: "pointer", fontFamily: "inherit" }}
          >
            {contract ? t("edit") : t("enable")}
          </button>
        )}
      </div>

      {error && (
        <div style={{ padding: "10px 14px", borderRadius: 10, background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c", fontSize: 13, marginBottom: 12 }}>
          {error}
        </div>
      )}

      {loading ? (
        <div style={{ color: "#64748b", fontSize: 14 }}>{t("loading")}</div>
      ) : editing ? (
        <form onSubmit={save} style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 12 }}>
          <label>
            <span style={labelStyle}>{t("fields.number")}</span>
            <input style={input} required maxLength={100} value={form.contract_number} onChange={(e) => set("contract_number", e.target.value)} />
          </label>
          <label>
            <span style={labelStyle}>{t("fields.date")}</span>
            <input style={input} type="date" required value={form.contract_date} onChange={(e) => set("contract_date", e.target.value)} />
          </label>
          <label>
            <span style={labelStyle}>{t("fields.validUntil")}</span>
            <input style={input} type="date" value={form.valid_until ?? ""} onChange={(e) => set("valid_until", e.target.value || null)} />
          </label>
          <label>
            <span style={labelStyle}>{t("fields.terms")}</span>
            <input
              style={input}
              type="number"
              min={0}
              max={365}
              value={form.payment_terms_days ?? ""}
              onChange={(e) => set("payment_terms_days", e.target.value === "" ? null : Number(e.target.value))}
            />
          </label>
          <label>
            <span style={labelStyle}>{t("fields.status")}</span>
            <select style={input} value={form.status} onChange={(e) => set("status", e.target.value as ContractPayload["status"])}>
              <option value="active">{t("status.active")}</option>
              <option value="suspended">{t("status.suspended")}</option>
            </select>
          </label>
          <label style={{ gridColumn: "1 / -1" }}>
            <span style={labelStyle}>{t("fields.comment")}</span>
            <textarea style={{ ...input, minHeight: 60, resize: "vertical" }} maxLength={2000} value={form.comment ?? ""} onChange={(e) => set("comment", e.target.value || null)} />
          </label>
          <div style={{ gridColumn: "1 / -1", display: "flex", gap: 10 }}>
            <button
              type="submit"
              disabled={saving}
              style={{ padding: "10px 20px", borderRadius: 10, border: "none", background: "#0B2545", color: "#fff", fontSize: 14, fontWeight: 600, cursor: saving ? "not-allowed" : "pointer", opacity: saving ? 0.7 : 1, fontFamily: "inherit" }}
            >
              {saving ? t("saving") : t("save")}
            </button>
            <button
              type="button"
              onClick={() => setEditing(false)}
              disabled={saving}
              style={{ padding: "10px 20px", borderRadius: 10, border: "1px solid #E2E8EE", background: "#fff", color: "#475569", fontSize: 14, fontWeight: 600, cursor: "pointer", fontFamily: "inherit" }}
            >
              {t("cancel")}
            </button>
          </div>
        </form>
      ) : contract ? (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 16 }}>
          {[
            [t("fields.number"), contract.contract_number],
            [t("fields.date"), date(contract.contract_date)],
            [t("fields.validUntil"), contract.valid_until ? date(contract.valid_until) : t("unlimited")],
            [t("fields.status"), contract.usable ? t("status.active") : contract.status === "suspended" ? t("status.suspended") : t("status.expired")],
            [t("fields.terms"), contract.payment_terms_days != null ? t("days", { n: contract.payment_terms_days }) : "-"],
            [t("debt"), `${money(contract.debt)} ₸ · ${t("debtCount", { n: contract.debt_count })}`],
          ].map(([label, value]) => (
            <div key={label}>
              <div style={{ fontSize: 12, fontWeight: 600, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 4 }}>{label}</div>
              <div style={{ fontSize: 15, fontWeight: 600, color: "#0B2545" }}>{value}</div>
            </div>
          ))}
          {contract.comment && (
            <div style={{ gridColumn: "1 / -1", fontSize: 13, color: "#475569" }}>{contract.comment}</div>
          )}
          <div style={{ gridColumn: "1 / -1" }}>
            <Link href={`/dashboard/admin/contracts?user_id=${userId}`} style={{ fontSize: 14, fontWeight: 600, color: "#0B2545" }}>
              {t("openSettlements")} →
            </Link>
          </div>
        </div>
      ) : (
        <div style={{ color: "#64748b", fontSize: 14 }}>{t("none")}</div>
      )}
    </div>
  );
}
