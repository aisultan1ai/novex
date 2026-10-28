"use client";

import { useTranslations } from "next-intl";

import CitySelect from "@/components/ui/CitySelect";
import type { AddressEntry } from "@/types/address_book";
import type { PartyErrors, PartyFields } from "./rows";

/* Отправитель пакета или общий получатель (режим «все в один адрес»). */

export const fieldInput = (error?: boolean): React.CSSProperties => ({
  width: "100%",
  border: `1.5px solid ${error ? "#DC2626" : "#E2E8EE"}`,
  borderRadius: 10,
  padding: "10px 12px",
  fontSize: 14,
  fontFamily: "inherit",
  boxSizing: "border-box",
  background: "#fff",
  outline: "none",
});

export const fieldLabel: React.CSSProperties = {
  display: "block",
  fontSize: 12,
  fontWeight: 600,
  color: "#5F6E7E",
  marginBottom: 4,
};

export function FieldError({ code }: { code?: string }) {
  const t = useTranslations("batches.errors");
  if (!code) return null;
  return <div style={{ marginTop: 4, fontSize: 12, color: "#B91C1C" }}>{t(code)}</div>;
}

export function fromAddressBook(e: AddressEntry): PartyFields {
  return {
    full_name: e.full_name,
    phone: e.phone,
    tax_id: e.tax_id ?? "",
    company_name: e.company_name ?? "",
    email: e.email ?? "",
    city: e.city,
    address_line1: e.address_line1,
    comment: "",
  };
}

export default function PartyForm({
  idPrefix,
  value,
  onChange,
  errors,
  addressBook,
}: {
  idPrefix: string;
  value: PartyFields;
  onChange: (v: PartyFields) => void;
  errors: PartyErrors;
  addressBook: AddressEntry[];
}) {
  const t = useTranslations("batches.party");
  const set = (k: keyof PartyFields, v: string) => onChange({ ...value, [k]: v });
  const id = (k: string) => `${idPrefix}-${k}`;

  const text = (k: keyof PartyFields, opts: { inputMode?: "numeric" | "tel" | "email"; maxLength?: number } = {}) => (
    <div>
      <label htmlFor={id(k)} style={fieldLabel}>{t(k)}</label>
      <input
        id={id(k)}
        style={fieldInput(!!errors[k])}
        value={value[k]}
        inputMode={opts.inputMode}
        maxLength={opts.maxLength ?? 255}
        aria-invalid={errors[k] ? true : undefined}
        onChange={(e) => set(k, k === "tax_id" ? e.target.value.replace(/\D/g, "") : e.target.value)}
      />
      <FieldError code={errors[k]} />
    </div>
  );

  return (
    <div>
      {addressBook.length > 0 && (
        <div style={{ marginBottom: 12 }}>
          <select
            aria-label={t("fromAddressBook")}
            style={{ ...fieldInput(), maxWidth: 360 }}
            value=""
            onChange={(e) => {
              const entry = addressBook.find((a) => a.id === Number(e.target.value));
              if (entry) onChange(fromAddressBook(entry));
            }}
          >
            <option value="">{t("fromAddressBook")}</option>
            {addressBook.map((a) => (
              <option key={a.id} value={a.id}>{a.label || a.full_name} · {a.city}</option>
            ))}
          </select>
        </div>
      )}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 12 }}>
        {text("full_name")}
        {text("phone", { inputMode: "tel", maxLength: 50 })}
        {text("tax_id", { inputMode: "numeric", maxLength: 12 })}
        {text("company_name")}
        <div>
          <label htmlFor={id("city")} style={fieldLabel}>{t("city")}</label>
          <CitySelect
            id={id("city")}
            value={value.city}
            onChange={(v) => set("city", v)}
            invalid={!!errors.city}
            describedBy={errors.city ? `${id("city")}-err` : undefined}
          />
          <FieldError code={errors.city} />
        </div>
        {text("address_line1")}
      </div>
    </div>
  );
}
