/** The catalog of sources behind the site, each with the newest date its
 * own records carry. The database build time is deliberately not a
 * per-source fact; About prints it once. Every reader degrades to "none"
 * on an older snapshot instead of failing the build. */
import { hasTable, once, prep } from "./connection.ts";
import { CURRENT_MAP, localBodies, meta, sittingPeople, usesLegiscan } from "./db.ts";
import { fmtDate } from "./format.ts";

export type SourceState = "current" | "retained" | "fixed" | "none";
export interface Source {
  id: string; name: string; publisher: string; url: string; holds: string;
  through: string | null; throughLabel: string;
  count: number; countLabel: string;
  state: SourceState; stateNote?: string;
  /** The About section that explains how these records are handled. */
  anchor: string;
}

const maxOf = (table: string, expr: string, ...params: unknown[]): string | null => {
  if (!hasTable(table)) return null;
  const row = prep(`SELECT MAX(${expr}) AS v FROM ${table}`).get(...params) as { v: string | number | null };
  return row.v == null ? null : String(row.v);
};
const countOf = (table: string, where = "", ...params: unknown[]): number =>
  hasTable(table) ? (prep(`SELECT COUNT(*) AS n FROM ${table} ${where}`).get(...params) as { n: number }).n : 0;
const day = (iso: string | null): string | null => (iso ? iso.slice(0, 10) : null);

type Draft = Omit<Source, "state" | "throughLabel"> & { state?: SourceState; throughLabel?: string };
const source = (d: Draft): Source => {
  const state = d.state ?? (d.count > 0 || d.through ? "current" : "none");
  return {
    throughLabel: "Records through",
    ...d,
    state,
    stateNote: d.stateNote ?? (state === "none" ? "No records in this build." : undefined),
  };
};

const WEC_TABLES = ["election_history", "statewide_history", "judicial_history", "referendum_history"];

