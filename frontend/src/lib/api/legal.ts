import { apiRequest } from "./client";

export interface LegalDocument {
  slug: string;
  title_ru: string;
  title_kk: string;
  body_ru: string;
  body_kk: string;
  updated_at: string;
}

export interface LegalDocumentUpdate {
  title_ru: string;
  title_kk: string;
  body_ru: string;
  body_kk: string;
}

export interface PublicLegalDocument {
  slug: string;
  title: string;
  body: string;
  updated_at: string;
}

export const listLegalDocuments = (): Promise<LegalDocument[]> =>
  apiRequest("/admin/legal");

export const getLegalDocument = (slug: string): Promise<LegalDocument> =>
  apiRequest(`/admin/legal/${slug}`);

export const updateLegalDocument = (
  slug: string,
  body: LegalDocumentUpdate,
): Promise<LegalDocument> =>
  apiRequest(`/admin/legal/${slug}`, { method: "PUT", body: JSON.stringify(body) });

export const getPublicLegalDocument = (slug: string): Promise<PublicLegalDocument> =>
  apiRequest(`/legal/${slug}`);
