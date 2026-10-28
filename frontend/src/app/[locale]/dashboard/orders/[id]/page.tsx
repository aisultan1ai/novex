"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";

import { useAuth } from "@/components/providers/auth-provider";
import { useIsMobile } from "@/hooks/use-is-mobile";
import {
  ApiError,
  CANCELLABLE_STATUSES,
  UNPAID_CANCELLABLE_STATUSES,
  RESCHEDULE_PICKUP_STATUSES,
  cancelOrder,
  deleteOrderDraft,
  downloadOrderLabel,
  getOrderDraft,
  reschedulePickup,
} from "@/lib/api/orders";
import { cityLabel } from "@/lib/cities";
import { orderStatusColors, useOrderStatusLabel } from "@/lib/status-labels";
import type { OrderDraftResponse } from "@/types/order";
import { Link, useRouter } from "@/i18n/navigation";
import { intlLocale } from "@/i18n/runtime";

const CHECKOUT_STATUSES = new Set(["shipment_details_completed", "ready_for_checkout"]);
const PAYMENT_PENDING_STATUSES = new Set(["awaiting_payment", "payment_rejected"]);
const TRACKABLE_STATUSES = new Set(["paid", "sent_to_carrier", "picked_up", "out_for_delivery", "in_transit", "arrived", "delivery_failed", "customs_hold", "delivered"]);
// Label can be downloaded from the point the shipment is registered with the carrier,
// even before tracking events exist (covers manual/queued dispatch states).
const LABEL_STATUSES = new Set([
  "paid", "dispatch_queued", "dispatch_failed", "pending_manual", "pending_manual_dispatch",
  "sent_to_carrier", "picked_up", "in_transit", "out_for_delivery",
  "arrived", "delivery_failed", "customs_hold", "delivered",
]);

function parseUTC(iso: string): Date {
  return new Date(/[Z+]/.test(iso) ? iso : iso + "Z");
}

function formatDate(iso: string): string {
  return parseUTC(iso).toLocaleDateString(intlLocale(), { day: "2-digit", month: "long", year: "numeric" });
}

function formatPrice(price: number, currency: string): string {
  return `${new Intl.NumberFormat(intlLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(price)} ${currency}`;
}

function StatusBadge({ status }: { status: string }) {
  const colors = orderStatusColors(status);
  const orderStatusLabel = useOrderStatusLabel();
  return (
    <span style={{ display: "inline-block", padding: "5px 14px", borderRadius: 999, fontSize: 13, fontWeight: 600, background: colors.bg, color: colors.color }}>
      {orderStatusLabel(status)}
    </span>
  );
}

function IconArrowLeft() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="15 18 9 12 15 6" />
    </svg>
  );
}

const card = { background: "#ffffff", border: "1px solid #E2E8EE", borderRadius: 16, padding: "20px 24px" };

