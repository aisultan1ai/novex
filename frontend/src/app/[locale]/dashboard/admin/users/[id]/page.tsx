"use client";

import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { intlLocale } from "@/i18n/runtime";

import { getAdminUser, updateAdminUser } from "@/lib/api/admin";
import { orderStatusColors, useOrderStatusLabel } from "@/lib/status-labels";
import type { AdminUserDetail } from "@/types/admin";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { Link } from "@/i18n/navigation";
import ContractCard from "@/components/admin/ContractCard";

function formatPrice(price: number, currency: string) {
  return `${new Intl.NumberFormat(intlLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(price)} ${currency}`;
}

function getInitials(name: string | null, email: string) {
  if (name) return name.trim().slice(0, 2).toUpperCase();
  return email.slice(0, 2).toUpperCase();
}

export default function AdminUserDetailPage() {
  const isAdmin = useIsAdmin();
  const t = useTranslations("admin.userDetail");
  const orderStatusLabel = useOrderStatusLabel();
  const params = useParams();
  const userId = Number(params.id);

  const [user, setUser] = useState<AdminUserDetail | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [toggling, setToggling] = useState(false);

  function load() {
    setIsLoading(true);
    getAdminUser(userId)
      .then(setUser)
      .catch((e: Error) => setError(e.message))
      .finally(() => setIsLoading(false));
  }

  useEffect(() => { load(); }, [userId]); // eslint-disable-line react-hooks/exhaustive-deps

  async function handleToggle() {
    if (!user) return;
    setToggling(true);
    try {
      await updateAdminUser(user.id, { is_active: !user.is_active });
      load();
    } catch (e: unknown) {
      alert((e as Error).message);
    } finally {
      setToggling(false);
    }
  }

  if (isLoading) return <div style={{ padding: 48, textAlign: "center", color: "#64748b" }}>{t("loading")}</div>;
  if (error) return <div style={{ padding: "12px 16px", borderRadius: 10, background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c" }}>{error}</div>;
  if (!user) return null;

  return (
    <>
      <div style={{ marginBottom: 20 }}>
        <Link href="/dashboard/admin/users" style={{ color: "#64748b", fontSize: 14, textDecoration: "none" }}>{t("back")}</Link>
      </div>

      <div style={{ background: "#ffffff", border: "1px solid #E2E8EE", borderRadius: 16, padding: "28px 32px", marginBottom: 24 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 20, marginBottom: 24 }}>
          <div style={{ width: 64, height: 64, borderRadius: "50%", background: "#0B2545", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 24, fontWeight: 800, color: "#ffffff", flexShrink: 0 }}>
            {getInitials(user.full_name, user.email)}
          </div>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 20, fontWeight: 700, color: "#0B2545" }}>{user.full_name || user.email}</div>
            {user.full_name && <div style={{ fontSize: 14, color: "#64748b" }}>{user.email}</div>}
            <div style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
              <span style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, background: "#ede9fe", color: "#5b21b6" }}>{user.role}</span>
              <span style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, background: user.is_active ? "#dcfce7" : "#fee2e2", color: user.is_active ? "#166534" : "#991b1b" }}>{user.is_active ? t("active") : t("blocked")}</span>
              {user.customer_type && <span style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, background: "#E6EEF7", color: "#1e40af" }}>{user.customer_type === "company" ? t("company") : t("individual")}</span>}
              {user.carrier && (
                <Link
                  href={`/dashboard/admin/carriers/${user.carrier.id}`}
                  style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, background: "#E6EEF7", color: "#1e40af", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 4 }}
                >
                  {t("employee", { name: user.carrier.name })} ↗
                </Link>
              )}
            </div>
          </div>
          {isAdmin && (
            <button
              onClick={() => void handleToggle()}
              disabled={toggling}
              style={{ padding: "10px 20px", borderRadius: 10, border: `1px solid ${user.is_active ? "#fecaca" : "#bbf7d0"}`, background: user.is_active ? "#fef2f2" : "#f0fdf4", color: user.is_active ? "#b91c1c" : "#166534", fontSize: 14, fontWeight: 600, cursor: "pointer", fontFamily: "inherit", opacity: toggling ? 0.7 : 1 }}
            >
              {user.is_active ? t("block") : t("unblock")}
            </button>
          )}
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: 16 }}>
          {[
            ["ID", `#${user.id}`],
            [t("fields.phone"), user.phone || "-"],
            [t("fields.company"), user.company_name || "-"],
            [t("fields.billing"), user.billing_mode || "-"],
            [t("fields.orders"), user.orders.length],
            [t("fields.registered"), new Date(user.created_at).toLocaleDateString(intlLocale())],
          ].map(([label, value]) => (
            <div key={String(label)}>
              <div style={{ fontSize: 12, fontWeight: 600, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.04em", marginBottom: 4 }}>{label}</div>
              <div style={{ fontSize: 15, fontWeight: 600, color: "#0B2545" }}>{value}</div>
            </div>
          ))}
        </div>
      </div>

      {/* Договор (оплата по договору) — только для клиентов; включает админ. */}
      {user.role === "customer" && <ContractCard userId={user.id} />}

      <div style={{ background: "#ffffff", border: "1px solid #E2E8EE", borderRadius: 16, overflow: "hidden" }}>
        <div style={{ padding: "16px 24px", borderBottom: "1px solid #E2E8EE" }}>
          <h2 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: "#0B2545" }}>{t("orders", { n: user.orders.length })}</h2>
        </div>

        {user.orders.length === 0 ? (
          <div style={{ padding: 40, textAlign: "center", color: "#94a3b8", fontSize: 14 }}>{t("noOrders")}</div>
        ) : (
          <>
            <div style={{ display: "grid", gridTemplateColumns: "70px 1fr 140px 130px 180px", gap: 12, padding: "10px 24px", background: "#f8fafc", borderBottom: "1px solid #E2E8EE", fontSize: 11, fontWeight: 700, color: "#94a3b8", textTransform: "uppercase", letterSpacing: "0.05em" }}>
              <span>№</span><span>{t("cols.route")}</span><span>{t("cols.carrier")}</span><span>{t("cols.amount")}</span><span>{t("cols.status")}</span>
            </div>
            {user.orders.map((order, idx) => {
              const sc = orderStatusColors(order.status);
              return (
                <div key={order.id} style={{ display: "grid", gridTemplateColumns: "70px 1fr 140px 130px 180px", gap: 12, padding: "14px 24px", borderBottom: idx < user.orders.length - 1 ? "1px solid #f1f5f9" : "none", alignItems: "center" }}>
                  <span style={{ fontFamily: "monospace", fontSize: 13, color: "#94a3b8", fontWeight: 600 }}>#{order.id}</span>
                  <div>
                    <div style={{ fontSize: 13, fontWeight: 600, color: "#0B2545" }}>{order.from_city} → {order.to_city}</div>
                    <div style={{ fontSize: 12, color: "#94a3b8" }}>{new Date(order.created_at).toLocaleDateString(intlLocale())}</div>
                  </div>
                  <div style={{ fontSize: 13, color: "#475569" }}>{order.carrier_name}</div>
                  <div style={{ fontSize: 14, fontWeight: 700, color: "#0B2545" }}>{formatPrice(order.price, order.currency)}</div>
                  <span style={{ display: "inline-block", padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, lineHeight: 1.35, background: sc.bg, color: sc.color, maxWidth: "100%", whiteSpace: "normal", wordBreak: "break-word" }}>
                    {orderStatusLabel(order.status)}
                  </span>
                </div>
              );
            })}
          </>
        )}
      </div>
    </>
  );
}
