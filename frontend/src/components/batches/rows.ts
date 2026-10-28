/* Строки «Несколько отправлений»: тип, проверка ячеек, преобразование в запрос API.
   Ключи полей совпадают с колонками шаблона Excel (backend app/modules/batches/excel.py),
   поэтому строки из файла ложатся в таблицу без преобразований. */

import { KZ_CITIES } from "@/lib/cities";
import type { BatchPackage, BatchParty, BatchShipmentType, ExcelRow } from "@/lib/api/batches";

export const MAX_ROWS = 50;

export const RECIPIENT_FIELDS = [
  "recipient_full_name",
  "recipient_phone",
  "recipient_tax_id",
  "recipient_company",
  "recipient_email",
  "recipient_city",
  "recipient_address",
  "recipient_comment",
] as const;

export const PACKAGE_FIELDS = [
  "description",
  "quantity",
  "weight_kg",
  "width_cm",
  "height_cm",
  "depth_cm",
  "declared_value",
] as const;

export type RowField = (typeof RECIPIENT_FIELDS)[number] | (typeof PACKAGE_FIELDS)[number];
export type Row = Record<RowField, string> & { key: string };

/** Код ошибки ячейки → ключ перевода batches.errors.<код>. */
export type CellError = "required" | "number" | "integer" | "tax_id" | "phone" | "city" | "max";
export type RowErrors = Partial<Record<RowField, CellError>>;

let seq = 0;
export function emptyRow(init: Partial<Record<RowField, string>> = {}): Row {
  seq += 1;
  const row = { key: `r${Date.now()}_${seq}` } as Row;
  for (const f of [...RECIPIENT_FIELDS, ...PACKAGE_FIELDS]) row[f] = "";
  row.quantity = "1";
  return { ...row, ...init };
}

/** Строка без единого заполненного поля (кроме «мест = 1» по умолчанию). */
export function isBlank(row: Row): boolean {
  return [...RECIPIENT_FIELDS, ...PACKAGE_FIELDS].every((f) => (f === "quantity" ? true : row[f].trim() === ""));
}

export function fromExcel(r: ExcelRow): { row: Row; errors: RowErrors } {
  const init: Partial<Record<RowField, string>> = {};
  for (const [k, v] of Object.entries(r.fields)) init[k as RowField] = v === null || v === undefined ? "" : String(v);
  return { row: emptyRow(init), errors: r.errors as RowErrors };
}

const CITY_VALUES: ReadonlySet<string> = new Set<string>(KZ_CITIES.map((c) => c.value));
const num = (s: string) => Number(s.replace(",", ".").replace(/\s/g, ""));

export interface PartyFields {
  full_name: string;
  phone: string;
  tax_id: string;
  company_name: string;
  email: string;
  city: string;
  address_line1: string;
  comment: string;
}

export const emptyParty = (): PartyFields => ({
  full_name: "", phone: "", tax_id: "", company_name: "", email: "", city: "", address_line1: "", comment: "",
});

export type PartyErrors = Partial<Record<keyof PartyFields, CellError>>;

export function validateParty(p: PartyFields): PartyErrors {
  const e: PartyErrors = {};
  if (!p.full_name.trim()) e.full_name = "required";
  if (!p.phone.trim()) e.phone = "required";
  else if ((p.phone.match(/\d/g) ?? []).length < 10) e.phone = "phone";
  if (!p.tax_id.trim()) e.tax_id = "required";
  else if (!/^\d{12}$/.test(p.tax_id.trim())) e.tax_id = "tax_id";
  if (!p.city.trim()) e.city = "required";
  else if (!CITY_VALUES.has(p.city)) e.city = "city";
  if (!p.address_line1.trim()) e.address_line1 = "required";
  return e;
}

