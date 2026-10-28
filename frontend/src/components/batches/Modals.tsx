"use client";

import { useEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";

import { cityLabel, KZ_CITIES } from "@/lib/cities";
import type { BatchShipmentType } from "@/lib/api/batches";
import type { AddressEntry } from "@/types/address_book";
import { FieldError, fieldInput, fieldLabel } from "./PartyForm";
import { RECIPIENT_FIELDS, validateRow, type Row, type RowErrors, type RowField } from "./rows";

function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { window.removeEventListener("keydown", onKey); document.body.style.overflow = prev; };
  }, [onClose]);
  return (
    <div style={{ position: "fixed", inset: 0, zIndex: 300, background: "rgba(14,24,38,0.45)", display: "flex", alignItems: "center", justifyContent: "center", padding: 16 }} onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
        style={{ background: "#fff", borderRadius: 18, width: "100%", maxWidth: 720, maxHeight: "90vh", overflowY: "auto", padding: "22px 24px", boxShadow: "0 20px 60px rgba(0,0,0,0.2)" }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 700, color: "#0B2545" }}>{title}</h2>
          <button type="button" onClick={onClose} aria-label="✕" style={{ border: "none", background: "none", fontSize: 20, cursor: "pointer", color: "#64748b" }}>✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}

const primaryBtn: React.CSSProperties = {
  padding: "11px 22px", borderRadius: 10, border: "none", background: "#0B2545", color: "#fff",
  fontSize: 14, fontWeight: 600, cursor: "pointer", fontFamily: "inherit",
};
const secondaryBtn: React.CSSProperties = {
  padding: "11px 22px", borderRadius: 10, border: "1px solid #E2E8EE", background: "#fff", color: "#475569",
  fontSize: 14, fontWeight: 600, cursor: "pointer", fontFamily: "inherit",
};

/** Быстрое добавление строки / правка всех полей строки (включая компанию, email, комментарий). */
export function RowModal({
  initial,
  isNew,
  sameAddress,
  shipmentType,
  onSave,
  onClose,
}: {
  initial: Row;
  isNew: boolean;
  sameAddress: boolean;
  shipmentType: BatchShipmentType;
  onSave: (row: Row) => void;
  onClose: () => void;
}) {
  const t = useTranslations("batches");
  const locale = useLocale();
  const [row, setRow] = useState<Row>(initial);
  const [errors, setErrors] = useState<RowErrors>({});

  const fields: RowField[] = [
    ...(sameAddress ? [] : [...RECIPIENT_FIELDS]),
    "description", "quantity", "weight_kg",
    ...(shipmentType === "parcel" ? (["depth_cm", "width_cm", "height_cm"] as RowField[]) : []),
    "declared_value",
  ];

  function save(e: React.FormEvent) {
    e.preventDefault();
    const errs = validateRow(row, { sameAddress, shipmentType });
    setErrors(errs);
    if (Object.keys(errs).length === 0) onSave(row);
  }

  return (
    <Dialog title={isNew ? t("modal.addTitle") : t("modal.editTitle")} onClose={onClose}>
      <form onSubmit={save} noValidate>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 12 }}>
          {fields.map((f) => {
            const id = `row-modal-${f}`;
            const set = (v: string) => {
              setRow((r) => ({ ...r, [f]: f === "recipient_tax_id" ? v.replace(/\D/g, "") : v }));
              setErrors((er) => { const n = { ...er }; delete n[f]; return n; });
            };
            return (
              <div key={f} style={f === "recipient_address" || f === "recipient_comment" ? { gridColumn: "1 / -1" } : undefined}>
                <label htmlFor={id} style={fieldLabel}>{t(`cols.${f}`)}</label>
                {f === "recipient_city" ? (
                  <select id={id} style={fieldInput(!!errors[f])} value={row[f]} onChange={(e) => set(e.target.value)}>
                    <option value="">—</option>
                    {KZ_CITIES.map((k) => <option key={k.value} value={k.value}>{cityLabel(k.value, locale)}</option>)}
                  </select>
                ) : (
                  <input id={id} style={fieldInput(!!errors[f])} value={row[f]} onChange={(e) => set(e.target.value)} />
                )}
                <FieldError code={errors[f]} />
              </div>
            );
          })}
        </div>
        <div style={{ display: "flex", gap: 10, marginTop: 20 }}>
          <button type="submit" style={primaryBtn}>{isNew ? t("modal.add") : t("modal.save")}</button>
          <button type="button" style={secondaryBtn} onClick={onClose}>{t("modal.cancel")}</button>
        </div>
      </form>
    </Dialog>
  );
}

/** Выбор получателей из адресной книги — каждый выбранный адрес становится строкой. */
export function AddressBookModal({
  entries,
  onPick,
  onClose,
}: {
  entries: AddressEntry[];
  onPick: (picked: AddressEntry[]) => void;
  onClose: () => void;
}) {
  const t = useTranslations("batches");
  const locale = useLocale();
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const toggle = (id: number) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  return (
    <Dialog title={t("addressBook.title")} onClose={onClose}>
      {entries.length === 0 ? (
        <p style={{ color: "#64748b", fontSize: 14 }}>{t("addressBook.empty")}</p>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 6, marginBottom: 16 }}>
          {entries.map((a) => (
            <label key={a.id} style={{ display: "flex", gap: 10, alignItems: "flex-start", padding: "10px 12px", border: `1px solid ${selected.has(a.id) ? "#0B2545" : "#E2E8EE"}`, borderRadius: 10, cursor: "pointer" }}>
              <input type="checkbox" checked={selected.has(a.id)} onChange={() => toggle(a.id)} style={{ marginTop: 3 }} />
              <span style={{ fontSize: 14 }}>
                <b style={{ color: "#0B2545" }}>{a.label || a.full_name}</b>
                <span style={{ color: "#64748b" }}> · {cityLabel(a.city, locale)}, {a.address_line1}</span>
                {!a.tax_id && <span style={{ display: "block", fontSize: 12, color: "#B45309" }}>{t("addressBook.noTaxId")}</span>}
              </span>
            </label>
          ))}
        </div>
      )}
      <div style={{ display: "flex", gap: 10 }}>
        <button
          type="button"
          disabled={selected.size === 0}
          style={{ ...primaryBtn, opacity: selected.size === 0 ? 0.5 : 1, cursor: selected.size === 0 ? "not-allowed" : "pointer" }}
          onClick={() => onPick(entries.filter((a) => selected.has(a.id)))}
        >
          {t("addressBook.add", { n: selected.size })}
        </button>
        <button type="button" style={secondaryBtn} onClick={onClose}>{t("modal.cancel")}</button>
      </div>
    </Dialog>
  );
}
