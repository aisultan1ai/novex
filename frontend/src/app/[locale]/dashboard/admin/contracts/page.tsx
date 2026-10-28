"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";

import ExportXlsxButton from "@/components/ui/ExportXlsxButton";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { Link } from "@/i18n/navigation";
import { intlLocale } from "@/i18n/runtime";
import { errorMessage } from "@/lib/api/client";
import {
  chargesQuery,
  createSettlement,
  listCharges,
  listContracts,
  listSettlements,
  type ChargeStatus,
  type ChargesFilter,
  type ChargesPage,
  type ContractListItem,
  type Settlement,
} from "@/lib/api/contracts";

/* Расчёты с клиентами по договору: начисления за период, закрытие долга пачкой,
   выгрузка в Excel, история закрытий. */

const STATUS_COLORS: Record<ChargeStatus, { bg: string; color: string }> = {
  unpaid: { bg: "#FEF3C7", color: "#92400E" },
  paid: { bg: "#DCFCE7", color: "#166534" },
  cancelled: { bg: "#F1F5F9", color: "#475569" },
  refund_pending: { bg: "#FEE2E2", color: "#991B1B" },
};

const control: React.CSSProperties = {
  border: "1px solid #E2E8EE",
  borderRadius: 8,
  padding: "8px 12px",
  fontSize: 14,
  fontFamily: "inherit",
  background: "#fff",
};

const card: React.CSSProperties = {
  background: "#ffffff",
  border: "1px solid #E2E8EE",
  borderRadius: 16,
};

function money(v: string | number) {
  return new Intl.NumberFormat(intlLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(v));
}

function fmtDate(v: string | null) {
  return v ? new Date(v.length === 10 ? `${v}T00:00:00` : v).toLocaleDateString(intlLocale()) : "-";
}

const today = () => new Date().toISOString().slice(0, 10);

