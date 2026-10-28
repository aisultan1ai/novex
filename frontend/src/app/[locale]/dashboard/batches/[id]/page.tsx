"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";

import BatchStateBadge from "@/components/batches/BatchStateBadge";
import { useVisiblePolling } from "@/hooks/use-visible-polling";
import { Link } from "@/i18n/navigation";
import { intlLocale } from "@/i18n/runtime";
import {
  getBatch,
  initiateBatchTransfer,
  payBatchByContract,
  uploadBatchProof,
  type Batch,
  type BatchBankTransfer,
} from "@/lib/api/batches";
import { errorMessage } from "@/lib/api/client";
import { getMyContract } from "@/lib/api/contracts";
import { cityLabel } from "@/lib/cities";
import { orderStatusColors, useOrderStatusLabel } from "@/lib/status-labels";

/* Пакет «Несколько отправлений»: оплата одним переводом / по договору, один чек,
   статусы и трек-номера всех заказов пакета. */

const card: React.CSSProperties = { background: "#fff", border: "1px solid #E2E8EE", borderRadius: 16, padding: "20px 22px", marginBottom: 16 };
const primaryBtn = (busy = false): React.CSSProperties => ({
  padding: "12px 22px", borderRadius: 12, border: "none", background: busy ? "#94A6C0" : "#0B2545", color: "#fff",
  fontSize: 14, fontWeight: 600, cursor: busy ? "not-allowed" : "pointer", fontFamily: "inherit",
});
const outlineBtn = (busy = false): React.CSSProperties => ({
  padding: "12px 22px", borderRadius: 12, border: "1.5px solid #0B2545", background: "#fff", color: "#0B2545",
  fontSize: 14, fontWeight: 600, cursor: busy ? "not-allowed" : "pointer", opacity: busy ? 0.6 : 1, fontFamily: "inherit",
});

function money(v: string | number, currency = "KZT") {
  return `${new Intl.NumberFormat(intlLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(v))} ${currency === "KZT" ? "₸" : currency}`;
}

function Req({ label, value }: { label: string; value: string }) {
  if (!value) return null;
  return (
    <div style={{ display: "flex", justifyContent: "space-between", gap: 12, padding: "8px 0", borderBottom: "1px solid #F1F5F9", fontSize: 14 }}>
      <span style={{ color: "#64748b" }}>{label}</span>
      <span style={{ fontWeight: 600, color: "#0B2545", textAlign: "right", wordBreak: "break-all" }}>{value}</span>
    </div>
  );
}

