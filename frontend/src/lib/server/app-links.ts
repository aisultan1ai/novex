/**
 * Universal Links (iOS) и App Links (Android) для мобильного приложения Novex.
 *
 * Ссылка на сайт открывается сразу в приложении, если оно установлено:
 *   /tracking?track=…, /kz/tracking?track=…       → экран отслеживания;
 *   /dashboard/orders/{id}, /kz/dashboard/orders/{id} → экран заказа (ссылки из писем).
 * Остальные страницы сайта открываются в браузере как обычно.
 *
 * Значения задаются переменными окружения контейнера frontend (runtime, без пересборки):
 *   APPLE_TEAM_ID             — Team ID из Apple Developer (10 символов);
 *   IOS_BUNDLE_IDS            — через запятую, по умолчанию kz.novex.app;
 *   ANDROID_PACKAGES          — через запятую, по умолчанию kz.novex.app;
 *   ANDROID_CERT_SHA256       — отпечатки ключа подписи через запятую
 *                               (Play Console → Целостность приложения → Подпись приложений).
 * Пока значения не заданы, файлы отдаются пустыми: сайт работает, приложение
 * просто не перехватывает ссылки.
 */

export const APP_LINK_PATHS = ["/tracking", "/kz/tracking", "/dashboard/orders/*", "/kz/dashboard/orders/*"];

function list(value: string | undefined, fallback: string[] = []): string[] {
  const items = (value ?? "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  return items.length ? items : fallback;
}

export function appleAppSiteAssociation(env: NodeJS.ProcessEnv = process.env) {
  const teamId = (env.APPLE_TEAM_ID ?? "").trim();
  const appIDs = teamId ? list(env.IOS_BUNDLE_IDS, ["kz.novex.app"]).map((id) => `${teamId}.${id}`) : [];
  return {
    applinks: {
      details: appIDs.length
        ? [
            {
              appIDs,
              components: APP_LINK_PATHS.map((path) => ({ "/": path })),
            },
          ]
        : [],
    },
  };
}

export function assetLinks(env: NodeJS.ProcessEnv = process.env) {
  const fingerprints = list(env.ANDROID_CERT_SHA256).map((fp) => fp.toUpperCase());
  if (!fingerprints.length) return [];
  return list(env.ANDROID_PACKAGES, ["kz.novex.app"]).map((packageName) => ({
    relation: ["delegate_permission/common.handle_all_urls"],
    target: {
      namespace: "android_app",
      package_name: packageName,
      sha256_cert_fingerprints: fingerprints,
    },
  }));
}

/** Оба файла Apple и Google забирают без редиректов, только JSON и только 200. */
export function wellKnownJson(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: {
      "Content-Type": "application/json",
      "Cache-Control": "public, max-age=3600",
    },
  });
}
