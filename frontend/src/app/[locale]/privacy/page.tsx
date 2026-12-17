import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { setRequestLocale } from "next-intl/server";

import LegalPage from "@/components/layout/LegalPage";
import { renderMarkdown } from "@/lib/markdown";
import { fetchLegalDocument, formatLegalDate } from "@/lib/server/legal";

type Props = { params: Promise<{ locale: string }> };

// См. terms/page.tsx: без этого при сборке запекается 404.
export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { locale } = await params;
  const doc = await fetchLegalDocument("privacy", locale);
  return {
    title: doc?.title ?? (locale === "kk" ? "Құпиялылық саясаты" : "Политика конфиденциальности"),
    description:
      locale === "kk"
        ? "Novex пайдаланушылардың дербес деректерін қалай жинайды, пайдаланады және қорғайды."
        : "Как Novex собирает, использует и защищает персональные данные пользователей.",
    alternates: { canonical: "/privacy" },
  };
}

export default async function PrivacyPage({ params }: Props) {
  const { locale } = await params;
  setRequestLocale(locale);
  const doc = await fetchLegalDocument("privacy", locale);
  if (!doc) notFound();
  return (
    <LegalPage title={doc.title} updatedAt={formatLegalDate(doc.updated_at, locale)}>
      {renderMarkdown(doc.body)}
    </LegalPage>
  );
}
