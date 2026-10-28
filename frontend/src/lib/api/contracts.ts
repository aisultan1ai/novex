import { apiRequest, ApiError } from "./client";

export { ApiError };

export type ContractStatus = "active" | "suspended";
export type ChargeStatus = "unpaid" | "paid" | "cancelled" | "refund_pending";

export interface Contract {
  id: number;
  user_id: number;
  contract_number: string;
  contract_date: string;
  valid_until: string | null;
  payment_terms_days: number | null;
  status: ContractStatus;
  comment: string | null;
  /** Договор действует сегодня — по нему можно оформить заказ. */
  usable: boolean;
  /** Неоплаченные начисления (строка-деньги, например "12500.00"). */
  debt: string;
  debt_count: number;
}

export interface MyContract {
  contract: Omit<Contract, "usable" | "debt" | "debt_count"> | null;
  usable: boolean;
  debt: string;
  debt_count: number;
}

// ── Клиент ────────────────────────────────────────────────────────────────────

export function getMyContract(): Promise<MyContract> {
  return apiRequest<MyContract>("/contracts/me");
}

export function payByContract(orderId: number | string): Promise<{ order_id: number; status: string; message: string }> {
  return apiRequest(`/payments/orders/${orderId}/pay-by-contract`, { method: "POST" });
}

// ── Админка ───────────────────────────────────────────────────────────────────

export interface ContractPayload {
  contract_number: string;
  contract_date: string;
  valid_until: string | null;
  payment_terms_days: number | null;
  status: ContractStatus;
  comment: string | null;
}

export interface ContractListItem extends Contract {
  client: string;
  email: string;
}

export interface ContractCharge {
  id: number;
  order_id: number;
  user_id: number;
  client: string;
  created_at: string;
  amount: string;
  currency: string;
  status: ChargeStatus;
  settlement_id: number | null;
  paid_at: string | null;
  route: string;
  carrier: string;
  order_status: string;
  tracking_number: string | null;
}

export interface ChargesPage {
  items: ContractCharge[];
  total: number;
  page: number;
  size: number;
  pages: number;
  totals: Record<ChargeStatus, string>;
}

export interface ChargesFilter {
  user_id?: number;
  date_from?: string;
  date_to?: string;
  status?: ChargeStatus;
  page?: number;
  size?: number;
}

export interface Settlement {
  id: number;
  user_id: number;
  period_from: string | null;
  period_to: string | null;
  total_amount: string;
  currency: string;
  charges_count: number;
  payment_reference: string | null;
  paid_on: string;
  comment: string | null;
  created_at: string | null;
}

export function chargesQuery(f: ChargesFilter): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(f)) {
    if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  }
  return p.toString();
}

export function getCustomerContract(userId: number): Promise<{ contract: Contract | null }> {
  return apiRequest(`/admin/contracts/customers/${userId}`);
}

export function saveCustomerContract(userId: number, payload: ContractPayload): Promise<{ contract: Contract }> {
  return apiRequest(`/admin/contracts/customers/${userId}`, { method: "PUT", body: JSON.stringify(payload) });
}

export function listContracts(): Promise<ContractListItem[]> {
  return apiRequest("/admin/contracts");
}

export function listCharges(f: ChargesFilter): Promise<ChargesPage> {
  const q = chargesQuery(f);
  return apiRequest(`/admin/contracts/charges${q ? `?${q}` : ""}`);
}

export function createSettlement(payload: {
  user_id: number;
  charge_ids: number[];
  paid_on: string;
  payment_reference?: string | null;
  comment?: string | null;
  period_from?: string | null;
  period_to?: string | null;
}): Promise<Settlement> {
  return apiRequest("/admin/contracts/settlements", { method: "POST", body: JSON.stringify(payload) });
}

export function listSettlements(userId?: number): Promise<Settlement[]> {
  return apiRequest(`/admin/contracts/settlements${userId ? `?user_id=${userId}` : ""}`);
}
