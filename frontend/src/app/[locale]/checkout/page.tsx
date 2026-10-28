"use client";

import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { ArrowLeft, Copy, Check } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";

import { useAuth } from "@/components/providers/auth-provider";
import EmailVerificationNotice from "@/components/auth/EmailVerificationNotice";
import { errorMessage } from "@/lib/api/client";
import { useIsMobile } from "@/hooks/use-is-mobile";
import { useVisiblePolling } from "@/hooks/use-visible-polling";
import { ApiError, getOrderDraft, proceedToCheckout } from "@/lib/api/orders";
import {
  initiatePayment,
  getPaymentStatus,
  uploadPaymentProof,
  type PaymentData,
} from "@/lib/api/payments";
import { getMyContract, payByContract, type MyContract } from "@/lib/api/contracts";
import type { OrderDraftResponse } from "@/types/order";
import { Link, useRouter } from "@/i18n/navigation";
import { intlLocale } from "@/i18n/runtime";
import { cityLabel } from "@/lib/cities";

// Ключи перевода shipment.steps.<key> - те же шаги, что в оформлении отправки.
const STEPS = ["details", "sender", "recipient", "payment"];
const MAX_FILE_SIZE_BYTES = 5 * 1024 * 1024;
const POLL_INTERVAL_MS = 5000;
const POLL_MAX_ATTEMPTS = 360;

// Подписи - checkout.status.<status>.
const STATUS_LABEL_KEYS = new Set([
  "awaiting_payment", "payment_under_review", "paid", "dispatch_queued", "payment_rejected", "cancelled",
]);

const STATUS_COLORS: Record<string, { bg: string; color: string }> = {
  awaiting_payment:     { bg: "#FEF3C7", color: "#92400E" },
  payment_under_review: { bg: "#E6EEF7", color: "#1E40AF" },
  paid:                 { bg: "#DCFCE7", color: "#166534" },
  dispatch_queued:      { bg: "#DCFCE7", color: "#166534" },
  payment_rejected:     { bg: "#FEE2E2", color: "#991B1B" },
  cancelled:            { bg: "#F1F5F9", color: "#475569" },
};

function formatPrice(price: number, currency: string): string {
  return `${new Intl.NumberFormat(intlLocale(), {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(price)} ${currency}`;
}

function InfoRow({ lbl, val }: { lbl: string; val: string | null | undefined }) {
  if (!val) return null;
  return (
    <div style={{ marginBottom: 10 }}>
      <div style={{ fontSize: 12, color: "#5F6E7E", marginBottom: 3 }}>{lbl}</div>
      <div style={{ fontSize: 14, fontWeight: 600, color: "#0E1826" }}>{val}</div>
    </div>
  );
}

function Stepper({ current }: { current: number }) {
  const isMobile = useIsMobile();
  const t = useTranslations("shipment.steps");
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 0, marginBottom: 40 }}>
      {STEPS.map((label, i) => {
        const done = i < current;
        const active = i === current;
        return (
          <div key={i} style={{ display: "flex", alignItems: "center", flex: i < STEPS.length - 1 ? 1 : "none" }}>
            <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 6 }}>
              <div style={{
                width: isMobile ? 32 : 40, height: isMobile ? 32 : 40, borderRadius: "50%",
                border: done || active ? "none" : "2px solid #E2E8EE",
                background: done ? "#10B981" : active ? "#0B2545" : "#ffffff",
                display: "flex", alignItems: "center", justifyContent: "center",
                font: `700 ${isMobile ? "13px" : "15px"}/1 Inter Variable, sans-serif`,
                color: done || active ? "#ffffff" : "#9CA3AF",
                boxShadow: active ? "0 0 0 4px rgba(11,37,69,0.15)" : "none",
                flexShrink: 0, transition: "all 0.2s",
              }}>
                {done ? <Check size={isMobile ? 13 : 16} strokeWidth={3} /> : i + 1}
              </div>
              {!isMobile && (
                <span style={{ font: "500 12px/1 Inter Variable, sans-serif", color: active ? "#0E1826" : done ? "#10B981" : "#9CA3AF", whiteSpace: "nowrap" }}>
                  {t(label)}
                </span>
              )}
            </div>
            {i < STEPS.length - 1 && (
              <div style={{ flex: 1, height: 2, background: done ? "#10B981" : "#E2E8EE", margin: "0 6px", marginBottom: isMobile ? 0 : 18, transition: "background 0.2s" }} />
            )}
          </div>
        );
      })}
    </div>
  );
}

