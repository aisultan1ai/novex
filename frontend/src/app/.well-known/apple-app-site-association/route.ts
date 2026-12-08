import { appleAppSiteAssociation, wellKnownJson } from "@/lib/server/app-links";

// Значения читаются из окружения при каждом запросе (а не при сборке).
export const dynamic = "force-dynamic";

export function GET() {
  return wellKnownJson(appleAppSiteAssociation());
}
