import { apiFormDataRequest, apiRequest, ApiError } from "./client";
import type { RateQuoteItem } from "@/types/quote";

export { ApiError };

/* «Несколько отправлений»: пакетный расчёт, создание пакета, оплата, Excel. */

export type BatchShipmentType = "parcel" | "document";
export type BatchMode = "same_address" | "different";
export type BatchState =
  | "awaiting_checkout"
  | "awaiting_payment"
  | "payment_under_review"
  | "payment_rejected"
  | "paid"
  | "cancelled";

export interface BatchParty {
  full_name: string;
  phone: string;
  email?: string | null;
  company_name?: string | null;
  tax_id: string;
  country: string;
  city: string;
  address_line1: string;
  address_line2?: string | null;
  comment?: string | null;
  save_to_address_book?: boolean;
}

export interface BatchPackage {
  description: string;
  quantity: number;
  weight_kg: string;
  width_cm: string;
  height_cm: string;
  depth_cm: string;
  declared_value?: string | null;
  declared_value_currency?: string | null;
}

export interface BatchQuoteRowInput {
  to_city: string;
  weight_kg: string;
  quantity: number;
  width_cm: string;
  height_cm: string;
  depth_cm: string;
}

export interface BatchQuoteRowResult {
  index: number;
  quote_session_id: number | null;
  public_token: string | null;
  quotes: RateQuoteItem[];
  error: string | null;
}

export interface BatchOrderItem {
  id: number;
  status: string;
  recipient_name: string | null;
  to_city: string;
  carrier_name: string;
  tariff_name: string;
  price: string;
  currency: string;
  tracking_number: string | null;
  dispatch_error: string | null;
}

export interface Batch {
  id: number;
  mode: BatchMode;
  shipment_type: BatchShipmentType;
  from_city: string;
  orders_count: number;
  total_amount: string;
  currency: string;
  created_at: string;
  payment_reference: string;
  state: BatchState;
  amount_due: string;
  orders: BatchOrderItem[];
  // Общий забор у перевозчика: active / failed / skipped / cancelled; null — не создавался.
  carrier_pickup_number: string | null;
  carrier_pickup_status: "active" | "failed" | "skipped" | "cancelled" | null;
  carrier_pickup_error: string | null; // только в админке
}

export interface BatchListItem {
  id: number;
  orders_count: number;
  total_amount: string;
  currency: string;
  created_at: string;
  state: BatchState;
}

export interface BatchBankTransfer {
  payment_reference: string;
  amount: string;
  currency: string;
  orders_count: number;
  bank_details: {
    recipient_name: string;
    bank_name: string;
    iban: string;
    bin: string;
    knp: string;
    bik: string;
    kbe: string;
    purpose: string;
  };
}

/** Строка из Excel: значения по колонкам шаблона + коды ошибок по ячейкам. */
export interface ExcelRow {
  fields: Record<string, string | number>;
  errors: Record<string, "required" | "number" | "integer" | "tax_id" | "phone">;
}

export function quoteBatch(body: {
  from_city: string;
  shipment_type: BatchShipmentType;
  rows: BatchQuoteRowInput[];
}): Promise<{ rows: BatchQuoteRowResult[] }> {
  return apiRequest("/batches/quote", { method: "POST", body: JSON.stringify(body) });
}

export function createBatch(body: {
  mode: BatchMode;
  sender: BatchParty;
  pd_consent: boolean;
  rows: {
    quote_session_id: number;
    public_token: string;
    rate_quote_id: number;
    recipient: BatchParty;
    package: BatchPackage;
  }[];
}): Promise<Batch> {
  return apiRequest("/batches", { method: "POST", body: JSON.stringify(body) });
}

export const listBatches = (): Promise<BatchListItem[]> => apiRequest("/batches");
export const getBatch = (id: number): Promise<Batch> => apiRequest(`/batches/${id}`);

export function initiateBatchTransfer(id: number): Promise<BatchBankTransfer> {
  return apiRequest(`/batches/${id}/initiate-bank-transfer`, { method: "POST" });
}

export function uploadBatchProof(id: number, file: File, comment?: string): Promise<{ orders: number; message: string }> {
  const form = new FormData();
  form.append("file", file);
  if (comment) form.append("comment", comment);
  return apiFormDataRequest(`/batches/${id}/upload-proof`, form);
}

export function payBatchByContract(id: number): Promise<{ orders: number; message: string }> {
  return apiRequest(`/batches/${id}/pay-by-contract`, { method: "POST" });
}

export function parseBatchExcel(file: File): Promise<{ rows: ExcelRow[] }> {
  const form = new FormData();
  form.append("file", file);
  return apiFormDataRequest("/batches/parse-excel", form);
}

// ── Админка ───────────────────────────────────────────────────────────────────

export interface AdminBatchListItem {
  id: number;
  client: string;
  user_id: number;
  orders_count: number;
  total_amount: string;
  amount_due: string;
  currency: string;
  state: BatchState;
  payment_reference: string;
  created_at: string;
}

export interface AdminBatch extends Batch {
  client: string;
  user_id: number;
  proof: { file_url: string; file_name: string; comment: string | null; uploaded_at: string | null } | null;
}

export const adminListBatches = (state: "payment_under_review" | "all"): Promise<AdminBatchListItem[]> =>
  apiRequest(`/admin/batches?state=${state}`);
export const adminGetBatch = (id: number): Promise<AdminBatch> => apiRequest(`/admin/batches/${id}`);
export const adminApproveBatch = (id: number): Promise<{ approved: number }> =>
  apiRequest(`/admin/batches/${id}/approve`, { method: "POST" });
export const adminRejectBatch = (id: number, reason: string): Promise<{ rejected: number }> =>
  apiRequest(`/admin/batches/${id}/reject`, { method: "POST", body: JSON.stringify({ reason }) });