/** Проверка строки. В режиме «все в один адрес» получатель общий — его поля в строке не проверяем. */
export function validateRow(row: Row, opts: { sameAddress: boolean; shipmentType: BatchShipmentType }): RowErrors {
  const e: RowErrors = {};
  if (!opts.sameAddress) {
    const pe = validateParty(rowRecipient(row));
    const map: Record<keyof PartyFields, RowField> = {
      full_name: "recipient_full_name", phone: "recipient_phone", tax_id: "recipient_tax_id",
      company_name: "recipient_company", email: "recipient_email", city: "recipient_city",
      address_line1: "recipient_address", comment: "recipient_comment",
    };
    for (const [k, v] of Object.entries(pe)) e[map[k as keyof PartyFields]] = v;
  }
  if (!row.description.trim()) e.description = "required";
  const qty = num(row.quantity);
  if (!row.quantity.trim()) e.quantity = "required";
  else if (!Number.isFinite(qty) || qty <= 0) e.quantity = "number";
  else if (!Number.isInteger(qty)) e.quantity = "integer";
  else if (qty > 999) e.quantity = "max";
  const w = num(row.weight_kg);
  if (!row.weight_kg.trim()) e.weight_kg = "required";
  else if (!Number.isFinite(w) || w <= 0) e.weight_kg = "number";
  else if (w > 1000) e.weight_kg = "max";
  if (opts.shipmentType === "parcel") {
    for (const f of ["width_cm", "height_cm", "depth_cm"] as const) {
      const v = num(row[f]);
      if (!row[f].trim()) e[f] = "required";
      else if (!Number.isFinite(v) || v <= 0) e[f] = "number";
      else if (v > 500) e[f] = "max";
    }
  }
  if (row.declared_value.trim()) {
    const v = num(row.declared_value);
    if (!Number.isFinite(v) || v < 0) e.declared_value = "number";
  }
  return e;
}

export function rowRecipient(row: Row): PartyFields {
  return {
    full_name: row.recipient_full_name, phone: row.recipient_phone, tax_id: row.recipient_tax_id,
    company_name: row.recipient_company, email: row.recipient_email, city: row.recipient_city,
    address_line1: row.recipient_address, comment: row.recipient_comment,
  };
}

const clean = (s: string) => s.trim() || null;
/** Число как строка с точкой («2,5» → «2.5»), до 2 знаков — как хранит БД
    (иначе расчёт сохранил бы 2.56, а заказ пришёл бы с 2.555 и не совпал). */
const dec = (s: string) => String(Math.round(num(s) * 100) / 100);

export function toParty(p: PartyFields, saveToAddressBook = false): BatchParty {
  return {
    full_name: p.full_name.trim(),
    phone: p.phone.trim(),
    tax_id: p.tax_id.trim(),
    company_name: clean(p.company_name),
    email: clean(p.email),
    country: "KZ",
    city: p.city,
    address_line1: p.address_line1.trim(),
    comment: clean(p.comment),
    save_to_address_book: saveToAddressBook,
  };
}

export function toPackage(row: Row, shipmentType: BatchShipmentType): BatchPackage {
  // У документа габариты не используются, но бэкенд требует > 0 — как в обычном
  // оформлении, ставим 1×1×1 (расчёт для документа их не учитывает).
  const doc = shipmentType === "document";
  return {
    description: row.description.trim(),
    quantity: Number(num(row.quantity)),
    weight_kg: dec(row.weight_kg),
    width_cm: doc ? "1" : dec(row.width_cm),
    height_cm: doc ? "1" : dec(row.height_cm),
    depth_cm: doc ? "1" : dec(row.depth_cm),
    declared_value: row.declared_value.trim() ? dec(row.declared_value) : null,
    declared_value_currency: row.declared_value.trim() ? "KZT" : null,
  };
}

/** Параметры расчёта строки — те же, что уйдут в заказ (бэкенд сверяет их). */
export function toQuoteRow(row: Row, city: string, shipmentType: BatchShipmentType) {
  const pkg = toPackage(row, shipmentType);
  const doc = shipmentType === "document";
  return {
    to_city: city,
    weight_kg: pkg.weight_kg,
    quantity: pkg.quantity,
    width_cm: doc ? "0" : pkg.width_cm,
    height_cm: doc ? "0" : pkg.height_cm,
    depth_cm: doc ? "0" : pkg.depth_cm,
  };
}
