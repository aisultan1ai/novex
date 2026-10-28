"use client";

import { useTranslations } from "next-intl";

import type { BatchState } from "@/lib/api/batches";

const COLORS: Record<BatchState, { bg: string; color: string }> = {
  awaiting_checkout: { bg: "#E6EEF7", color: "#1e40af" },
  awaiting_payment: { bg: "#FEF3C7", color: "#92400E" },
  payment_under_review: { bg: "#EDE9FE", color: "#5B21B6" },
  payment_rejected: { bg: "#FEE2E2", color: "#991B1B" },
  paid: { bg: "#DCFCE7", color: "#166534" },
  cancelled: { bg: "#F1F5F9", color: "#475569" },
};

export default function BatchStateBadge({ state }: { state: BatchState }) {
  const t = useTranslations("batches.state");
  const c = COLORS[state];
  return (
    <span style={{ padding: "3px 10px", borderRadius: 999, fontSize: 12, fontWeight: 600, background: c.bg, color: c.color, whiteSpace: "nowrap" }}>
      {t(state)}
    </span>
  );
}
