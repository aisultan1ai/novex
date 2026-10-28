"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";

import BatchStateBadge from "@/components/batches/BatchStateBadge";
import { Link } from "@/i18n/navigation";
import { intlLocale } from "@/i18n/runtime";
import { listBatches, type BatchListItem } from "@/lib/api/batches";
import { errorMessage } from "@/lib/api/client";

/* «Несколько отправлений» — список пакетов клиента. */

function money(v: string) {
  return `${new Intl.NumberFormat(intlLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(v))} ₸`;
}

export default function BatchesPage() {
  const t = useTranslations("batches");
  const [items, setItems] = useState<BatchListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listBatches().then(setItems).catch((e) => setError(errorMessage(e, t("errors.load"))));
  }, [t]);

  return (
    <>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: 16, flexWrap: "wrap", marginBottom: 20 }}>
        <div>
          <h1 style={{ margin: "0 0 4px", fontSize: 22, fontWeight: 700, color: "#0B2545" }}>{t("title")}</h1>
          <p style={{ margin: 0, fontSize: 14, color: "#64748b" }}>{t("subtitle")}</p>
        </div>
        <Link
          href="/dashboard/batches/new"
          style={{ padding: "12px 20px", borderRadius: 12, background: "#0B2545", color: "#fff", fontSize: 14, fontWeight: 600, textDecoration: "none" }}
        >
          + {t("newButton")}
        </Link>
      </div>

      {error && <div style={{ padding: "12px 16px", borderRadius: 10, background: "#fef2f2", border: "1px solid #fecaca", color: "#b91c1c", marginBottom: 16 }}>{error}</div>}

      <div style={{ background: "#fff", border: "1px solid #E2E8EE", borderRadius: 16, overflow: "hidden" }}>
        {items === null ? (
          <div style={{ padding: 32, textAlign: "center", color: "#64748b", fontSize: 14 }}>{t("loading")}</div>
        ) : items.length === 0 ? (
          <div style={{ padding: "40px 24px", textAlign: "center", color: "#64748b", fontSize: 14 }}>{t("empty")}</div>
        ) : (
          items.map((b) => (
            <Link
              key={b.id}
              href={`/dashboard/batches/${b.id}`}
              style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", padding: "14px 20px", borderBottom: "1px solid #F1F5F9", textDecoration: "none", color: "inherit" }}
            >
              <span style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                <span style={{ fontSize: 15, fontWeight: 700, color: "#0B2545" }}>{t("batchN", { id: b.id })}</span>
                <span style={{ fontSize: 13, color: "#64748b" }}>
                  {new Date(b.created_at).toLocaleDateString(intlLocale())} · {t("ordersCount", { n: b.orders_count })}
                </span>
              </span>
              <span style={{ display: "flex", alignItems: "center", gap: 14 }}>
                <span style={{ fontSize: 15, fontWeight: 700, color: "#0B2545" }}>{money(b.total_amount)}</span>
                <BatchStateBadge state={b.state} />
              </span>
            </Link>
          ))
        )}
      </div>
    </>
  );
}