export default function AdminContractsPage() {
  const t = useTranslations("admin.contracts");
  const isAdmin = useIsAdmin();

  const [contracts, setContracts] = useState<ContractListItem[]>([]);
  const [filter, setFilter] = useState<ChargesFilter>({});
  // URL читаем после монтирования (на сервере его нет), до этого не грузим —
  // иначе первый запрос ушёл бы без выбранного клиента.
  const [ready, setReady] = useState(false);
  const [page, setPage] = useState(1);
  const [data, setData] = useState<ChargesPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [settleOpen, setSettleOpen] = useState(false);
  const [settleForm, setSettleForm] = useState({ paid_on: today(), payment_reference: "", comment: "" });
  const [settling, setSettling] = useState(false);
  const [settlements, setSettlements] = useState<Settlement[]>([]);

  useEffect(() => {
    // Переход из карточки клиента: ?user_id=…
    const id = Number(new URLSearchParams(window.location.search).get("user_id"));
    if (Number.isInteger(id) && id > 0) setFilter({ user_id: id });
    setReady(true);
    listContracts().then(setContracts).catch(() => setContracts([]));
  }, []);

  const load = useCallback(() => {
    if (!ready) return;
    setLoading(true);
    setError(null);
    listCharges({ ...filter, page, size: 50 })
      .then((r) => { setData(r); setSelected(new Set()); })
      .catch((e) => setError(errorMessage(e, t("loadFailed"))))
      .finally(() => setLoading(false));
    if (filter.user_id) {
      listSettlements(filter.user_id).then(setSettlements).catch(() => setSettlements([]));
    } else {
      setSettlements([]);
    }
  }, [filter, page, ready, t]);

  useEffect(() => { load(); }, [load]);

  const setF = <K extends keyof ChargesFilter>(k: K, v: ChargesFilter[K]) => {
    setPage(1);
    setFilter((f) => ({ ...f, [k]: v || undefined }));
  };

  const selectable = useMemo(() => (data?.items ?? []).filter((c) => c.status === "unpaid"), [data]);
  const selectedSum = useMemo(
    () => (data?.items ?? []).filter((c) => selected.has(c.id)).reduce((s, c) => s + Number(c.amount), 0),
    [data, selected],
  );
  // Закрывать пачкой можно только начисления одного клиента — выберите клиента в фильтре.
  const canSettle = isAdmin && !!filter.user_id;

  function toggle(id: number) {
    setSelected((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id); else n.add(id);
      return n;
    });
  }

  function toggleAll() {
    setSelected((s) => (s.size === selectable.length ? new Set() : new Set(selectable.map((c) => c.id))));
  }

  async function settle(e: React.FormEvent) {
    e.preventDefault();
    if (!filter.user_id || selected.size === 0) return;
    setSettling(true);
    setError(null);
    try {
      await createSettlement({
        user_id: filter.user_id,
        charge_ids: [...selected],
        paid_on: settleForm.paid_on,
        payment_reference: settleForm.payment_reference || null,
        comment: settleForm.comment || null,
        period_from: filter.date_from ?? null,
        period_to: filter.date_to ?? null,
      });
      setSettleOpen(false);
      setSettleForm({ paid_on: today(), payment_reference: "", comment: "" });
      load();
    } catch (err) {
      setError(errorMessage(err, t("settleFailed")));
    } finally {
      setSettling(false);
    }
  }

  const exportQuery = chargesQuery({ user_id: filter.user_id, date_from: filter.date_from, date_to: filter.date_to, status: filter.status });
  const cols = canSettle ? "36px 110px 80px 1fr 1fr 130px 150px" : "110px 80px 1fr 1fr 130px 150px";

  return (
    <>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: 16, flexWrap: "wrap", marginBottom: 20 }}>
        <div>
          <h1 style={{ margin: "0 0 4px", fontSize: 22, fontWeight: 700, color: "#0B2545" }}>{t("title")}</h1>
          <p style={{ margin: 0, fontSize: 14, color: "#64748b" }}>{t("subtitle")}</p>
        </div>
        <ExportXlsxButton endpoint="/admin/contracts/charges/export" query={exportQuery} />
      </div>

      {/* Фильтры */}
      <div style={{ ...card, padding: "16px 20px", display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end", marginBottom: 16 }}>
        <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b", minWidth: 240 }}>
          {t("filters.client")}
          <select style={control} value={filter.user_id ?? ""} onChange={(e) => setF("user_id", e.target.value ? Number(e.target.value) : undefined)}>
            <option value="">{t("filters.allClients")}</option>
            {contracts.map((c) => (
              <option key={c.user_id} value={c.user_id}>{c.client} · {c.contract_number}</option>
            ))}
          </select>
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b" }}>
          {t("filters.from")}
          <input style={control} type="date" value={filter.date_from ?? ""} onChange={(e) => setF("date_from", e.target.value)} />
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b" }}>
          {t("filters.to")}
          <input style={control} type="date" value={filter.date_to ?? ""} onChange={(e) => setF("date_to", e.target.value)} />
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b" }}>
          {t("filters.status")}
          <select style={control} value={filter.status ?? ""} onChange={(e) => setF("status", (e.target.value || undefined) as ChargeStatus | undefined)}>
            <option value="">{t("filters.allStatuses")}</option>
            {(Object.keys(STATUS_COLORS) as ChargeStatus[]).map((s) => (
              <option key={s} value={s}>{t(`status.${s}`)}</option>
            ))}
          </select>
        </label>
      </div>

      {/* Итоги */}
      {data && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 12, marginBottom: 16 }}>
          {(["unpaid", "paid", "refund_pending"] as const).map((k) => (
            <div key={k} style={{ ...card, padding: "14px 18px" }}>
              <div style={{ fontSize: 12, fontWeight: 600, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.04em" }}>{t(`totals.${k}`)}</div>
              <div style={{ fontSize: 20, fontWeight: 700, color: k === "unpaid" ? "#92400E" : "#0B2545", marginTop: 4 }}>{money(data.totals[k])} ₸</div>
            </div>
          ))}
        </div>
      )}

      {error && (
        <div style={{ padding: "12px 16px", borderRadius: 10, background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c", marginBottom: 16, fontSize: 14 }}>
          {error}
        </div>
      )}

      {!canSettle && isAdmin && (
        <div style={{ fontSize: 13, color: "#64748b", marginBottom: 12 }}>{t("pickClientHint")}</div>
      )}

      {/* Закрытие пачкой */}
      {canSettle && selected.size > 0 && (
        <div style={{ ...card, padding: "14px 20px", marginBottom: 12, borderColor: "#0B2545" }}>
          {!settleOpen ? (
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <span style={{ fontSize: 14, color: "#0B2545", fontWeight: 600 }}>
                {t("selected", { n: selected.size, sum: money(selectedSum) })}
              </span>
              <button
                type="button"
                onClick={() => setSettleOpen(true)}
                style={{ padding: "9px 18px", borderRadius: 10, border: "none", background: "#0B2545", color: "#fff", fontSize: 14, fontWeight: 600, cursor: "pointer", fontFamily: "inherit" }}
              >
                {t("markPaid")}
              </button>
            </div>
          ) : (
            <form onSubmit={settle} style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "flex-end" }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b" }}>
                {t("settle.paidOn")}
                <input style={control} type="date" required value={settleForm.paid_on} onChange={(e) => setSettleForm((f) => ({ ...f, paid_on: e.target.value }))} />
              </label>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b" }}>
                {t("settle.reference")}
                <input style={control} maxLength={100} value={settleForm.payment_reference} onChange={(e) => setSettleForm((f) => ({ ...f, payment_reference: e.target.value }))} />
              </label>
              <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, fontWeight: 600, color: "#64748b", flex: 1, minWidth: 200 }}>
                {t("settle.comment")}
                <input style={control} maxLength={2000} value={settleForm.comment} onChange={(e) => setSettleForm((f) => ({ ...f, comment: e.target.value }))} />
              </label>
              <button
                type="submit"
                disabled={settling}
                style={{ padding: "9px 18px", borderRadius: 10, border: "none", background: "#0B2545", color: "#fff", fontSize: 14, fontWeight: 600, cursor: settling ? "not-allowed" : "pointer", opacity: settling ? 0.7 : 1, fontFamily: "inherit" }}
              >
                {settling ? t("settle.saving") : t("settle.confirm", { n: selected.size, sum: money(selectedSum) })}
              </button>
              <button
                type="button"
                onClick={() => setSettleOpen(false)}
                style={{ padding: "9px 18px", borderRadius: 10, border: "1px solid #E2E8EE", background: "#fff", color: "#475569", fontSize: 14, fontWeight: 600, cursor: "pointer", fontFamily: "inherit" }}
              >
                {t("settle.cancel")}
              </button>
            </form>
          )}
        </div>
      )}

      {/* Начисления */}
      <div style={{ ...card, overflow: "hidden", marginBottom: 24 }}>
        <div style={{ display: "grid", gridTemplateColumns: cols, gap: 12, padding: "10px 20px", background: "#f8fafc", borderBottom: "1px solid #E2E8EE", fontSize: 11, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.05em", alignItems: "center" }}>
          {canSettle && (
            <input type="checkbox" aria-label={t("selectAll")} checked={selectable.length > 0 && selected.size === selectable.length} onChange={toggleAll} disabled={selectable.length === 0} />
          )}
          <span>{t("cols.date")}</span><span>{t("cols.order")}</span><span>{t("cols.client")}</span><span>{t("cols.route")}</span>
          <span style={{ textAlign: "right" }}>{t("cols.amount")}</span><span>{t("cols.status")}</span>
        </div>
        {loading ? (
          <div style={{ padding: 32, textAlign: "center", color: "#64748b", fontSize: 14 }}>{t("loading")}</div>
        ) : !data || data.items.length === 0 ? (
          <div style={{ padding: 32, textAlign: "center", color: "#94a3b8", fontSize: 14 }}>{t("empty")}</div>
        ) : (
          data.items.map((c) => {
            const sc = STATUS_COLORS[c.status];
            return (
              <div key={c.id} style={{ display: "grid", gridTemplateColumns: cols, gap: 12, padding: "12px 20px", borderBottom: "1px solid #f1f5f9", alignItems: "center", fontSize: 13 }}>
                {canSettle && (
                  <input
                    type="checkbox"
                    aria-label={t("selectOrder", { id: c.order_id })}
                    checked={selected.has(c.id)}
                    disabled={c.status !== "unpaid"}
                    onChange={() => toggle(c.id)}
                  />
                )}
                <span style={{ color: "#475569" }}>{fmtDate(c.created_at)}</span>
                <Link href={`/dashboard/admin/orders?order=${c.order_id}`} style={{ fontFamily: "monospace", fontWeight: 600, color: "#0B2545" }}>#{c.order_id}</Link>
                <span style={{ color: "#0B2545", fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{c.client}</span>
                <span style={{ color: "#475569" }}>{c.route}{c.carrier ? ` · ${c.carrier}` : ""}</span>
                <span style={{ textAlign: "right", fontWeight: 700, color: "#0B2545" }}>{money(c.amount)} {c.currency === "KZT" ? "₸" : c.currency}</span>
                <span>
                  <span style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, background: sc.bg, color: sc.color }}>{t(`status.${c.status}`)}</span>
                </span>
              </div>
            );
          })
        )}
        {data && data.pages > 1 && (
          <div style={{ display: "flex", justifyContent: "center", gap: 8, padding: 12 }}>
            <button type="button" style={control} disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>←</button>
            <span style={{ fontSize: 13, color: "#64748b", alignSelf: "center" }}>{page} / {data.pages}</span>
            <button type="button" style={control} disabled={page >= data.pages} onClick={() => setPage((p) => p + 1)}>→</button>
          </div>
        )}
      </div>

      {/* История закрытий выбранного клиента */}
      {filter.user_id && (
        <div style={{ ...card, overflow: "hidden" }}>
          <div style={{ padding: "14px 20px", borderBottom: "1px solid #E2E8EE", fontSize: 15, fontWeight: 700, color: "#0B2545" }}>{t("history.title")}</div>
          {settlements.length === 0 ? (
            <div style={{ padding: 24, textAlign: "center", color: "#94a3b8", fontSize: 14 }}>{t("history.empty")}</div>
          ) : (
            settlements.map((s) => (
              <div key={s.id} style={{ display: "grid", gridTemplateColumns: "60px 110px 1fr 1fr 150px", gap: 12, padding: "12px 20px", borderBottom: "1px solid #f1f5f9", fontSize: 13, alignItems: "center" }}>
                <span style={{ fontFamily: "monospace", color: "#94a3b8" }}>#{s.id}</span>
                <span style={{ color: "#475569" }}>{fmtDate(s.paid_on)}</span>
                <span style={{ color: "#475569" }}>
                  {s.period_from || s.period_to ? `${fmtDate(s.period_from)} – ${fmtDate(s.period_to)}` : t("history.noPeriod")}
                  {s.payment_reference ? ` · ${s.payment_reference}` : ""}
                </span>
                <span style={{ color: "#475569" }}>{t("history.count", { n: s.charges_count })}{s.comment ? ` · ${s.comment}` : ""}</span>
                <span style={{ textAlign: "right", fontWeight: 700, color: "#0B2545" }}>{money(s.total_amount)} ₸</span>
              </div>
            ))
          )}
        </div>
      )}
    </>
  );
}
