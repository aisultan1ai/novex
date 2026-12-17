import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { setRequestLocale } from "next-intl/server";

import LegalPage from "@/components/layout/LegalPage";
import { renderMarkdown } from "@/lib/markdown";
import { fetchLegalDocument, formatLegalDate } from "@/lib/server/legal";

type Props = { params: Promise<{ locale: string }> };

// Текст берётся из БД при запросе. Без этого Next собирает страницу во время
// `next build`, когда backend недоступен, и запекает 404: первый посетитель
// после каждого деплоя видел «Страница не найдена». Ответ backend всё равно
// кэшируется на 60 сек (revalidate в fetchLegalDocument).
export const dynamic = "force-dynamic";

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { locale } = await params;
  const doc = await fetchLegalDocument("terms", locale);
  return {
    title: doc?.title ?? (locale === "kk" ? "Пайдалану шарттары" : "Условия использования"),
    description:
      locale === "kk"
        ? "Novex сервисінің пайдалану шарттары."
        : "Пользовательское соглашение сервиса Novex: оформление, оплата и отмена заказов.",
    alternates: { canonical: "/terms" },
  };
}

export default async function TermsPage({ params }: Props) {
  const { locale } = await params;
  setRequestLocale(locale);
  const doc = await fetchLegalDocument("terms", locale);
  if (!doc) notFound();
  return (
    <LegalPage title={doc.title} updatedAt={formatLegalDate(doc.updated_at, locale)}>
      {renderMarkdown(doc.body)}
    </LegalPage>
  );
}
