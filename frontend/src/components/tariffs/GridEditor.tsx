"use client";

import { useTranslations } from "next-intl";

import type { TariffGridRow } from "@/lib/api/tariff_requests";

/* Редактор тарифной сетки (перевозчик — предложение, админ — правки при одобрении).
   Значения хранятся строками; проверку сетки (диапазоны, пересечения) делает бэкенд. */

export type EditableRow = Record<keyof TariffGridRow, string>;

export const COLS: (keyof TariffGridRow)[] = [
  "zone", "weight_from_kg", "weight_to_kg", "base_price", "per_unit_price", "per_unit_weight_kg", "eta_days_min", "eta_days_max",
];

export function toEditable(rows: TariffGridRow[]): EditableRow[] {
  return rows.map((r) => Object.fromEntries(COLS.map((k) => [k, r[k] === null || r[k] === undefined ? "" : String(r[k])])) as EditableRow);
}

const num = (s: string) => s.replace(",", ".").replace(/\s/g, "");

export function fromEditable(rows: EditableRow[]): TariffGridRow[] {
  return rows.map((r) => ({
    zone: Number(num(r.zone)),
    weight_from_kg: num(r.weight_from_kg) || "0",
    weight_to_kg: num(r.weight_to_kg) || null,
    base_price: num(r.base_price),
    per_unit_price: num(r.per_unit_price) || null,
    per_unit_weight_kg: num(r.per_unit_weight_kg) || null,
    eta_days_min: r.eta_days_min.trim() ? Number(num(r.eta_days_min)) : null,
    eta_days_max: r.eta_days_max.trim() ? Number(num(r.eta_days_max)) : null,
  }));
}

export const emptyEditableRow = (zone = "1"): EditableRow =>
  ({ zone, weight_from_kg: "", weight_to_kg: "", base_price: "", per_unit_price: "", per_unit_weight_kg: "", eta_days_min: "", eta_days_max: "" });

const cell: React.CSSProperties = {
  width: "100%", border: "1px solid #E2E8EE", borderRadius: 8, padding: "6px 8px", fontSize: 13,
  fontFamily: "inherit", boxSizing: "border-box",
};

export default function GridEditor({ rows, onChange }: { rows: EditableRow[]; onChange: (rows: EditableRow[]) => void }) {
  const t = useTranslations("carrier.tariffGrid");
  const set = (i: number, k: keyof TariffGridRow, v: string) =>
    onChange(rows.map((r, j) => (j === i ? { ...r, [k]: v } : r)));
  const template = "64px repeat(7, minmax(90px, 1fr)) 36px";

  return (
    <div style={{ overflowX: "auto", border: "1px solid #E2E8EE", borderRadius: 12 }}>
      <div style={{ minWidth: 860 }}>
        <div style={{ display: "grid", gridTemplateColumns: template, gap: 8, padding: "8px 12px", background: "#F8FAFC", borderBottom: "1px solid #E2E8EE", fontSize: 11, fontWeight: 700, color: "#64748b", textTransform: "uppercase" }}>
          {COLS.map((k) => <span key={k}>{t(`cols.${k}`)}</span>)}
          <span />
        </div>
        {rows.map((r, i) => (
          <div key={i} style={{ display: "grid", gridTemplateColumns: template, gap: 8, padding: "6px 12px", borderBottom: "1px solid #F1F5F9" }}>
            {COLS.map((k) => (
              <input
                key={k}
                aria-label={`${t(`cols.${k}`)}, ${t("rowN", { n: i + 1 })}`}
                inputMode="decimal"
                style={cell}
                value={r[k]}
                placeholder={k === "weight_to_kg" ? "∞" : ""}
                onChange={(e) => set(i, k, e.target.value)}
              />
            ))}
            <button
              type="button"
              aria-label={`${t("remove")} ${i + 1}`}
              title={t("remove")}
              onClick={() => onChange(rows.filter((_, j) => j !== i))}
              style={{ border: "1px solid #FECACA", background: "#fff", color: "#B91C1C", borderRadius: 8, cursor: "pointer" }}
            >
              ✕
            </button>
          </div>
        ))}
        <div style={{ padding: "8px 12px" }}>
          <button
            type="button"
            onClick={() => onChange([...rows, emptyEditableRow(rows.at(-1)?.zone || "1")])}
            style={{ border: "1px dashed #CFDCEA", background: "#fff", color: "#0B2545", borderRadius: 8, padding: "7px 12px", fontSize: 13, fontWeight: 600, cursor: "pointer", fontFamily: "inherit" }}
          >
            + {t("addRow")}
          </button>
        </div>
        <div style={{ padding: "0 12px 10px", fontSize: 12, color: "#64748b" }}>{t("hint")}</div>
      </div>
    </div>
  );
}