/** Вариант «Оформить по договору» под кнопкой оплаты переводом. */
function ContractOption({
  number,
  busy,
  disabled,
  onClick,
  separated = true,
}: {
  number: string;
  busy: boolean;
  disabled: boolean;
  onClick: () => void;
  /** Отделить чертой от блока выше (когда вариант идёт под оплатой переводом). */
  separated?: boolean;
}) {
  const t = useTranslations("checkout");
  return (
    <div style={separated ? { marginTop: 20, paddingTop: 20, borderTop: "1px solid #E2E8EE" } : undefined}>
      <div style={{ font: "600 14px/1.3 Inter Variable, sans-serif", color: "#0E1826", marginBottom: 6 }}>
        {t("contract.title")}
      </div>
      <div style={{ font: "400 13px/1.5 Inter Variable, sans-serif", color: "#5F6E7E", marginBottom: 14 }}>
        {t("contract.text", { number })}
      </div>
      <button
        type="button"
        onClick={onClick}
        disabled={busy || disabled}
        aria-busy={busy}
        style={{
          background: "#ffffff",
          color: "#0B2545",
          border: "1.5px solid #0B2545",
          borderRadius: 12,
          padding: "12px 24px",
          font: "600 14px/1 Inter Variable, sans-serif",
          cursor: busy || disabled ? "not-allowed" : "pointer",
          opacity: busy || disabled ? 0.6 : 1,
          fontFamily: "inherit",
        }}
      >
        {busy ? t("processing") : t("contract.button")}
      </button>
    </div>
  );
}

