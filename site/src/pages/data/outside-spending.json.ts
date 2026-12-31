import { independentExpenditures } from "../../lib/db";
/** Only fields already displayed on the public filing pages; no donor records. */
export function GET() {
  return new Response(JSON.stringify(independentExpenditures(100000)), {headers: {"Content-Type": "application/json"}});
}