export const coverage = once((): Source[] => {
  const m = meta();
  const built = day(m.imported_at ?? null);
  const retained = m.finance_retained_as_of;
  const census = m.census_acs ? (JSON.parse(m.census_acs) as { acs_year: number; map_year: number }) : null;
  const wecYear = Math.max(0, ...WEC_TABLES.map((t) => Number(maxOf(t, "year") ?? 0)));
  const list: Source[] = [
    source({
      id: "legislature", name: "Wisconsin Legislature", anchor: "#bills",
      publisher: "Wisconsin Legislature, docs.legis.wisconsin.gov", url: "https://docs.legis.wisconsin.gov",
      holds: "Bills, their actions, roll calls, committees and the subject index.",
      through: m.data_through ?? null, count: countOf("bills", "WHERE source != 'legiscan'"), countLabel: "bills",
    }),
    source({
      id: "roster", name: "Legislator roster and contacts", anchor: "#lawmakers",
      publisher: "Wisconsin Legislature and the Open States people repository", url: "https://docs.legis.wisconsin.gov/2025/legislators",
      holds: "Who serves now, their districts, terms and Capitol office contacts; re-fetched whole on every pull.",
      through: built, throughLabel: "Roster as of", count: sittingPeople().length, countLabel: "sitting members",
    }),
    source({
      id: "hearings", name: "Committee hearing notices", anchor: "#bills",
      publisher: "Wisconsin Legislature", url: "https://docs.legis.wisconsin.gov/feed/committee",
      holds: "Scheduled and past public hearings with the bills on each agenda.",
      through: day(maxOf("hearings", "date")), count: countOf("hearings"), countLabel: "hearings",
    }),
    source({
      id: "wec", name: "Wisconsin Elections Commission", anchor: "#districts",
      publisher: "Wisconsin Elections Commission", url: "https://elections.wi.gov",
      holds: "Candidate lists, ballot status and certified results for state, statewide, judicial and referendum contests.",
      through: wecYear ? String(wecYear) : null, throughLabel: "Certified results through",
      count: WEC_TABLES.reduce((n, t) => n + countOf(t), 0), countLabel: "certified result rows",
    }),
    source({
      id: "cfis", name: "Wisconsin Ethics Commission", anchor: "#money",
      publisher: "Wisconsin Ethics Commission, campaignfinance.wi.gov", url: "https://campaignfinance.wi.gov",
      holds: "Itemized contributions to state lawmakers' committees, grouped by the Commission's entity id.",
      through: day(maxOf("contributions", "date")), count: countOf("contributions"), countLabel: "contributions",
      ...(retained ? {
        state: "retained" as const,
        stateNote: `Retained from ${fmtDate(retained)}; the Commission's feed is not being re-pulled while newer changes are reviewed.`,
      } : {}),
    }),
    source({
      id: "state-campaigns", name: "Statewide and congressional campaign money", anchor: "#money",
      publisher: "Wisconsin Ethics Commission", url: "https://campaignfinance.wi.gov",
      holds: "Receipts and spending of curated statewide and congressional campaigns.",
      through: day(maxOf("state_campaign_transactions", "date")), count: countOf("state_campaign_transactions"), countLabel: "transactions",
    }),
    source({
      id: "fec", name: "Federal Election Commission", anchor: "#congress",
      publisher: "FEC", url: "https://www.fec.gov",
      holds: "Two-year financial summaries for Wisconsin's members of Congress.",
      through: day(maxOf("federal_finance_coverage", "fetched_at")), throughLabel: "Retrieved",
      count: countOf("federal_finance_coverage"), countLabel: "member summaries",
    }),
    source({
      id: "congress", name: "Congressional roll calls", anchor: "#congress",
      publisher: "U.S. Senate and House Clerk", url: "https://clerk.house.gov/Votes",
      holds: "Floor votes by Wisconsin's senators and representatives.",
      through: day(maxOf("federal_votes", "date")), count: countOf("federal_votes"), countLabel: "roll calls",
    }),
    ...localBodies().map((b) => {
      const cov = m[`local_coverage_${b.tenant}`]
        ? (JSON.parse(m[`local_coverage_${b.tenant}`]) as { since: number; start_date?: string; pending_meetings: number })
        : null;
      const profiles = m[`local_profiles_${b.tenant}`]
        ? (JSON.parse(m[`local_profiles_${b.tenant}`]) as { state: string })
        : null;
      const notes = [
        cov ? `Coverage starts ${cov.start_date ? fmtDate(cov.start_date) : `in ${cov.since}`}.` : null,
        cov && cov.pending_meetings > 0 ? `${cov.pending_meetings.toLocaleString()} listed meetings await collection.` : null,
        profiles?.state === "retained" ? "Profile details come from previously collected records." : null,
      ].filter((n): n is string => !!n);
      return source({
        id: `local:${b.tenant}`, name: `${b.city} ${b.name}`, anchor: "#councils",
        publisher: `City of ${b.city}`, url: b.insite_url,
        holds: "Meeting roll calls, attendance and recorded votes as the clerk publishes them.",
        through: day(maxOf("local_events", "CASE WHEN tenant = ? THEN date END", b.tenant)),
        count: countOf("local_events", "WHERE tenant = ?", b.tenant), countLabel: "meetings",
        ...(profiles?.state === "retained" ? { state: "retained" as const } : {}),
        ...(notes.length ? { stateNote: notes.join(" ") } : {}),
      });
    }),
    source({
      id: "census", name: "Census Bureau", anchor: "#districts",
      publisher: "U.S. Census Bureau, American Community Survey", url: "https://www.census.gov/programs-surveys/acs",
      holds: "Population, age, income, education and housing for every legislative district.",
      through: census ? String(census.acs_year) : null, throughLabel: "ACS 5-year release",
      count: countOf("district_demographics", "WHERE map_year = ?", CURRENT_MAP), countLabel: "district figures",
      state: census ? "fixed" : "none",
      stateNote: census
        ? `A fixed release on the ${census.map_year} district map; it changes only when a new release is adopted.`
        : "No records in this build.",
    }),
    source({
      id: "courts", name: "Court challenges", anchor: "#bills",
      publisher: "CourtListener dockets", url: "https://www.courtlistener.com",
      holds: "Docket facts for curated court challenges to enacted acts.",
      through: day(maxOf("court_challenges", "date_last_filing")), throughLabel: "Latest filing",
      count: countOf("court_challenges"), countLabel: "cases",
    }),
    source({
      id: "executive-orders", name: "Governors' executive orders", anchor: "#bills",
      publisher: "Wisconsin Legislature document archive", url: "https://docs.legis.wisconsin.gov/document/executiveorders",
      holds: "Every executive order the archive lists, by governor.",
      through: maxOf("executive_orders", "year"), throughLabel: "Through", count: countOf("executive_orders"), countLabel: "orders",
    }),
  ];
  if (usesLegiscan()) {
    list.push(source({
      id: "legiscan", name: "LegiScan", anchor: "#bills",
      publisher: "LegiScan, CC BY 4.0", url: "https://legiscan.com/WI",
      holds: "A few bill records the Legislature's site did not yield; shown on pages, never in the API or downloads.",
      through: day(maxOf("bills", "CASE WHEN source = 'legiscan' THEN latest_action_date END")),
      count: countOf("bills", "WHERE source = 'legiscan'"), countLabel: "bills",
    }));
  }
  return list;
});

