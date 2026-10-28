import { apiFormDataRequest, apiRequest, ApiError } from "./client";

export { ApiError };

/* Заявки перевозчика на изменение тарифной сетки. */

/** Строка сетки. Числа-деньги и веса — строками (как отдаёт бэкенд, без потери точности). */
export interface TariffGridRow {
  zone: number;
  weight_from_kg: string;
  weight_to_kg: string | null;
  base_price: string;
  per_unit_price: string | null;
  per_unit_weight_kg: string | null;
  eta_days_min: number | null;
  eta_days_max: number | null;
}

export type TariffRequestStatus = "pending" | "approved" | "approved_with_changes" | "rejected" | "withdrawn";

export interface TariffRequest {
  id: number;
  carrier_id: number;
  service_id: number;
  service_name: string;
  status: TariffRequestStatus;
  base_rows: TariffGridRow[];
  proposed_rows: TariffGridRow[];
  applied_rows: TariffGridRow[] | null;
  effective_from: string;
  applied_from: string | null;
  carrier_comment: string | null;
  admin_comment: string | null;
  created_at: string | null;
  reviewed_at: string | null;
}

export interface AdminTariffRequest extends TariffRequest {
  carrier_name: string;
  current_rows: TariffGridRow[] | null;
  conflict: boolean;
}

// ── Перевозчик ────────────────────────────────────────────────────────────────

export const getTariffRequestSettings = (): Promise<{ can_request: boolean }> =>
  apiRequest("/carrier/tariff-requests/settings");

export const getCurrentGrid = (serviceId: number): Promise<{ rows: TariffGridRow[] }> =>
  apiRequest(`/carrier/tariff-requests/current?service_id=${serviceId}`);

export const listMyTariffRequests = (): Promise<TariffRequest[]> => apiRequest("/carrier/tariff-requests");

export function createTariffRequest(body: {
  service_id: number;
  effective_from: string;
  rows: TariffGridRow[];
  comment: string | null;
}): Promise<TariffRequest> {
  return apiRequest("/carrier/tariff-requests", { method: "POST", body: JSON.stringify(body) });
}

export const withdrawTariffRequest = (id: number): Promise<TariffRequest> =>
  apiRequest(`/carrier/tariff-requests/${id}/withdraw`, { method: "POST" });

export function parseGridExcel(file: File): Promise<{ rows: TariffGridRow[] }> {
  const form = new FormData();
  form.append("file", file);
  return apiFormDataRequest("/carrier/tariff-requests/parse-excel", form);
}

// ── Админка ───────────────────────────────────────────────────────────────────

export function adminListTariffRequests(f: { status?: TariffRequestStatus; carrier_id?: number } = {}): Promise<AdminTariffRequest[]> {
  const q = new URLSearchParams();
  if (f.status) q.set("status", f.status);
  if (f.carrier_id) q.set("carrier_id", String(f.carrier_id));
  const s = q.toString();
  return apiRequest(`/admin/tariff-requests${s ? `?${s}` : ""}`);
}

export function adminApproveTariffRequest(
  id: number,
  body: { rows?: TariffGridRow[] | null; effective_from?: string | null; comment?: string | null; force?: boolean },
): Promise<AdminTariffRequest> {
  return apiRequest(`/admin/tariff-requests/${id}/approve`, { method: "POST", body: JSON.stringify(body) });
}

export const adminRejectTariffRequest = (id: number, comment: string): Promise<AdminTariffRequest> =>
  apiRequest(`/admin/tariff-requests/${id}/reject`, { method: "POST", body: JSON.stringify({ comment }) });
