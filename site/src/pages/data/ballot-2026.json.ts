/** Per-district ballot lookup for the address-first view on /elections/2026/.
 *
 * The election page lists every statewide office and every legislative
 * seat, which is the complete record but not what one voter is looking
 * for. This lets the page answer "what is on *my* ballot" from the
 * district already saved in the reader's browser, with no account and
 * nothing sent anywhere.
 *
 * Only Approve-status filings are listed as candidates: a filing the
 * Elections Commission has not approved is not yet on a ballot, and
 * showing it as though it were would be wrong.
 */
import type { APIRoute } from "astro";
import { races2026, election2026For as electionFor, statewideRaces, ballotPhase, writeInPending } from "../../lib/db";
import { personSlug } from "../../lib/format";
import { ballotStatus, seatOffice, writeInSentence } from "../../lib/ballot";
import type { Ballot, Race } from "../../lib/wire";

export const GET: APIRoute = () => {
  const assembly: Ballot["assembly"] = {};
  const senate: Ballot["senate"] = {};

  for (const p of races2026()) {
    const e = electionFor(p.id);
    if (!e || e.cycle_year !== 2026 || p.district == null) continue;
    const { kind } = ballotStatus(e);
    if (kind === "none" || kind === "future") continue; // excluded above; narrows the type
    const race: Race = {
      district: p.district,
      onBallot: true, // every race listed is on this cycle's ballot
      incumbent: { name: p.name, party: p.party, slug: personSlug(p.id) },
      incumbentRunning: kind === "on-ballot",
      incumbentStatus: kind,
      candidates: (e.opponents ?? [])
        .filter((o) => o.ballot_status !== "Deny")
        .map((o) => ({ name: o.name, party: o.party })),
    };
    const pending = writeInPending(seatOffice(p.chamber, p.district));
    if (pending.length) race.writeIn = writeInSentence(pending);
    (p.chamber === "upper" ? senate : assembly)[String(p.district)] = race;
  }

  // Every voter in the state sees these, whatever their district.
  const statewide = statewideRaces()
    .filter((r) => r.ballot_status === "Approve")
    .reduce<Ballot["statewide"]>((acc, r) => {
      (acc[r.office] ??= []).push({ name: r.candidate, party: r.party });
      return acc;
    }, {});

  const ballot: Ballot = { phase: ballotPhase(), assembly, senate, statewide };
  return new Response(JSON.stringify(ballot), {
    headers: { "Content-Type": "application/json" },
  });
};