export default function BatchPage() {
  const t = useTranslations("batches");
  const statusLabel = useOrderStatusLabel();
  const locale = useLocale();
  const params = useParams();
  const id = Number(params.id);

  const [batch, setBatch] = useState<Batch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [transfer, setTransfer] = useState<BatchBankTransfer | null>(null);
  const [hasContract, setHasContract] = useState(false);
  const [busy, setBusy] = useState<"transfer" | "contract" | "upload" | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [comment, setComment] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);

  const load = useCallback(() => {
    return getBatch(id).then(setBatch).catch((e) => setError(errorMessage(e, t("errors.load"))));
  }, [id, t]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    getMyContract().then((c) => setHasContract(!!c.contract && c.usable)).catch(() => setHasContract(false));
  }, []);

  const state = batch?.state;
  // Ждём оплату — реквизиты нужны на экране (запрос идемпотентный: те же транзакции).
  useEffect(() => {
    if ((state === "awaiting_payment" || state === "payment_rejected") && !transfer) {
      initiateBatchTransfer(id).then(setTransfer).catch(() => undefined);
    }
  }, [state, id, transfer]);

  // Чек на проверке — статус подтянется сам (в скрытой вкладке опрос на паузе).
  useVisiblePolling(() => load(), 15_000, { enabled: state === "payment_under_review" });

  async function startTransfer() {
    setBusy("transfer");
    setError(null);
    try {
      setTransfer(await initiateBatchTransfer(id));
      await load();
    } catch (e) {
      setError(errorMessage(e, t("errors.payment")));
    } finally {
      setBusy(null);
    }
  }

  async function payContract() {
    if (!window.confirm(t("payment.contractConfirm"))) return;
    setBusy("contract");
    setError(null);
    try {
      await payBatchByContract(id);
      await load();
    } catch (e) {
      setError(errorMessage(e, t("errors.payment")));
    } finally {
      setBusy(null);
    }
  }

  async function upload(e: React.FormEvent) {
    e.preventDefault();
    if (!file) return;
    setBusy("upload");
    setError(null);
    try {
      await uploadBatchProof(id, file, comment || undefined);
      setFile(null);
      setComment("");
      if (fileInput.current) fileInput.current.value = "";
      await load();
    } catch (err) {
      setError(errorMessage(err, t("errors.upload")));
    } finally {
      setBusy(null);
    }
  }

  if (!batch) {
    return error
      ? <div style={{ padding: "12px 16px", borderRadius: 10, background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c" }}>{error}</div>
      : <div style={{ padding: 40, textAlign: "center", color: "#64748b" }}>{t("loading")}</div>;
  }

  return (
    <>
      <div style={{ marginBottom: 16 }}>
        <Link href="/dashboard/batches" style={{ color: "#64748b", fontSize: 14, textDecoration: "none" }}>← {t("backToList")}</Link>
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap", marginTop: 8 }}>
          <h1 style={{ margin: 0, fontSize: 22, fontWeight: 700, color: "#0B2545" }}>{t("batchN", { id: batch.id })}</h1>
          <BatchStateBadge state={batch.state} />
        </div>
        <p style={{ margin: "4px 0 0", fontSize: 14, color: "#64748b" }}>
          {new Date(batch.created_at).toLocaleDateString(intlLocale())} · {cityLabel(batch.from_city, locale)} · {t("ordersCount", { n: batch.orders_count })} · {money(batch.total_amount, batch.currency)}
        </p>
        {(batch.carrier_pickup_status === "active" || batch.carrier_pickup_status === "cancelled") && (
          <div style={{ marginTop: 10, padding: "10px 14px", borderRadius: 10, fontSize: 13, lineHeight: 1.5,
            background: batch.carrier_pickup_status === "active" ? "#F0F9FF" : "#F8FAFC",
            border: `1px solid ${batch.carrier_pickup_status === "active" ? "#BAE6FD" : "#E2E8EE"}`,
            color: batch.carrier_pickup_status === "active" ? "#075985" : "#475569" }}>
            {batch.carrier_pickup_status === "active"
              ? t("groupPickup.active", { number: batch.carrier_pickup_number ?? "" })
              : t("groupPickup.cancelled")}
          </div>
        )}
      </div>

      {error && <div role="alert" style={{ padding: "12px 16px", borderRadius: 10, background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c", marginBottom: 16, fontSize: 14 }}>{error}</div>}

      {/* Оплата */}
      {batch.state === "awaiting_checkout" && (
        <section style={card}>
          <h2 style={{ margin: "0 0 8px", fontSize: 16, fontWeight: 700, color: "#0B2545" }}>{t("payment.title")}</h2>
          <p style={{ margin: "0 0 16px", fontSize: 14, color: "#475569" }}>{t("payment.due", { amount: money(batch.amount_due, batch.currency) })}</p>
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <button type="button" style={primaryBtn(busy === "transfer")} disabled={!!busy} onClick={() => void startTransfer()}>
              {busy === "transfer" ? t("payment.processing") : t("payment.transfer")}
            </button>
            {hasContract && (
              <button type="button" style={outlineBtn(busy === "contract")} disabled={!!busy} onClick={() => void payContract()}>
                {busy === "contract" ? t("payment.processing") : t("payment.contract")}
              </button>
            )}
          </div>
        </section>
      )}

      {(batch.state === "awaiting_payment" || batch.state === "payment_rejected") && (
        <section style={card}>
          <h2 style={{ margin: "0 0 8px", fontSize: 16, fontWeight: 700, color: "#0B2545" }}>{t("payment.requisites")}</h2>
          {batch.state === "payment_rejected" && (
            <div style={{ padding: "10px 14px", borderRadius: 10, background: "#FEF2F2", border: "1px solid #FECACA", color: "#991B1B", fontSize: 13, marginBottom: 12 }}>
              {t("payment.rejected")}
            </div>
          )}
          {transfer ? (
            <>
              <Req label={t("payment.recipient")} value={transfer.bank_details.recipient_name} />
              <Req label={t("payment.bank")} value={transfer.bank_details.bank_name} />
              <Req label="IBAN" value={transfer.bank_details.iban} />
              <Req label={t("payment.bin")} value={transfer.bank_details.bin} />
              <Req label={t("payment.bik")} value={transfer.bank_details.bik} />
              <Req label={t("payment.kbe")} value={transfer.bank_details.kbe} />
              <Req label={t("payment.knp")} value={transfer.bank_details.knp} />
              <Req label={t("payment.purpose")} value={transfer.bank_details.purpose} />
              <div style={{ display: "flex", justifyContent: "space-between", padding: "12px 0 4px", fontSize: 16 }}>
                <span style={{ color: "#64748b" }}>{t("payment.amount")}</span>
                <span style={{ fontWeight: 800, color: "#0B2545" }}>{money(transfer.amount, transfer.currency)}</span>
              </div>
            </>
          ) : (
            <div style={{ color: "#64748b", fontSize: 14 }}>{t("loading")}</div>
          )}
          <form onSubmit={upload} style={{ marginTop: 16, display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ fontSize: 13, color: "#475569" }}>{t("payment.proofHint")}</div>
            <input ref={fileInput} type="file" accept="image/jpeg,image/png,application/pdf" onChange={(e) => setFile(e.target.files?.[0] ?? null)} aria-label={t("payment.chooseFile")} />
            <input
              placeholder={t("payment.comment")}
              value={comment}
              maxLength={500}
              onChange={(e) => setComment(e.target.value)}
              style={{ border: "1px solid #E2E8EE", borderRadius: 10, padding: "10px 12px", fontSize: 14, fontFamily: "inherit" }}
            />
            <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
              <button type="submit" style={primaryBtn(busy === "upload" || !file)} disabled={!file || !!busy}>
                {busy === "upload" ? t("payment.uploading") : t("payment.upload")}
              </button>
              {hasContract && (
                <button type="button" style={outlineBtn(busy === "contract")} disabled={!!busy} onClick={() => void payContract()}>
                  {busy === "contract" ? t("payment.processing") : t("payment.contractInstead")}
                </button>
              )}
            </div>
          </form>
        </section>
      )}

      {batch.state === "payment_under_review" && (
        <section style={{ ...card, background: "#F5F3FF", borderColor: "#DDD6FE" }}>
          <div style={{ fontSize: 15, fontWeight: 700, color: "#5B21B6" }}>{t("payment.underReview")}</div>
          <div style={{ fontSize: 13, color: "#6D28D9", marginTop: 4 }}>{t("payment.underReviewHint")}</div>
        </section>
      )}

      {batch.state === "paid" && (
        <section style={{ ...card, background: "#F0FDF4", borderColor: "#BBF7D0" }}>
          <div style={{ fontSize: 15, fontWeight: 700, color: "#166534" }}>{t("payment.paid")}</div>
        </section>
      )}

      {/* Заказы пакета */}
      <section style={{ ...card, padding: 0, overflow: "hidden" }}>
        <div style={{ padding: "14px 20px", borderBottom: "1px solid #E2E8EE", fontSize: 15, fontWeight: 700, color: "#0B2545" }}>{t("ordersTitle")}</div>
        {batch.orders.map((o) => {
          const sc = orderStatusColors(o.status);
          return (
            <div key={o.id} style={{ display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap", padding: "12px 20px", borderBottom: "1px solid #F1F5F9", alignItems: "center" }}>
              <div style={{ minWidth: 0 }}>
                <Link href={`/dashboard/orders/${o.id}`} style={{ fontSize: 14, fontWeight: 700, color: "#0B2545" }}>#{o.id}</Link>
                <span style={{ fontSize: 14, color: "#0E1826" }}> · {o.recipient_name} · {cityLabel(o.to_city, locale)}</span>
                <div style={{ fontSize: 12, color: "#64748b", marginTop: 2 }}>
                  {o.carrier_name} · {o.tariff_name}
                  {o.tracking_number && <> · {t("tracking")}: <b style={{ color: "#0B2545" }}>{o.tracking_number}</b></>}
                </div>
                {o.dispatch_error && <div style={{ fontSize: 12, color: "#B91C1C", marginTop: 2 }}>{t("dispatchError")}: {o.dispatch_error}</div>}
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                <span style={{ fontSize: 14, fontWeight: 700, color: "#0B2545" }}>{money(o.price, o.currency)}</span>
                <span style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, background: sc.bg, color: sc.color, whiteSpace: "nowrap" }}>
                  {statusLabel(o.status)}
                </span>
              </div>
            </div>
          );
        })}
      </section>
    </>
  );
}
