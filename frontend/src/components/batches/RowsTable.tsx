"use client";

import { useLocale, useTranslations } from "next-intl";

import { cityLabel, KZ_CITIES } from "@/lib/cities";
import type { BatchShipmentType } from "@/lib/api/batches";
import type { Row, RowErrors, RowField } from "./rows";

/* Таблица строк: ввод прямо в ячейках, ошибка подсвечивает конкретную ячейку. */

export interface RowQuoteView {
  /** «Exline · Стандарт» */
  label?: string;
  price?: string;
  /** Нет тарифа для строки (или у выбранного перевозчика). */
  error?: string;
}

type Col = { field: RowField; width: number; kind?: "city" | "numeric" | "tax" };

const RECIPIENT_COLS: Col[] = [
  { field: "recipient_full_name", width: 170 },
  { field: "recipient_phone", width: 140 },
  { field: "recipient_tax_id", width: 130, kind: "tax" },
  { field: "recipient_city", width: 150, kind: "city" },
  { field: "recipient_address", width: 200 },
];

const PACKAGE_COLS: Col[] = [
  { field: "description", width: 150 },
  { field: "quantity", width: 70, kind: "numeric" },
  { field: "weight_kg", width: 80, kind: "numeric" },
];

const DIM_COLS: Col[] = [
  { field: "depth_cm", width: 70, kind: "numeric" },
  { field: "width_cm", width: 70, kind: "numeric" },
  { field: "height_cm", width: 70, kind: "numeric" },
];

const cellInput = (error: boolean): React.CSSProperties => ({
  width: "100%",
  border: `1.5px solid ${error ? "#DC2626" : "#E2E8EE"}`,
  background: error ? "#FEF2F2" : "#fff",
  borderRadius: 8,
  padding: "7px 8px",
  fontSize: 13,
  fontFamily: "inherit",
  boxSizing: "border-box",
  outline: "none",
});

export default function RowsTable({
  rows,
  errors,
  sameAddress,
  shipmentType,
  quotes,
  onChange,
  onEdit,
  onRemove,
}: {
  rows: Row[];
  errors: Record<string, RowErrors>;
  sameAddress: boolean;
  shipmentType: BatchShipmentType;
  quotes: Record<string, RowQuoteView> | null;
  onChange: (key: string, field: RowField, value: string) => void;
  onEdit: (key: string) => void;
  onRemove: (key: string) => void;
}) {
  const t = useTranslations("batches");
  const locale = useLocale();
  const cols: Col[] = [
    ...(sameAddress ? [] : RECIPIENT_COLS),
    ...PACKAGE_COLS,
    ...(shipmentType === "parcel" ? DIM_COLS : []),
    { field: "declared_value", width: 100, kind: "numeric" },
  ];
  const template = `36px ${cols.map((c) => `${c.width}px`).join(" ")} ${quotes ? "190px " : ""}64px`;
  const minWidth = 36 + cols.reduce((s, c) => s + c.width, 0) + (quotes ? 190 : 0) + 64 + 12 * (cols.length + 2);

  return (
    <div style={{ overflowX: "auto", border: "1px solid #E2E8EE", borderRadius: 14, background: "#fff" }}>
      <div style={{ minWidth }}>
        <div style={{ display: "grid", gridTemplateColumns: template, gap: 12, padding: "10px 14px", background: "#F8FAFC", borderBottom: "1px solid #E2E8EE", fontSize: 11, fontWeight: 700, color: "#64748b", textTransform: "uppercase", letterSpacing: "0.04em" }}>
          <span>№</span>
          {cols.map((c) => <span key={c.field}>{t(`cols.${c.field}`)}</span>)}
          {quotes && <span>{t("cols.tariff")}</span>}
          <span />
        </div>
        {rows.map((row, i) => {
          const e = errors[row.key] ?? {};
          const q = quotes?.[row.key];
          return (
            <div key={row.key} style={{ display: "grid", gridTemplateColumns: template, gap: 12, padding: "8px 14px", borderBottom: "1px solid #F1F5F9", alignItems: "start" }}>
              <span style={{ paddingTop: 8, fontSize: 13, fontWeight: 600, color: "#94a3b8" }}>{i + 1}</span>
              {cols.map((c) => {
                const err = e[c.field];
                const label = `${t(`cols.${c.field}`)}, ${t("rowN", { n: i + 1 })}`;
                return (
                  <div key={c.field}>
                    {c.kind === "city" ? (
                      <select
                        aria-label={label}
                        aria-invalid={err ? true : undefined}
                        style={cellInput(!!err)}
                        value={row[c.field]}
                        onChange={(ev) => onChange(row.key, c.field, ev.target.value)}
                      >
                        <option value="">—</option>
                        {/* Город не из списка (например, из Excel) — оставляем видимым, но с ошибкой. */}
                        {row[c.field] && !KZ_CITIES.some((k) => k.value === row[c.field]) && (
                          <option value={row[c.field]}>{row[c.field]}</option>
                        )}
                        {KZ_CITIES.map((k) => <option key={k.value} value={k.value}>{cityLabel(k.value, locale)}</option>)}
                      </select>
                    ) : (
                      <input
                        aria-label={label}
                        aria-invalid={err ? true : undefined}
                        style={cellInput(!!err)}
                        value={row[c.field]}
                        inputMode={c.kind === "numeric" ? "decimal" : c.kind === "tax" ? "numeric" : undefined}
                        maxLength={c.kind === "tax" ? 12 : 255}
                        onChange={(ev) => onChange(row.key, c.field, c.kind === "tax" ? ev.target.value.replace(/\D/g, "") : ev.target.value)}
                      />
                    )}
                    {err && <div style={{ marginTop: 3, fontSize: 11, lineHeight: 1.3, color: "#B91C1C" }}>{t(`errors.${err}`)}</div>}
                  </div>
                );
              })}
              {quotes && (
                <div style={{ paddingTop: 6, fontSize: 12, lineHeight: 1.35 }}>
                  {q?.error ? (
                    <span style={{ color: "#B91C1C" }}>{q.error}</span>
                  ) : q ? (
                    <>
                      <div style={{ fontWeight: 700, color: "#0B2545" }}>{q.price}</div>
                      <div style={{ color: "#64748b" }}>{q.label}</div>
                    </>
                  ) : null}
                </div>
              )}
              <div style={{ display: "flex", gap: 4, paddingTop: 2 }}>
                <button type="button" title={t("editRow")} aria-label={`${t("editRow")} ${i + 1}`} onClick={() => onEdit(row.key)} style={iconBtn}>⋯</button>
                <button type="button" title={t("removeRow")} aria-label={`${t("removeRow")} ${i + 1}`} onClick={() => onRemove(row.key)} style={{ ...iconBtn, color: "#B91C1C" }}>✕</button>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

const iconBtn: React.CSSProperties = {
  width: 28,
  height: 30,
  border: "1px solid #E2E8EE",
  borderRadius: 8,
  background: "#fff",
  cursor: "pointer",
  fontSize: 14,
  color: "#475569",
  fontFamily: "inherit",
};