export const sourceById = (id: string): Source | undefined => coverage().find((s) => s.id === id);

/** Years stay years; dates get the site's date format. */
export const shownThrough = (s: Source): string | null =>
  s.through == null ? null : /^\d{4}$/.test(s.through) ? s.through : fmtDate(s.through);

export interface CheckResult { name: string; label: string; ok: boolean; issues: number }
export interface Integrity { checkedAt: string; passed: boolean; checks: CheckResult[] }

/** Plain-language versions of pipeline/importer/checks.py, keyed by check name. */
export const CHECK_LABELS: Record<string, string> = {
  vote_counts: "Every roll call's yes and no tallies equal the member-by-member records exactly.",
  bill_counts: "No session has lost more than 2% of the bills a previous build held.",
  referential_integrity: "Every vote, sponsor, committee seat, contribution and term points at a record that exists.",
  results: "Certified results have one row per candidate, 99 Assembly seats, the right Senate cycle, and sums within the ballots cast.",
  federal: "Senate tallies recount, there are exactly two Wisconsin senators, and the House rows are Wisconsin-only.",
  local: "Every council vote, roll call and membership resolves to a listed member, meeting and seat.",
  campaign_finance: "Federal summaries have coverage, amounts are whole cents, and every state-campaign row traces to a committee.",
  ballot: "After the primary, at most one candidate per party per race, with the Commission's ballot overlay present.",
  congress: "The Commission's House incumbents match the federal roster.",
  court_challenges: "Stored court cases equal the curated list of challenges to enacted acts.",
  executive_orders: "Executive orders are present, link to the official archive, and fall within each governor's tenure.",
  demographics: "Every district has every Census figure with its margin of error, inside plausible bounds.",
};

export const integrityChecks = once((): Integrity | null => {
  const raw = meta().integrity_checks;
  if (!raw) return null;
  try {
    const doc = JSON.parse(raw) as {
      checked_at?: unknown; passed?: unknown; checks?: Record<string, { ok?: unknown; issues?: unknown }>;
    };
    if (typeof doc.checked_at !== "string" || typeof doc.passed !== "boolean" || !doc.checks) return null;
    return {
      checkedAt: doc.checked_at,
      passed: doc.passed,
      checks: Object.entries(doc.checks).map(([name, r]) => ({
        name, label: CHECK_LABELS[name] ?? name, ok: r?.ok === true, issues: Number(r?.issues ?? 0),
      })),
    };
  } catch {
    return null;
  }
});
