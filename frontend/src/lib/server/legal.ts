import "server-only";

export interface PublicLegalDocument {
  slug: string;
  title: string;
  body: string;
  updated_at: string;
}

// Серверный fetch юр. документа. На клиенте для этого есть
// `getPublicLegalDocument` из lib/api/legal.ts, но страницы `/terms` и
// `/privacy` — серверные компоненты (это даёт SSR для SEO), а относительный
// `/api/v1/...` на сервере не работает, нужен абсолютный URL. Поэтому ходим
// на backend напрямую по BACKEND_URL — тот же env, что использует rewrite в
// next.config.ts.
export async function fetchLegalDocument(
  slug: string,
  locale: string,
): Promise<PublicLegalDocument | null> {
  const base = process.env.BACKEND_URL ?? "http://localhost:8000";
  try {
    const res = await fetch(`${base}/api/v1/legal/${slug}`, {
      headers: { "X-Locale": locale },
      // Админ правит документ редко; минуты кеша достаточно, чтобы
      // изменения появились на сайте без лишней нагрузки на БД.
      next: { revalidate: 60 },
    });
    if (!res.ok) return null;
    return (await res.json()) as PublicLegalDocument;
  } catch {
    return null;
  }
}

/** "2026-11-04T10:30:00" → "4 ноября 2026 г." / "2026 жылғы 4 қараша". */
export function formatLegalDate(iso: string, locale: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  try {
    return new Intl.DateTimeFormat(locale === "kk" ? "kk-KZ" : "ru-RU", {
      day: "numeric",
      month: "long",
      year: "numeric",
    }).format(d);
  } catch {
    return iso.slice(0, 10);
  }
}