function ReqRow({ label, value, copy: copyable }: { label: string; value: string; copy?: boolean }) {
  const isMobile = useIsMobile();
  const t = useTranslations("checkout");
  const [copied, setCopied] = useState(false);
  const handleCopy = () => {
    void navigator.clipboard.writeText(value);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  // A detail the admin left empty in «Настройки» is not shown to the customer.
  if (!value || !value.trim()) return null;
  return (
    <div
      style={{
        display: "flex",
        // Phone: label above value. Side by side, a 160px label + IBAN + «Копировать»
        // is wider than the screen and pushes the whole page sideways.
        flexDirection: isMobile ? "column" : "row",
        justifyContent: "space-between",
        alignItems: isMobile ? "flex-start" : "center",
        padding: "10px 0",
        borderBottom: "1px solid #F1F5F9",
        gap: isMobile ? 6 : 12,
      }}
    >
      <span style={{ font: "400 13px/1 Inter Variable, sans-serif", color: "#5F6E7E", minWidth: isMobile ? 0 : 160, flexShrink: 0 }}>{label}</span>
      <span
        style={{
          font: "500 14px/1.4 Inter Variable, sans-serif",
          color: "#0E1826",
          display: "flex",
          gap: 10,
          alignItems: "center",
          flexWrap: "wrap",
          minWidth: 0,
          maxWidth: "100%",
          textAlign: isMobile ? "left" : "right",
          overflowWrap: "anywhere",
        }}
      >
        {value}
        {copyable && (
          <button
            onClick={handleCopy}
            style={{ background: "none", border: "1px solid #E2E8EE", borderRadius: 6, padding: "3px 8px", cursor: "pointer", color: copied ? "#166534" : "#5F6E7E", display: "flex", alignItems: "center", gap: 4, transition: "all 0.15s", flexShrink: 0 }}
          >
            {copied ? <Check size={12} /> : <Copy size={12} />}
            <span style={{ font: "500 11px/1 Inter Variable, sans-serif" }}>{copied ? t("copied") : t("copy")}</span>
          </button>
        )}
      </span>
    </div>
  );
}

function CheckoutPageInner() {
  const t = useTranslations("checkout");
  const locale = useLocale();
  const router = useRouter();
  const searchParams = useSearchParams();
  const { isAuthenticated, isLoading: authLoading } = useAuth();
  const isMobile = useIsMobile();

  const draftId = useMemo(() => {
    const raw = searchParams.get("draftId");
    if (!raw) return null;
    const n = Number(raw);
    return Number.isInteger(n) && n > 0 ? n : null;
  }, [searchParams]);

  // Draft state
  const [draft, setDraft] = useState<OrderDraftResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Unverified customers get 403 {code: "email_not_verified"} from checkout /
  // payment — show a dedicated «подтвердите email» panel instead of a raw error.
  const [needsEmailVerify, setNeedsEmailVerify] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);

  // View: "summary" → show order details + pay button; "payment" → show bank details + upload
  const [view, setView] = useState<"summary" | "payment">("summary");
  const [isPaying, setIsPaying] = useState(false);

  // Клиент по договору (договор включает админ): может оформить заказ без
  // оплаты переводом. null — договора нет / ещё не загрузили.
  const [contract, setContract] = useState<MyContract | null>(null);
  const [isPayingContract, setIsPayingContract] = useState(false);

  // Payment state
  const [paymentData, setPaymentData] = useState<PaymentData | null>(null);
  const [status, setStatus] = useState<string>("");
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploadSuccess, setUploadSuccess] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const pollAttemptsRef = useRef(0);
  // Ожидание проверки чека закончено (оплачен / отменён / лимит попыток).
  const [pollDone, setPollDone] = useState(false);

  useEffect(() => {
    if (!authLoading && !isAuthenticated) {
      router.push(`/login?next=/checkout?draftId=${draftId ?? ""}`);
    }
  }, [isAuthenticated, authLoading, draftId, router]);

  useEffect(() => {
    if (!isAuthenticated || !draftId) return;
    async function load() {
      setIsLoading(true);
      setError(null);
      setNeedsEmailVerify(false);
      try {
        let data = await getOrderDraft(draftId!);
        if (data.status === "shipment_details_completed") {
          data = await proceedToCheckout(draftId!);
        }
        if (data.status === "paid") {
          router.replace("/dashboard/orders");
          return;
        }
        setDraft(data);
        // If payment already initiated (e.g. user returning after leaving), skip straight to payment view
        if (data.status === "awaiting_payment" || data.status === "payment_rejected") {
          const payment = await initiatePayment(String(draftId!));
          setPaymentData(payment);
          setStatus(payment.status);
          setView("payment");
        }
      } catch (err) {
        if (err instanceof ApiError && err.code === "email_not_verified") {
          setNeedsEmailVerify(true);
        } else {
          setError(errorMessage(err, t("errors.load")));
        }
      } finally {
        setIsLoading(false);
      }
    }
    void load();
  }, [isAuthenticated, draftId, router, reloadKey]);

  useEffect(() => {
    if (!uploadSuccess) return;
    pollAttemptsRef.current = 0;
    setPollDone(false);
  }, [uploadSuccess]);

  // Ждём решения оператора по чеку. В скрытой вкладке опрос на паузе (чек
  // проверяют до получаса — забытая вкладка не должна дёргать сервер каждые 5 с),
  // при возврате на вкладку статус обновляется сразу.
  useVisiblePolling(
    async () => {
      pollAttemptsRef.current += 1;
      if (pollAttemptsRef.current >= POLL_MAX_ATTEMPTS) {
        setPollDone(true);
        return;
      }
      const s = await getPaymentStatus(String(draftId));
      setStatus(s.status);
      if (s.status === "paid" || s.status === "dispatch_queued") {
        setPollDone(true);
        router.push("/dashboard/orders");
      } else if (s.status === "cancelled") {
        setPollDone(true);
      } else if (s.status === "payment_rejected") {
        setPollDone(true);
        setUploadSuccess(false);
        setUploadError(t("errors.rejected"));
      }
    },
    POLL_INTERVAL_MS,
    { enabled: uploadSuccess && !!draftId && !pollDone },
  );

  useEffect(() => {
    if (!isAuthenticated) return;
    getMyContract()
      .then((c) => setContract(c.contract && c.usable ? c : null))
      .catch(() => setContract(null));
  }, [isAuthenticated]);

  async function handleContractPay() {
    if (!draftId || !contract?.contract) return;
    if (!window.confirm(t("contract.confirm", { number: contract.contract.contract_number }))) return;
    setIsPayingContract(true);
    setError(null);
    try {
      await payByContract(draftId);
      router.push("/dashboard/orders");
    } catch (err) {
      if (err instanceof ApiError && err.code === "email_not_verified") {
        setNeedsEmailVerify(true);
      } else {
        setError(errorMessage(err, t("errors.contract")));
      }
      setIsPayingContract(false);
    }
  }

  async function handlePay() {
    if (!draftId || !draft) return;
    setIsPaying(true);
    setError(null);
    try {
      const data = await initiatePayment(String(draftId));
      setPaymentData(data);
      setStatus(data.status);
      setView("payment");
    } catch (err) {
      if (err instanceof ApiError && err.code === "email_not_verified") {
        setNeedsEmailVerify(true);
      } else {
        setError(errorMessage(err, t("errors.initiate")));
      }
    } finally {
      setIsPaying(false);
    }
  }

  const handleUpload = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const file = selectedFile ?? fileInputRef.current?.files?.[0];
    if (!file || !paymentData) return;
    if (file.size > MAX_FILE_SIZE_BYTES) {
      setUploadError(t("errors.fileTooBig"));
      return;
    }
    setUploading(true);
    setUploadError(null);
    try {
      await uploadPaymentProof(String(draftId), paymentData.payment_id, file);
      setUploadSuccess(true);
      setStatus("payment_under_review");
    } catch (err) {
      setUploadError(errorMessage(err, t("errors.upload")));
    } finally {
      setUploading(false);
    }
  };

  if (authLoading || (!isAuthenticated && !authLoading)) return null;

  const card = {
    background: "#ffffff",
    border: "1px solid #E2E8EE",
    borderRadius: 16,
    boxShadow: "0 2px 8px rgba(17,24,39,0.04)",
  };

  const sender = draft?.sender;
  const recipient = draft?.recipient;
  const statusStyle = STATUS_COLORS[status] ?? { bg: "#F1F5F9", color: "#475569" };

  return (
    <div style={{ minHeight: "100vh", background: "#FAFAFA", fontFamily: "Inter Variable, sans-serif" }}>

      {/* Header */}
      <header style={{ height: 64, background: "#ffffff", borderBottom: "1px solid #E2E8EE", padding: "0 24px", display: "flex", alignItems: "center", position: "sticky", top: 0, zIndex: 50 }}>
        <Link
          href="/"
          aria-label={t("homeAria")}
          style={{ display: "inline-flex", alignItems: "center", gap: 8, textDecoration: "none", font: "700 20px/1 'Space Grotesk Variable', 'Inter Variable', sans-serif", letterSpacing: "-0.02em", color: "#0E1826" }}
        >
          <svg width="30" height="27" viewBox="10 11 38 34" fill="none" aria-hidden="true" style={{ flexShrink: 0, display: "block" }}>
            <circle cx="17" cy="28" r="5" fill="#22C9E0" />
            <line x1="20" y1="25.5" x2="37" y2="17" stroke="#3E6E8A" strokeWidth="2.2" strokeLinecap="round" />
            <line x1="21" y1="28" x2="38" y2="28" stroke="#22C9E0" strokeWidth="2.4" strokeLinecap="round" />
            <line x1="20" y1="30.5" x2="37" y2="39" stroke="#3E6E8A" strokeWidth="2.2" strokeLinecap="round" />
            <circle cx="40" cy="16" r="3.4" fill="#3E6E8A" />
            <circle cx="41" cy="28" r="4.6" fill="#22C9E0" />
            <circle cx="40" cy="40" r="3.4" fill="#3E6E8A" />
          </svg>
          <span>n<span style={{ color: "#22C9E0" }}>o</span>vex</span>
        </Link>
      </header>

      {/* Upload success overlay */}
      {uploadSuccess && (
        <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.45)", zIndex: 100, display: "flex", alignItems: "center", justifyContent: "center", padding: "20px" }}>
          <div style={{ background: "#fff", borderRadius: 20, padding: "36px 32px", maxWidth: 420, width: "100%", textAlign: "center", boxShadow: "0 20px 60px rgba(0,0,0,0.15)" }}>
            <div style={{ width: 56, height: 56, borderRadius: "50%", background: "#F0FDF4", border: "2px solid #BBF7D0", display: "flex", alignItems: "center", justifyContent: "center", margin: "0 auto 20px" }}>
              <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="#16a34a" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                <polyline points="20 6 9 17 4 12" />
              </svg>
            </div>
            <div style={{ font: "700 18px/1.3 Inter Variable, sans-serif", color: "#0E1826", marginBottom: 12 }}>
              {t("uploaded.title")}
            </div>
            <p style={{ font: "400 14px/1.6 Inter Variable, sans-serif", color: "#5F6E7E", margin: "0 0 28px" }}>
              {t("uploaded.text")}
            </p>
            <button
              onClick={() => router.push("/dashboard/orders")}
              style={{ width: "100%", padding: "13px 0", borderRadius: 12, border: "none", background: "#0B2545", color: "#fff", font: "600 15px/1 Inter Variable, sans-serif", cursor: "pointer" }}
            >
              OK
            </button>
          </div>
        </div>
      )}

      <main style={{ maxWidth: 780, margin: "0 auto", padding: isMobile ? "24px 16px 80px" : "40px 24px 80px" }}>

        {/* Back + title */}
        <div style={{ marginBottom: 32 }}>
          <Link
            href="/dashboard/orders"
            style={{ display: "inline-flex", alignItems: "center", gap: 6, font: "500 13px/1 Inter Variable, sans-serif", color: "#5F6E7E", textDecoration: "none", marginBottom: 20 }}
            onMouseEnter={(e) => (e.currentTarget.style.color = "#0E1826")}
            onMouseLeave={(e) => (e.currentTarget.style.color = "#5F6E7E")}
          >
            <ArrowLeft size={14} />
            {t("back")}
          </Link>
          <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
            <h1 style={{ margin: 0, font: "700 28px/1.2 'Space Grotesk Variable', 'Inter Variable', sans-serif", color: "#0E1826", letterSpacing: "-0.01em" }}>
              {t("title")}
            </h1>
            {view === "payment" && status && (
              <span style={{ display: "inline-block", padding: "5px 14px", borderRadius: 999, font: "600 13px/1 Inter Variable, sans-serif", background: statusStyle.bg, color: statusStyle.color }}>
                {STATUS_LABEL_KEYS.has(status) ? t(`status.${status}`) : status}
              </span>
            )}
          </div>
          <p style={{ margin: "6px 0 0", font: "400 15px/1 Inter Variable, sans-serif", color: "#5F6E7E" }}>
            {view === "summary"
              ? t("summarySubtitle")
              : (paymentData?.order_reference ?? t("paymentSubtitle"))}
          </p>
        </div>

        {/* Stepper - step 4 (Оплата) active, 1-3 completed */}
        <Stepper current={3} />

        {isLoading ? (
          <div style={{ ...card, padding: 48, textAlign: "center", color: "#5F6E7E", font: "400 14px/1 Inter Variable, sans-serif" }}>
            {t("loading")}
          </div>
        ) : needsEmailVerify ? (
          <EmailVerificationNotice variant="card" onVerified={() => setReloadKey((k) => k + 1)} />
        ) : error && !draft ? (
          <div style={{ ...card, padding: 28 }}>
            <div style={{ background: "#FEF2F2", border: "1px solid #FECACA", borderRadius: 10, padding: "14px 16px", color: "#B91C1C", font: "400 14px/1.4 Inter Variable, sans-serif", marginBottom: 16 }}>
              {error}
            </div>
            <Link
              href="/"
              style={{ display: "inline-flex", alignItems: "center", gap: 6, padding: "10px 20px", borderRadius: 10, border: "1px solid #E2E8EE", background: "#ffffff", font: "600 14px/1 Inter Variable, sans-serif", color: "#374151", textDecoration: "none" }}
            >
              {t("newQuote")}
            </Link>
          </div>
        ) : view === "summary" && draft ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>

            {/* Route & carrier */}
            <div style={{ ...card, padding: isMobile ? "20px 16px" : "24px 28px" }}>
              <div style={{ font: "700 11px/1 Inter Variable, sans-serif", color: "#5F6E7E", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 16 }}>
                {t("routeAndTariff")}
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", flexWrap: "wrap", gap: 16 }}>
                <div>
                  <div style={{ font: "700 22px/1.2 Inter Variable, sans-serif", color: "#0E1826", marginBottom: 8 }}>
                    {cityLabel(draft.from_city_snapshot, locale)} → {cityLabel(draft.to_city_snapshot, locale)}
                  </div>
                  <div style={{ font: "400 13px/1.6 Inter Variable, sans-serif", color: "#5F6E7E" }}>
                    {draft.shipment_type_snapshot === "document" ? t("document") : t("parcel")} · {t("days", { min: draft.eta_days_min_snapshot, max: draft.eta_days_max_snapshot })}
                  </div>
                  <div style={{ font: "400 13px/1 Inter Variable, sans-serif", color: "#5F6E7E", marginTop: 4 }}>
                    {draft.carrier_name_snapshot} - {draft.tariff_name_snapshot}
                  </div>
                </div>
                <div style={{ textAlign: "right" }}>
                  <div style={{ font: "800 30px/1 'Space Grotesk Variable', 'Inter Variable', sans-serif", color: "#0E1826" }}>
                    {formatPrice(Number(draft.price_snapshot), draft.currency_snapshot)}
                  </div>
                  <div style={{ font: "400 12px/1 Inter Variable, sans-serif", color: "#5F6E7E", marginTop: 6 }}>
                    {t("deliveryCost")}
                  </div>
                </div>
              </div>
            </div>

            {/* Sender + Recipient */}
            <div style={{ display: "grid", gridTemplateColumns: isMobile ? "1fr" : "1fr 1fr", gap: 16 }}>
              <div style={{ ...card, padding: isMobile ? "20px 16px" : "24px 28px" }}>
                <div style={{ font: "700 11px/1 Inter Variable, sans-serif", color: "#5F6E7E", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 16 }}>
                  {t("sender")}
                </div>
                <InfoRow lbl={t("fields.fullName")} val={sender?.full_name} />
                <InfoRow lbl={t("fields.phone")} val={sender?.phone} />
                <InfoRow lbl="Email" val={sender?.email} />
                <InfoRow lbl={t("fields.company")} val={sender?.company_name} />
                <InfoRow lbl={t("fields.address")} val={[sender?.country, sender?.city, sender?.address_line1, sender?.address_line2].filter(Boolean).join(", ")} />
                <InfoRow lbl={t("fields.postalCode")} val={sender?.postal_code} />
                <InfoRow lbl={t("fields.comment")} val={sender?.comment} />
              </div>
              <div style={{ ...card, padding: isMobile ? "20px 16px" : "24px 28px" }}>
                <div style={{ font: "700 11px/1 Inter Variable, sans-serif", color: "#5F6E7E", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 16 }}>
                  {t("recipient")}
                </div>
                <InfoRow lbl={t("fields.fullName")} val={recipient?.full_name} />
                <InfoRow lbl={t("fields.phone")} val={recipient?.phone} />
                <InfoRow lbl="Email" val={recipient?.email} />
                <InfoRow lbl={t("fields.company")} val={recipient?.company_name} />
                <InfoRow lbl={t("fields.address")} val={[recipient?.country, recipient?.city, recipient?.address_line1, recipient?.address_line2].filter(Boolean).join(", ")} />
                <InfoRow lbl={t("fields.postalCode")} val={recipient?.postal_code} />
                <InfoRow lbl={t("fields.comment")} val={recipient?.comment} />
              </div>
            </div>

            {/* Packages */}
            <div style={{ ...card, padding: isMobile ? "20px 16px" : "24px 28px" }}>
              <div style={{ font: "700 11px/1 Inter Variable, sans-serif", color: "#5F6E7E", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 16 }}>
                {t("packages", { n: draft.packages.length })}
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {draft.packages.map((pkg, i) => (
                  <div
                    key={pkg.id}
                    style={{ display: "flex", justifyContent: "space-between", padding: "12px 16px", background: "#F8FAFC", borderRadius: 12, font: "400 14px/1 Inter Variable, sans-serif", flexWrap: "wrap", gap: 8 }}
                  >
                    <span style={{ fontWeight: 600, color: "#0E1826" }}>
                      {i + 1}. {pkg.description}
                    </span>
                    <span style={{ color: "#5F6E7E" }}>
                      {t("packageLine", { qty: pkg.quantity, weight: Number(pkg.weight_kg), w: Number(pkg.width_cm), h: Number(pkg.height_cm), d: Number(pkg.depth_cm) })}
                    </span>
                  </div>
                ))}
              </div>
            </div>

            {/* Payment CTA */}
            <div style={{ ...card, padding: isMobile ? "20px 16px" : "24px 28px" }}>
              <div style={{ font: "700 11px/1 Inter Variable, sans-serif", color: "#5F6E7E", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 16 }}>
                {t("method")}
              </div>
              <div style={{ padding: "14px 18px", background: "#F1F5F9", border: "1px solid #CFDCEA", borderRadius: 12, font: "400 13px/1.5 Inter Variable, sans-serif", color: "#1E40AF", marginBottom: 24 }}>
                {t.rich("methodText", { strong: (c) => <strong>{c}</strong> })}
              </div>
              {error && (
                <div style={{ padding: "12px 16px", background: "#FEF2F2", border: "1px solid #FECACA", borderRadius: 10, font: "400 13px/1.4 Inter Variable, sans-serif", color: "#B91C1C", marginBottom: 20 }}>
                  {error}
                </div>
              )}
              <div style={{ display: "flex", flexDirection: isMobile ? "column" : "row", justifyContent: "space-between", alignItems: isMobile ? "stretch" : "center", gap: 16 }}>
                <div>
                  <div style={{ font: "400 13px/1 Inter Variable, sans-serif", color: "#5F6E7E", marginBottom: 6 }}>{t("total")}</div>
                  <div style={{ font: "800 28px/1 'Space Grotesk Variable', 'Inter Variable', sans-serif", color: "#0E1826" }}>
                    {formatPrice(Number(draft.price_snapshot), draft.currency_snapshot)}
                  </div>
                </div>
                <button
                  onClick={() => void handlePay()}
                  disabled={isPaying}
                  style={{
                    background: isPaying ? "#94A6C0" : "#0B2545",
                    color: "#fff",
                    border: "none",
                    borderRadius: 12,
                    padding: "14px 32px",
                    font: "600 15px/1 Inter Variable, sans-serif",
                    cursor: isPaying ? "not-allowed" : "pointer",
                    fontFamily: "inherit",
                    width: isMobile ? "100%" : "auto",
                    minWidth: isMobile ? "auto" : 220,
                    transition: "background 0.15s",
                  }}
                  onMouseEnter={(e) => { if (!isPaying) e.currentTarget.style.background = "#0E2E5C"; }}
                  onMouseLeave={(e) => { if (!isPaying) e.currentTarget.style.background = "#0B2545"; }}
                >
                  {isPaying ? t("processing") : t("pay", { amount: formatPrice(Number(draft.price_snapshot), draft.currency_snapshot) })}
                </button>
              </div>
              {contract?.contract && (
                <ContractOption
                  number={contract.contract.contract_number}
                  busy={isPayingContract}
                  disabled={isPaying}
                  onClick={() => void handleContractPay()}
                />
              )}
            </div>

          </div>
        ) : view === "payment" && paymentData ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>

            {/* Bank details */}
            <div style={{ ...card, padding: isMobile ? "20px 16px" : "24px 28px" }}>
              <div style={{ font: "700 11px/1 Inter Variable, sans-serif", color: "#5F6E7E", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 20 }}>
                {t("requisites")}
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 0 }}>
                <ReqRow label={t("bank.recipient")} value={paymentData.bank_details.recipient_name} />
                <ReqRow label={t("bank.bank")} value={paymentData.bank_details.bank_name} />
                <ReqRow label={t("bank.bik")} value={paymentData.bank_details.bik ?? ""} copy />
                <ReqRow label="IBAN" value={paymentData.bank_details.iban} copy />
                <ReqRow label={t("bank.bin")} value={paymentData.bank_details.bin} />
                <ReqRow label={t("bank.kbe")} value={paymentData.bank_details.kbe ?? ""} />
                <ReqRow label={t("bank.knp")} value={paymentData.bank_details.knp} />
                <ReqRow label={t("bank.purpose")} value={paymentData.bank_details.purpose} copy />
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 16, paddingTop: 16, borderTop: "1px solid #F1F5F9" }}>
                <span style={{ font: "400 13px/1 Inter Variable, sans-serif", color: "#5F6E7E" }}>{t("total")}</span>
                <span style={{ font: "800 24px/1 'Space Grotesk Variable', 'Inter Variable', sans-serif", color: "#0E1826" }}>
                  {paymentData.bank_details.amount} {paymentData.bank_details.currency}
                </span>
              </div>
            </div>

            {/* Upload proof */}
            {status !== "paid" && status !== "dispatch_queued" && (
              <div style={{ ...card, padding: isMobile ? "20px 16px" : "24px 28px" }}>
                <div style={{ font: "700 11px/1 Inter Variable, sans-serif", color: "#5F6E7E", textTransform: "uppercase", letterSpacing: "0.06em", marginBottom: 20 }}>
                  {t("proof.title")}
                </div>
                <ol style={{ font: "400 13px/1.8 Inter Variable, sans-serif", color: "#5F6E7E", paddingLeft: 18, margin: "0 0 16px" }}>
                  <li>{t("proof.step1")}</li>
                  <li>{t("proof.step2")}</li>
                  <li>{t("proof.step3")}</li>
                  <li>{t("proof.step4")}</li>
                </ol>
                <p style={{ font: "400 12px/1 Inter Variable, sans-serif", color: "#9CA3AF", marginBottom: 16 }}>
                  {t("proof.accepted")}
                </p>
                <form onSubmit={(e) => void handleUpload(e)} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                  {/* Hidden native input - controlled via the styled label below. */}
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept="image/jpeg,image/png,application/pdf"
                    required
                    style={{ display: "none" }}
                    onChange={(e) => {
                      const f = e.target.files?.[0] ?? null;
                      if (f && f.size > MAX_FILE_SIZE_BYTES) {
                        setUploadError(t("errors.fileTooBig"));
                        setSelectedFile(null);
                        if (fileInputRef.current) fileInputRef.current.value = "";
                        return;
                      }
                      setSelectedFile(f);
                      setUploadError(null);
                    }}
                  />
                  {!selectedFile ? (
                    <label
                      htmlFor="__none"
                      onClick={() => fileInputRef.current?.click()}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        gap: 10,
                        padding: "18px 16px",
                        border: "2px dashed #CBD5E1",
                        borderRadius: 12,
                        background: "#F8FAFC",
                        cursor: "pointer",
                        color: "#475569",
                        font: "500 14px/1.2 Inter Variable, sans-serif",
                        transition: "background 0.15s, border-color 0.15s",
                      }}
                      onMouseEnter={(e) => { e.currentTarget.style.background = "#F1F5F9"; e.currentTarget.style.borderColor = "#94A3B8"; }}
                      onMouseLeave={(e) => { e.currentTarget.style.background = "#F8FAFC"; e.currentTarget.style.borderColor = "#CBD5E1"; }}
                    >
                      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                        <polyline points="17 8 12 3 7 8" />
                        <line x1="12" y1="3" x2="12" y2="15" />
                      </svg>
                      {t("proof.choose")}
                    </label>
                  ) : (
                    <div style={{
                      display: "flex", alignItems: "center", gap: 10,
                      padding: "12px 14px",
                      border: "1px solid #BBF7D0",
                      background: "#F0FDF4",
                      borderRadius: 12,
                    }}>
                      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#16a34a" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0 }}>
                        <polyline points="20 6 9 17 4 12" />
                      </svg>
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ font: "600 13px/1.3 Inter Variable, sans-serif", color: "#166534", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {selectedFile.name}
                        </div>
                        <div style={{ font: "400 11px/1.3 Inter Variable, sans-serif", color: "#4B5563", marginTop: 2 }}>
                          {t("proof.ready", { kb: (selectedFile.size / 1024).toFixed(0) })}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedFile(null);
                          if (fileInputRef.current) fileInputRef.current.value = "";
                        }}
                        style={{
                          background: "transparent", border: "none", color: "#64748b",
                          cursor: "pointer", padding: 4, fontFamily: "inherit",
                          font: "500 12px/1 Inter Variable, sans-serif",
                          flexShrink: 0,
                        }}
                      >
                        {t("proof.replace")}
                      </button>
                    </div>
                  )}
                  {uploadError && (
                    <div style={{ padding: "10px 14px", background: "#FEF2F2", border: "1px solid #FECACA", borderRadius: 10, font: "400 13px/1.4 Inter Variable, sans-serif", color: "#B91C1C" }}>
                      {uploadError}
                    </div>
                  )}
                  <button
                    type="submit"
                    disabled={uploading || !selectedFile}
                    style={{
                      background: uploading ? "#94A6C0" : !selectedFile ? "#E2E8EE" : "#0B2545",
                      color: !selectedFile && !uploading ? "#9CA3AF" : "#fff",
                      padding: "13px 24px",
                      border: "none",
                      borderRadius: 12,
                      font: "600 15px/1 Inter Variable, sans-serif",
                      cursor: (uploading || !selectedFile) ? "not-allowed" : "pointer",
                      fontFamily: "inherit",
                      transition: "background 0.15s",
                      marginTop: 4,
                    }}
                    onMouseEnter={(e) => { if (!uploading && selectedFile) e.currentTarget.style.background = "#0E2E5C"; }}
                    onMouseLeave={(e) => { if (!uploading && selectedFile) e.currentTarget.style.background = "#0B2545"; }}
                  >
                    {uploading ? t("proof.uploading") : t("proof.submit")}
                  </button>
                </form>
              </div>
            )}

            {/* Начал оплату переводом, но есть договор — можно оформить по нему,
                пока чек не загружен (после загрузки его уже проверяет оператор). */}
            {contract?.contract && !uploadSuccess && (status === "awaiting_payment" || status === "payment_rejected") && (
              <div style={{ ...card, padding: isMobile ? "20px 16px" : "24px 28px" }}>
                {error && (
                  <div style={{ padding: "12px 16px", background: "#FEF2F2", border: "1px solid #FECACA", borderRadius: 10, font: "400 13px/1.4 Inter Variable, sans-serif", color: "#B91C1C", marginBottom: 4 }}>
                    {error}
                  </div>
                )}
                <ContractOption
                  number={contract.contract.contract_number}
                  busy={isPayingContract}
                  disabled={uploading}
                  onClick={() => void handleContractPay()}
                  separated={false}
                />
              </div>
            )}

          </div>
        ) : null}
      </main>
    </div>
  );
}

export default function CheckoutPage() {
  return <Suspense><CheckoutPageInner /></Suspense>;
}
