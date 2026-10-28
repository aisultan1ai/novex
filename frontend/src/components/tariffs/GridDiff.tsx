"use client";

import { useTranslations } from "next-intl";

import { intlLocale } from "@/i18n/runtime";
import type { TariffGridRow } from "@/lib/api/tariff_requests";

/* «Было → стало» для тарифной сетки: строки сопоставляются по зоне и диапазону веса.
   Изменение цены на 20% и больше подсвечивается. */

const BIG_CHANGE = 20;

const key = (r: TariffGridRow) => `${r.zone}|${Number(r.weight_from_kg)}|${r.weight_to_kg === null ? "" : Number(r.weight_to_kg)}`;

function money(v: string | null) {
  if (v === null || v === undefined || v === "") return "—";
  return new Intl.NumberFormat(intlLocale(), { maximumFractionDigits: 2 }).format(Number(v));
}

function range(r: TariffGridRow) {
  return `${Number(r.weight_from_kg)}–${r.weight_to_kg === null ? "∞" : Number(r.weight_to_kg)}`;
}

function eta(r: TariffGridRow | undefined) {
  if (!r) return "—";
  if (r.eta_days_min === null && r.eta_days_max === null) return "—";
  return `${r.eta_days_min ?? "?"}–${r.eta_days_max ?? "?"}`;
}

export default function GridDiff({ before, after }: { before: TariffGridRow[]; after: TariffGridRow[] }) {
  const t = useTranslations("carrier.tariffGrid");
  const b = new Map(before.map((r) => [key(r), r]));
  const a = new Map(after.map((r) => [key(r), r]));
  const keys = [...new Set([...b.keys(), ...a.keys()])].sort((x, y) => {
    const [zx, fx] = x.split("|").map(Number);
    const [zy, fy] = y.split("|").map(Number);
    return zx - zy || fx - fy;
  });

  return (
    <div style={{ overflowX: "auto", border: "1px solid #E2E8EE", borderRadius: 12 }}>
      <table style={{ width: "100%", minWidth: 640, borderCollapse: "collapse", fontSize: 13 }}>
        <thead>
          <tr style={{ background: "#F8FAFC", color: "#64748b", fontSize: 11, textTransform: "uppercase", textAlign: "left" }}>
            <th style={{ padding: "8px 12px" }}>{t("cols.zone")}</th>
            <th style={{ padding: "8px 12px" }}>{t("weight")}</th>
            <th style={{ padding: "8px 12px" }}>{t("priceBefore")}</th>
            <th style={{ padding: "8px 12px" }}>{t("priceAfter")}</th>
            <th style={{ padding: "8px 12px" }}>%</th>
            <th style={{ padding: "8px 12px" }}>{t("extra")}</th>
            <th style={{ padding: "8px 12px" }}>{t("eta")}</th>
          </tr>
        </thead>
        <tbody>
          {keys.map((k) => {
            const was = b.get(k);
            const now = a.get(k);
            const row = (now ?? was)!;
            const pct = was && now ? ((Number(now.base_price) - Number(was.base_price)) / Number(was.base_price)) * 100 : null;
            const changed = !was || !now || JSON.stringify(was) !== JSON.stringify(now);
            const big = pct !== null && Math.abs(pct) >= BIG_CHANGE;
            const bg = !was ? "#F0FDF4" : !now ? "#FEF2F2" : big ? "#FFFBEB" : changed ? "#F8FAFC" : "#fff";
            return (
              <tr key={k} style={{ background: bg, borderTop: "1px solid #F1F5F9" }}>
                <td style={{ padding: "8px 12px", fontWeight: 600 }}>{row.zone}</td>
                <td style={{ padding: "8px 12px" }}>{range(row)} {t("kg")}</td>
                <td style={{ padding: "8px 12px", color: "#64748b", textDecoration: !now ? "line-through" : undefined }}>{was ? money(was.base_price) : t("added")}</td>
                <td style={{ padding: "8px 12px", fontWeight: 700, color: "#0B2545" }}>{now ? money(now.base_price) : t("removed")}</td>
                <td style={{ padding: "8px 12px", fontWeight: 700, color: pct === null ? "#94a3b8" : pct > 0 ? (big ? "#B45309" : "#0B2545") : "#166534" }}>
                  {pct === null ? "—" : `${pct > 0 ? "+" : ""}${pct.toFixed(1)}%`}
                </td>
                <td style={{ padding: "8px 12px", color: "#475569" }}>
                  {was && now && was.per_unit_price !== now.per_unit_price
                    ? `${money(was.per_unit_price)} → ${money(now.per_unit_price)}`
                    : money(row.per_unit_price)}
                  {row.per_unit_weight_kg ? ` / ${Number(row.per_unit_weight_kg)} ${t("kg")}` : ""}
                </td>
                <td style={{ padding: "8px 12px", color: "#475569" }}>
                  {was && now && eta(was) !== eta(now) ? `${eta(was)} → ${eta(now)}` : eta(row)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