export default function OrderDetailPage() {
  const t = useTranslations("dashboard.order");
  const locale = useLocale();
  const { isAuthenticated, isLoading: authLoading } = useAuth();
  const isMobile = useIsMobile();
  const router = useRouter();
  const params = useParams();
  const draftId = Number(params.id);

  const [order, setOrder] = useState<OrderDraftResponse | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [isDownloading, setIsDownloading] = useState(false);
  const [pendingDelete, setPendingDelete] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [copied, setCopied] = useState(false);
  const [showCancelModal, setShowCancelModal] = useState(false);
  const [cancelReason, setCancelReason] = useState("");
  const [isCancelling, setIsCancelling] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);
  // Non-blocking success/info banner - используем для сообщения о создании
  // заявки на отмену (не error, но заказ ещё не cancelled).
  const [info, setInfo] = useState<string | null>(null);
  const undoTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // ── Reschedule pickup modal state ──────────────────────────────────────
  // We show this only for orders whose carrier is CSE and whose status is
  // in RESCHEDULE_PICKUP_STATUSES (i.e., waybill exists but courier hasn't
  // taken the parcel yet). Beyond that a reschedule is impossible without
  // manual carrier support.
  const [showReschedModal, setShowReschedModal] = useState(false);
  const [reschedDate, setReschedDate] = useState("");
  const [reschedSlot, setReschedSlot] = useState("");
  const [isRescheduling, setIsRescheduling] = useState(false);
  const [reschedError, setReschedError] = useState<string | null>(null);

  useEffect(() => {
    if (!authLoading && !isAuthenticated) router.push("/login");
  }, [isAuthenticated, authLoading, router]);

  useEffect(() => {
    if (!isAuthenticated || !draftId) return;
    getOrderDraft(draftId)
      .then(setOrder)
      .catch((e: unknown) => setError(e instanceof ApiError ? e.detail : t("errors.load")))
      .finally(() => setIsLoading(false));
  }, [isAuthenticated, draftId]);

  useEffect(() => {
    return () => { if (undoTimerRef.current) clearTimeout(undoTimerRef.current); };
  }, []);

  const commitDelete = useCallback(async () => {
    setIsDeleting(true);
    try {
      await deleteOrderDraft(draftId);
      router.push("/dashboard/orders");
    } catch {
      setPendingDelete(false);
      setIsDeleting(false);
      setError(t("errors.delete"));
    }
  }, [draftId, router]);

  function handleDelete() {
    setPendingDelete(true);
    if (undoTimerRef.current) clearTimeout(undoTimerRef.current);
    undoTimerRef.current = setTimeout(() => void commitDelete(), 5000);
  }

  function handleUndoDelete() {
    if (undoTimerRef.current) clearTimeout(undoTimerRef.current);
    setPendingDelete(false);
  }

  async function handleDownloadLabel() {
    setIsDownloading(true);
    setError(null);
    try {
      const blob = await downloadOrderLabel(draftId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `waybill_${draftId}.pdf`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : t("errors.label"));
    } finally {
      setIsDownloading(false);
    }
  }

  async function handleConfirmCancel() {
    const trimmed = cancelReason.trim();
    if (trimmed.length < 3) {
      setCancelError(t("errors.reasonShort"));
      return;
    }
    setIsCancelling(true);
    setCancelError(null);
    try {
      // Backend возвращает два исхода:
      //   • "cancelled" - заказ уже cancelled (CSE/Exline подтвердил через API)
      //   • "requested" - создали заявку, ждём подтверждения перевозчика
      // В обоих случаях в `order` возвращается свежее состояние заказа
      // (включая последнюю заявку), просто применяем его к state.
      const resp = await cancelOrder(draftId, trimmed);
      setOrder(resp.order);
      setShowCancelModal(false);
      setCancelReason("");
    } catch (err) {
      setCancelError(err instanceof ApiError ? err.detail : t("errors.cancel"));
    } finally {
      setIsCancelling(false);
    }
  }

  function openReschedule() {
    setReschedDate(order?.pickup_date ?? "");
    setReschedSlot(order?.pickup_time_slot ?? "");
    setReschedError(null);
    setShowReschedModal(true);
  }

  async function handleConfirmReschedule() {
    if (!reschedDate) {
      setReschedError(t("errors.reschedDate"));
      return;
    }
    if (!reschedSlot.trim()) {
      setReschedError(t("errors.reschedSlot"));
      return;
    }
    setIsRescheduling(true);
    setReschedError(null);
    try {
      const resp = await reschedulePickup(draftId, {
        pickup_date: reschedDate,
        pickup_time_slot: reschedSlot.trim(),
      });
      setOrder(resp.order);
      setShowReschedModal(false);
      setInfo(
        resp.outcome === "rescheduled"
          ? t("reschedDone")
          : t("reschedQueued"),
      );
    } catch (err) {
      setReschedError(err instanceof ApiError ? err.detail : t("errors.resched"));
    } finally {
      setIsRescheduling(false);
    }
  }

  if (authLoading || (!isAuthenticated && !authLoading)) return null;

  return (
    <>
      <div style={{ marginBottom: 24 }}>
        <Link href="/dashboard/orders" style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 14, color: "#64748b", textDecoration: "none", fontWeight: 500 }}>
          <IconArrowLeft /> {t("back")}
        </Link>
      </div>

      {pendingDelete && (
        <div style={{ marginBottom: 20, padding: "12px 20px", background: "#163558", borderRadius: 12, fontSize: 14, color: "#f1f5f9", display: "flex", alignItems: "center", gap: 12 }}>
          <span style={{ flex: 1 }}>{t("deleting", { id: draftId })}</span>
          <button onClick={handleUndoDelete} style={{ padding: "6px 14px", borderRadius: 8, border: "1px solid #475569", background: "transparent", color: "#f1f5f9", fontSize: 13, fontWeight: 600, cursor: "pointer", fontFamily: "inherit" }}>
            {t("undo")}
          </button>
        </div>
      )}

      {error && (
        <div style={{ marginBottom: 20, background: "#fef2f2", border: "1px solid #fecaca", borderRadius: 12, padding: "14px 20px", color: "#b91c1c", fontSize: 14 }}>
          {error}
        </div>
      )}

      {info && (
        <div style={{ marginBottom: 20, background: "#F1F5F9", border: "1px solid #CFDCEA", borderRadius: 12, padding: "14px 20px", color: "#1e40af", fontSize: 14, display: "flex", justifyContent: "space-between", gap: 12, alignItems: "flex-start" }}>
          <span style={{ flex: 1 }}>{info}</span>
          <button
            onClick={() => setInfo(null)}
            style={{ background: "transparent", border: "none", cursor: "pointer", color: "#1e40af", fontSize: 18, lineHeight: 1, padding: 0, fontFamily: "inherit" }}
            aria-label={t("hide")}
          >×</button>
        </div>
      )}

      {isLoading ? (
        <>
          <style>{`@keyframes skeleton-pulse { 0%,100%{opacity:1} 50%{opacity:.4} }`}</style>
          <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
            {[120, 100, 180, 120].map((h, i) => (
              <div key={i} style={{ height: h, borderRadius: 16, background: "#E2E8EE", animation: "skeleton-pulse 1.5s ease infinite", animationDelay: `${i * 0.15}s` }} />
            ))}
          </div>
        </>
      ) : order ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
          {/* Header */}
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", flexWrap: "wrap", gap: 16 }}>
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 6 }}>
                <h1 style={{ margin: 0, fontSize: isMobile ? 20 : 28, fontWeight: 800, color: "#0E1826" }}>{t("title", { id: order.draft_id })}</h1>
                <StatusBadge status={order.status} />
              </div>
              <div style={{ fontSize: 13, color: "#94a3b8" }}>{t("created", { date: formatDate(order.created_at) })}</div>
            </div>

            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {CHECKOUT_STATUSES.has(order.status) && (
                <Link href={`/checkout?draftId=${order.draft_id}`} style={{ padding: "10px 20px", borderRadius: 10, background: "#0B2545", color: "#fff", fontSize: 14, fontWeight: 600, textDecoration: "none" }}>
                  {t("pay")}
                </Link>
              )}
              {PAYMENT_PENDING_STATUSES.has(order.status) && (
                <Link href={`/checkout?draftId=${order.draft_id}`} style={{ padding: "10px 20px", borderRadius: 10, background: "#0B2545", color: "#fff", fontSize: 14, fontWeight: 600, textDecoration: "none" }}>
                  {t("pay")}
                </Link>
              )}
              {TRACKABLE_STATUSES.has(order.status) && (
                <Link href={`/dashboard/orders/${order.draft_id}/tracking`} style={{ padding: "10px 20px", borderRadius: 10, background: "#ede9fe", color: "#5b21b6", fontSize: 14, fontWeight: 600, textDecoration: "none" }}>
                  {t("track")}
                </Link>
              )}
              {LABEL_STATUSES.has(order.status) && (
                <button
                  onClick={() => void handleDownloadLabel()}
                  disabled={isDownloading}
                  style={{ padding: "10px 20px", borderRadius: 10, border: "1px solid #E2E8EE", background: "#fff", color: "#0E1826", fontSize: 14, fontWeight: 600, cursor: isDownloading ? "not-allowed" : "pointer", opacity: isDownloading ? 0.6 : 1, fontFamily: "inherit" }}
                >
                  {isDownloading ? t("downloading") : t("downloadLabel")}
                </button>
              )}
              {order.status === "draft" && !pendingDelete && (
                <button
                  onClick={handleDelete}
                  disabled={isDeleting}
                  style={{ padding: "10px 20px", borderRadius: 10, border: "1px solid #fecaca", background: "#fff", color: "#ef4444", fontSize: 14, fontWeight: 600, cursor: isDeleting ? "not-allowed" : "pointer", opacity: isDeleting ? 0.5 : 1, fontFamily: "inherit" }}
                >
                  {t("deleteDraft")}
                </button>
              )}
              {order.carrier_code_snapshot?.toLowerCase() === "cse" &&
                RESCHEDULE_PICKUP_STATUSES.includes(order.status) && (
                <button
                  onClick={openReschedule}
                  style={{ padding: "10px 20px", borderRadius: 10, border: "1px solid #E2E8EE", background: "#fff", color: "#0E1826", fontSize: 14, fontWeight: 600, cursor: "pointer", fontFamily: "inherit" }}
                >
                  {t("reschedule")}
                </button>
              )}
              {(CANCELLABLE_STATUSES.includes(order.status) || UNPAID_CANCELLABLE_STATUSES.includes(order.status)) && (
                <button
                  onClick={() => { setCancelError(null); setShowCancelModal(true); }}
                  // Блокируем повторное нажатие, если заявка уже ожидает решения -
                  // сервер вернёт 409, но лучше не давать пользователю кликать.
                  disabled={order.cancellation_request?.status === "pending"}
                  title={order.cancellation_request?.status === "pending"
                    ? t("cancelAlreadySent")
                    : undefined}
                  style={{ padding: "10px 20px", borderRadius: 10, border: "1px solid #fecaca", background: "#fff", color: "#ef4444", fontSize: 14, fontWeight: 600, cursor: order.cancellation_request?.status === "pending" ? "not-allowed" : "pointer", opacity: order.cancellation_request?.status === "pending" ? 0.5 : 1, fontFamily: "inherit" }}
                >
                  {UNPAID_CANCELLABLE_STATUSES.includes(order.status) ? t("cancelOrder") : t("cancelRequest")}
                </button>
              )}
            </div>
          </div>

          {/* Cancellation request block - виден и в pending, и в rejected.
              approved/api_cancelled почти всегда означают order.status === 'cancelled',
              поэтому там UI пользователя уже покажет обычную «Отменён» вывеску. */}
          {order.cancellation_request && (
            <div style={{
              ...card,
              borderColor: order.cancellation_request.status === "pending"
                ? "#fde68a"
                : order.cancellation_request.status === "rejected"
                  ? "#fecaca"
                  : "#E2E8EE",
              background: order.cancellation_request.status === "pending"
                ? "#fffbeb"
                : order.cancellation_request.status === "rejected"
                  ? "#fef2f2"
                  : "#fff",
            }}>
              <div style={{ fontSize: 11, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 8, color: order.cancellation_request.status === "pending" ? "#92400e" : order.cancellation_request.status === "rejected" ? "#991b1b" : "#64748b" }}>
                {order.cancellation_request.status === "pending" && t("cancelState.pending")}
                {order.cancellation_request.status === "rejected" && t("cancelState.rejected")}
                {(order.cancellation_request.status === "approved" || order.cancellation_request.status === "api_cancelled") && t("cancelState.approved")}
              </div>
              <div style={{ fontSize: 13, color: "#334155", marginBottom: order.cancellation_request.carrier_response ? 10 : 0 }}>
                <b>{t("reason")}</b> {order.cancellation_request.reason}
              </div>
              {order.cancellation_request.carrier_response && (
                <div style={{ fontSize: 13, color: "#334155", borderTop: "1px solid #f3f4f6", paddingTop: 10 }}>
                  <b>{t("carrierResponse")}</b> {order.cancellation_request.carrier_response}
                </div>
              )}
              <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 8 }}>
                {t("cancelSent", { date: formatDate(order.cancellation_request.created_at) })}
                {order.cancellation_request.resolved_at && ` · ${t("cancelResolved", { date: formatDate(order.cancellation_request.resolved_at) })}`}
              </div>
            </div>
          )}

          {/* Tracking number */}
          {order.tracking_number && (
            <div style={{ ...card, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
              <div>
                <div style={{ fontSize: 11, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 6 }}>{t("trackingNumber")}</div>
                <div style={{ fontSize: 16, fontWeight: 700, color: "#0E1826", fontFamily: "monospace", letterSpacing: "0.05em" }}>{order.tracking_number}</div>
              </div>
              <button
                onClick={() => {
                  void navigator.clipboard.writeText(order.tracking_number!);
                  setCopied(true);
                  setTimeout(() => setCopied(false), 2000);
                }}
                style={{ display: "flex", alignItems: "center", gap: 6, padding: "8px 16px", borderRadius: 8, border: "1px solid #E2E8EE", background: copied ? "#f0fdf4" : "#fff", color: copied ? "#16a34a" : "#374151", fontSize: 13, fontWeight: 600, cursor: "pointer", fontFamily: "inherit", transition: "all 0.15s", whiteSpace: "nowrap" }}
              >
                {copied ? (
                  <>
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><polyline points="20 6 9 17 4 12"/></svg>
                    {t("copied")}
                  </>
                ) : (
                  <>
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
                    {t("copy")}
                  </>
                )}
              </button>
            </div>
          )}

          {/* Route + carrier */}
          <div style={{ ...card }}>
            <div style={{ fontSize: 11, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 14 }}>{t("routeAndTariff")}</div>
            <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 18 }}>
              <span style={{ fontSize: 22, fontWeight: 800, color: "#0E1826" }}>{cityLabel(order.from_city_snapshot, locale)}</span>
              <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <line x1="5" y1="12" x2="19" y2="12" /><polyline points="12 5 19 12 12 19" />
              </svg>
              <span style={{ fontSize: 22, fontWeight: 800, color: "#0E1826" }}>{cityLabel(order.to_city_snapshot, locale)}</span>
            </div>
            <div style={{ display: "flex", gap: 32, flexWrap: "wrap" }}>
              <div>
                <div style={{ fontSize: 11, color: "#94a3b8", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 4 }}>{t("carrier")}</div>
                <div style={{ fontSize: 14, fontWeight: 600, color: "#0E1826" }}>{order.carrier_name_snapshot}</div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: "#94a3b8", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 4 }}>{t("tariff")}</div>
                <div style={{ fontSize: 14, fontWeight: 600, color: "#0E1826" }}>{order.tariff_name_snapshot}</div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: "#94a3b8", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 4 }}>{t("eta")}</div>
                <div style={{ fontSize: 14, fontWeight: 600, color: "#0E1826" }}>{t("days", { min: order.eta_days_min_snapshot, max: order.eta_days_max_snapshot })}</div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: "#94a3b8", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 4 }}>{t("price")}</div>
                <div style={{ fontSize: 20, fontWeight: 800, color: "#0E1826" }}>{formatPrice(order.price_snapshot, order.currency_snapshot)}</div>
              </div>
            </div>
          </div>

          {/* Pickup schedule (только для CSE-заказов с указанной датой забора).
              До picked_up блок редактируем через кнопку «Перенести забор» выше;
              после — только просмотр. */}
          {order.carrier_code_snapshot?.toLowerCase() === "cse" && order.pickup_date && (
            <div style={{ ...card }}>
              <div style={{ fontSize: 11, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 14 }}>{t("pickup")}</div>
              <div style={{ display: "flex", gap: 32, flexWrap: "wrap", alignItems: "flex-start" }}>
                <div>
                  <div style={{ fontSize: 11, color: "#94a3b8", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 4 }}>{t("date")}</div>
                  <div style={{ fontSize: 15, fontWeight: 700, color: "#0E1826" }}>{formatDate(order.pickup_date)}</div>
                </div>
                {order.pickup_time_slot && (
                  <div>
                    <div style={{ fontSize: 11, color: "#94a3b8", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 4 }}>{t("time")}</div>
                    <div style={{ fontSize: 15, fontWeight: 700, color: "#0E1826" }}>{order.pickup_time_slot}</div>
                  </div>
                )}
                {order.pickup_contact_person && (
                  <div>
                    <div style={{ fontSize: 11, color: "#94a3b8", fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 4 }}>{t("contact")}</div>
                    <div style={{ fontSize: 14, fontWeight: 600, color: "#0E1826" }}>{order.pickup_contact_person}</div>
                    {order.pickup_contact_phone && (
                      <div style={{ fontSize: 13, color: "#64748b" }}>{order.pickup_contact_phone}</div>
                    )}
                  </div>
                )}
              </div>
              {RESCHEDULE_PICKUP_STATUSES.includes(order.status) && (
                <div style={{ marginTop: 14, fontSize: 12, color: "#64748b" }}>
                  {t("pickupHint")}
                </div>
              )}
            </div>
          )}

          {/* Sender + Recipient */}
          {(order.sender ?? order.recipient) && (
            <div style={{ display: "grid", gridTemplateColumns: isMobile ? "1fr" : "1fr 1fr", gap: 16 }}>
              {order.sender && (
                <div style={{ ...card }}>
                  <div style={{ fontSize: 11, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 12 }}>{t("sender")}</div>
                  <div style={{ fontSize: 15, fontWeight: 700, color: "#0E1826", marginBottom: 4 }}>{order.sender.full_name}</div>
                  {order.sender.company_name && <div style={{ fontSize: 13, color: "#64748b", marginBottom: 2 }}>{order.sender.company_name}</div>}
                  <div style={{ fontSize: 13, color: "#64748b", marginBottom: 2 }}>{order.sender.phone}</div>
                  {order.sender.email && <div style={{ fontSize: 13, color: "#64748b", marginBottom: 8 }}>{order.sender.email}</div>}
                  <div style={{ borderTop: "1px solid #f1f5f9", paddingTop: 10, marginTop: 8 }}>
                    <div style={{ fontSize: 13, fontWeight: 500, color: "#475569" }}>{order.sender.city}, {order.sender.country}</div>
                    <div style={{ fontSize: 13, color: "#94a3b8", marginTop: 2 }}>{order.sender.address_line1}</div>
                    {order.sender.address_line2 && <div style={{ fontSize: 13, color: "#94a3b8" }}>{order.sender.address_line2}</div>}
                    {order.sender.postal_code && <div style={{ fontSize: 13, color: "#94a3b8" }}>{order.sender.postal_code}</div>}
                    {order.sender.comment && <div style={{ fontSize: 12, color: "#94a3b8", fontStyle: "italic", marginTop: 4 }}>{order.sender.comment}</div>}
                  </div>
                </div>
              )}
              {order.recipient && (
                <div style={{ ...card }}>
                  <div style={{ fontSize: 11, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 12 }}>{t("recipient")}</div>
                  <div style={{ fontSize: 15, fontWeight: 700, color: "#0E1826", marginBottom: 4 }}>{order.recipient.full_name}</div>
                  {order.recipient.company_name && <div style={{ fontSize: 13, color: "#64748b", marginBottom: 2 }}>{order.recipient.company_name}</div>}
                  <div style={{ fontSize: 13, color: "#64748b", marginBottom: 2 }}>{order.recipient.phone}</div>
                  {order.recipient.email && <div style={{ fontSize: 13, color: "#64748b", marginBottom: 8 }}>{order.recipient.email}</div>}
                  <div style={{ borderTop: "1px solid #f1f5f9", paddingTop: 10, marginTop: 8 }}>
                    <div style={{ fontSize: 13, fontWeight: 500, color: "#475569" }}>{order.recipient.city}, {order.recipient.country}</div>
                    <div style={{ fontSize: 13, color: "#94a3b8", marginTop: 2 }}>{order.recipient.address_line1}</div>
                    {order.recipient.address_line2 && <div style={{ fontSize: 13, color: "#94a3b8" }}>{order.recipient.address_line2}</div>}
                    {order.recipient.postal_code && <div style={{ fontSize: 13, color: "#94a3b8" }}>{order.recipient.postal_code}</div>}
                    {order.recipient.comment && <div style={{ fontSize: 12, color: "#94a3b8", fontStyle: "italic", marginTop: 4 }}>{order.recipient.comment}</div>}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Packages */}
          {order.packages.length > 0 && (
            <div style={{ ...card }}>
              <div style={{ fontSize: 11, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 12 }}>
                {t("packages", { n: order.packages.length })}
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {order.packages.map((pkg) => (
                  <div key={pkg.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "12px 16px", background: "#f8fafc", borderRadius: 12 }}>
                    <div>
                      <div style={{ fontSize: 14, fontWeight: 600, color: "#0E1826", marginBottom: 2 }}>{pkg.description}</div>
                      <div style={{ fontSize: 12, color: "#94a3b8" }}>
                        {t("packageLine", { qty: pkg.quantity, weight: pkg.weight_kg, w: pkg.width_cm, h: pkg.height_cm, d: pkg.depth_cm })}
                      </div>
                    </div>
                    {pkg.declared_value != null && (
                      <div style={{ fontSize: 13, color: "#64748b", fontWeight: 500 }}>
                        {formatPrice(pkg.declared_value, pkg.declared_value_currency ?? "")}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Additional services */}
          {(order.call_before_delivery || order.insurance || order.fragile) && (
            <div style={{ ...card }}>
              <div style={{ fontSize: 11, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.05em", marginBottom: 12 }}>{t("extras")}</div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                {order.call_before_delivery && (
                  <span style={{ fontSize: 13, fontWeight: 600, background: "#E6EEF7", color: "#1e40af", borderRadius: 999, padding: "5px 14px" }}>{t("extraCall")}</span>
                )}
                {order.insurance && (
                  <span style={{ fontSize: 13, fontWeight: 600, background: "#E6EEF7", color: "#1e40af", borderRadius: 999, padding: "5px 14px" }}>{t("extraInsurance")}</span>
                )}
                {order.fragile && (
                  <span style={{ fontSize: 13, fontWeight: 600, background: "#fef3c7", color: "#92400e", borderRadius: 999, padding: "5px 14px" }}>{t("extraFragile")}</span>
                )}
              </div>
            </div>
          )}
        </div>
      ) : null}

      {showCancelModal && order && (
        <div
          onClick={() => { if (!isCancelling) setShowCancelModal(false); }}
          style={{ position: "fixed", inset: 0, background: "rgba(15,23,42,0.55)", display: "flex", alignItems: "center", justifyContent: "center", padding: 20, zIndex: 100 }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{ background: "#fff", borderRadius: 16, width: "100%", maxWidth: 480, padding: "24px 28px", boxShadow: "0 20px 40px rgba(15,23,42,0.25)" }}
          >
            <h2 style={{ margin: "0 0 8px", fontSize: 20, fontWeight: 800, color: "#0E1826" }}>
              {t("cancelModal.title", { id: order.draft_id })}
            </h2>
            {UNPAID_CANCELLABLE_STATUSES.includes(order.status) ? (
              <p style={{ margin: "0 0 16px", fontSize: 13, color: "#64748b", lineHeight: 1.5 }}>
                {t("cancelModal.unpaid")}
              </p>
            ) : order.status !== "sent_to_carrier" && (
              <p style={{ margin: "0 0 16px", fontSize: 13, color: "#64748b", lineHeight: 1.5 }}>
                {t("cancelModal.paid")}
              </p>
            )}
            {(order.group_pickup_order_ids?.length ?? 0) > 0 && (
              <div role="alert" style={{ margin: "0 0 16px", padding: "10px 14px", background: "#FFFBEB", border: "1px solid #FDE68A", borderRadius: 10, fontSize: 13, color: "#92400E", lineHeight: 1.5 }}>
                {t("cancelModal.groupPickup", { ids: (order.group_pickup_order_ids ?? []).map((id) => `#${id}`).join(", ") })}
              </div>
            )}

            <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#374151", marginBottom: 6 }}>
              {t("cancelModal.reason")} <span style={{ color: "#ef4444" }}>*</span>
            </label>
            <textarea
              value={cancelReason}
              onChange={(e) => setCancelReason(e.target.value)}
              rows={4}
              maxLength={500}
              disabled={isCancelling}
              style={{ width: "100%", padding: "10px 12px", border: "1px solid #E2E8EE", borderRadius: 10, fontSize: 14, fontFamily: "inherit", outline: "none", resize: "vertical", boxSizing: "border-box", color: "#0E1826", background: "#fff" }}
            />
            <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 4, textAlign: "right" }}>
              {cancelReason.length} / 500
            </div>

            {cancelError && (
              <div style={{ marginTop: 12, padding: "10px 14px", background: "#fef2f2", border: "1px solid #fecaca", borderRadius: 10, fontSize: 13, color: "#b91c1c" }}>
                {cancelError}
              </div>
            )}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 20 }}>
              <button
                onClick={() => { setShowCancelModal(false); setCancelReason(""); setCancelError(null); }}
                disabled={isCancelling}
                style={{ padding: "10px 20px", borderRadius: 10, border: "1px solid #E2E8EE", background: "#fff", color: "#374151", fontSize: 14, fontWeight: 600, cursor: isCancelling ? "not-allowed" : "pointer", fontFamily: "inherit" }}
              >
                {t("cancelModal.keep")}
              </button>
              <button
                onClick={() => void handleConfirmCancel()}
                disabled={isCancelling || cancelReason.trim().length < 3}
                style={{ padding: "10px 20px", borderRadius: 10, border: "none", background: "#ef4444", color: "#fff", fontSize: 14, fontWeight: 600, cursor: (isCancelling || cancelReason.trim().length < 3) ? "not-allowed" : "pointer", opacity: (isCancelling || cancelReason.trim().length < 3) ? 0.6 : 1, fontFamily: "inherit" }}
              >
                {isCancelling
                  ? t("cancelModal.cancelling")
                  : UNPAID_CANCELLABLE_STATUSES.includes(order.status) ? t("cancelOrder") : t("cancelRequest")}
              </button>
            </div>
          </div>
        </div>
      )}

      {showReschedModal && order && (
        <div
          onClick={() => { if (!isRescheduling) setShowReschedModal(false); }}
          style={{ position: "fixed", inset: 0, background: "rgba(15,23,42,0.55)", display: "flex", alignItems: "center", justifyContent: "center", padding: 20, zIndex: 100 }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{ background: "#fff", borderRadius: 16, width: "100%", maxWidth: 480, padding: "24px 28px", boxShadow: "0 20px 40px rgba(15,23,42,0.25)" }}
          >
            <h2 style={{ margin: "0 0 8px", fontSize: 20, fontWeight: 800, color: "#0E1826" }}>
              {t("reschedModal.title")}
            </h2>
            <p style={{ margin: "0 0 16px", fontSize: 13, color: "#64748b", lineHeight: 1.5 }}>
              {t("reschedModal.text")}
            </p>

            <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#374151", marginBottom: 6 }}>
              {t("reschedModal.date")} <span style={{ color: "#ef4444" }}>*</span>
            </label>
            <input
              type="date"
              value={reschedDate}
              min={new Date().toISOString().slice(0, 10)}
              onChange={(e) => setReschedDate(e.target.value)}
              disabled={isRescheduling}
              style={{ width: "100%", padding: "10px 12px", border: "1px solid #E2E8EE", borderRadius: 10, fontSize: 14, fontFamily: "inherit", outline: "none", boxSizing: "border-box", color: "#0E1826", background: "#fff" }}
            />

            <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#374151", margin: "14px 0 6px" }}>
              {t("reschedModal.slot")} <span style={{ color: "#ef4444" }}>*</span>
            </label>
            <select
              value={reschedSlot}
              onChange={(e) => setReschedSlot(e.target.value)}
              disabled={isRescheduling}
              style={{ width: "100%", padding: "10px 12px", border: "1px solid #E2E8EE", borderRadius: 10, fontSize: 14, fontFamily: "inherit", outline: "none", boxSizing: "border-box", color: "#0E1826", background: "#fff" }}
            >
              <option value="">{t("reschedModal.chooseSlot")}</option>
              <option value="10:00-14:00">10:00 – 14:00</option>
              <option value="14:00-18:00">14:00 – 18:00</option>
              <option value="18:00-22:00">18:00 – 22:00</option>
            </select>

            {reschedError && (
              <div style={{ marginTop: 12, padding: "10px 14px", background: "#fef2f2", border: "1px solid #fecaca", borderRadius: 10, fontSize: 13, color: "#b91c1c" }}>
                {reschedError}
              </div>
            )}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 20 }}>
              <button
                onClick={() => { setShowReschedModal(false); setReschedError(null); }}
                disabled={isRescheduling}
                style={{ padding: "10px 20px", borderRadius: 10, border: "1px solid #E2E8EE", background: "#fff", color: "#374151", fontSize: 14, fontWeight: 600, cursor: isRescheduling ? "not-allowed" : "pointer", fontFamily: "inherit" }}
              >
                {t("reschedModal.cancel")}
              </button>
              <button
                onClick={() => void handleConfirmReschedule()}
                disabled={isRescheduling || !reschedDate || !reschedSlot.trim()}
                style={{ padding: "10px 20px", borderRadius: 10, border: "none", background: "#0B2545", color: "#fff", fontSize: 14, fontWeight: 600, cursor: (isRescheduling || !reschedDate || !reschedSlot.trim()) ? "not-allowed" : "pointer", opacity: (isRescheduling || !reschedDate || !reschedSlot.trim()) ? 0.6 : 1, fontFamily: "inherit" }}
              >
                {isRescheduling ? t("reschedModal.saving") : t("reschedModal.submit")}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
