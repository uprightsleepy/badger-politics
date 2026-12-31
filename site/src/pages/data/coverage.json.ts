/** The About page's coverage table and check results as JSON, so a reader
 * can watch freshness per source instead of trusting one build date. */
import type { APIRoute } from "astro";
import { coverage, integrityChecks } from "../../lib/coverage";
import { meta } from "../../lib/db";

export const GET: APIRoute = () => {
  const m = meta();
  return new Response(
    JSON.stringify({
      imported_at: m.imported_at ?? null,
      data_through: m.data_through ?? null,
      sources: coverage(),
      integrity_checks: integrityChecks(),
    }, null, 1),
    { headers: { "Content-Type": "application/json" } },
  );
};
