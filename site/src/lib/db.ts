/** Build-time SQLite access. BUILD_SESSIONS selects session IDs, defaults
 * to the current biennium, or accepts `all` for the complete history. */
import { hasTable, memoBy, once, prep } from "./connection.ts";
import { OPEN_END, OPEN_START } from "./sentinels.ts";
import type { MoneyBounds } from "./money-periods.ts";
import { subjectDisplay, subjectSlug } from "./subjects.ts";
import { voteChar } from "./agreement.ts";

/** Source action dates, never the timestamp of the static build. */
export const billSitemapDates = once((): Map<string, string> => {
  const rows = prep("SELECT session_id, identifier, latest_action_date FROM bills" +
    " WHERE source != 'legiscan' AND latest_action_date IS NOT NULL").all() as
    { session_id: string; identifier: string; latest_action_date: string }[];
  return new Map(rows.map((r) => {
    const date = r.latest_action_date;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date) ||
        !Number.isFinite(Date.parse(date)) || new Date(date).toISOString().slice(0, 10) !== date) {
      throw new Error(`Invalid bill action date: ${r.session_id}/${r.identifier}`);
    }
    return [`/bills/${r.session_id}/${r.identifier.replace(/\s+/g, "").toLowerCase()}/`, date];
  }));
});

export interface Activity {
  id: string; date: string; kind: "State" | "Congress" | "Councils";
  title: string; detail: string; href: string; source: string | null;
  session_id?: string; identifier?: string;
}

/** Group related actions by bill and day; dates describe events, never imports.
 * Campaign transactions deliberately have a separate reader and page. */
export const governmentActivity = memoBy((through: string): Activity[] => {
  const sessions = builtSessions().map((s) => s.id);
  const rows: Activity[] = sessions.length ? (prep(`
    SELECT 'bill:' || b.id || ':' || substr(a.date,1,10) AS id,
      substr(a.date,1,10) AS date, 'State' AS kind, b.session_id, b.identifier,
      b.identifier || ': ' || COALESCE(b.title,'Bill action') AS title,
      group_concat(DISTINCT a.description) AS detail,
      '/bills/' || b.session_id || '/' || lower(replace(b.identifier,' ','')) || '/' AS href,
      CASE WHEN b.source='legiscan' OR MAX(a.source='legiscan') THEN 'legiscan' ELSE b.source END AS source
    FROM (
      SELECT bill_id,date,description,NULL AS source FROM actions
      UNION ALL
      SELECT bill_id,date,COALESCE(motion,'Vote') || ': ' || COALESCE(result,'Result not recorded')
        || ' — ' || COALESCE(yes_count,'not recorded') || ' yes, ' || COALESCE(no_count,'not recorded') || ' no', source
      FROM vote_events
    ) a JOIN bills b ON b.id=a.bill_id
    WHERE b.session_id IN (${sessions.map(() => '?').join(',')})
      AND length(a.date)>=10 AND substr(a.date,1,10)<=?
    GROUP BY b.id, substr(a.date,1,10)`).all(...sessions, through) as Activity[]) : [];
  if (hasTable('federal_votes')) rows.push(...prep(`
    SELECT 'federal:' || id AS id, substr(date,1,10) AS date, 'Congress' AS kind,
      CASE lower(chamber) WHEN 'house' THEN 'House' WHEN 'senate' THEN 'Senate' ELSE chamber END
        || ' Roll Call ' || number || ': ' || COALESCE(title,question,'Vote') AS title,
      COALESCE(result,'Result not recorded') || ' — ' || yeas || ' yeas, ' || nays || ' nays' AS detail,
      source_url AS href, NULL AS source
    FROM federal_votes v WHERE substr(date,1,10)<=? AND v.id IN
      (SELECT DISTINCT vote_id FROM federal_vote_records WHERE state='WI')
    `).all(through) as Activity[]);
  if (hasTable('local_events')) rows.push(...prep(`
    SELECT 'local:' || e.tenant || ':' || e.event_id AS id,
      substr(e.date,1,10) AS date, 'Councils' AS kind,
      b.city || ': Council Meeting Record' AS title,
      'Minutes: ' || COALESCE(e.minutes_status,'status not recorded') AS detail,
      e.insite_url AS href, NULL AS source
    FROM local_events e JOIN local_bodies b ON b.tenant=e.tenant
    WHERE substr(e.date,1,10)<=?`).all(through) as Activity[]);
  return rows.sort((a,b) => b.date.localeCompare(a.date) || a.id.localeCompare(b.id));
});

/** Recipient/day summaries only: no individual identity leaves this query. */
export const recentCampaignReceipts = (through: string) => prep(`
  SELECT c.date, c.committee_entity_id, p.name, COUNT(*) AS count, SUM(c.amount) AS amount
  FROM contributions c JOIN people p ON p.id=c.person_id
  WHERE length(c.date)=10 AND c.date<=?
  GROUP BY c.date,c.committee_entity_id,c.person_id
  ORDER BY c.date DESC,c.committee_entity_id,c.person_id LIMIT 100
`).all(through) as { date: string; committee_entity_id: number; name: string; count: number; amount: number }[];

/** Recent recipient/day totals; donor identities never enter the public home data. */
export const campaignReceiptDays = (personId: string, through: string) => prep(`
  SELECT date, committee_entity_id, COUNT(*) AS count, SUM(amount) AS amount
  FROM contributions WHERE person_id=? AND length(date)=10 AND date<=?
  GROUP BY date,committee_entity_id ORDER BY date DESC,committee_entity_id LIMIT 30
`).all(personId, through) as { date: string; committee_entity_id: number; count: number; amount: number }[];

export const sponsoredActivity = (personId: string, through: string) => {
  const sessions = builtSessions().map((s) => s.id);
  if (!sessions.length) return [];
  return prep(`SELECT b.* FROM bills b WHERE b.id IN
    (SELECT s.bill_id FROM sponsorships s WHERE s.person_id=?)
    AND COALESCE(b.source,'')!='legiscan' AND b.session_id IN (${sessions.map(() => '?').join(',')})
    AND length(b.latest_action_date)>=10 AND substr(b.latest_action_date,1,10)<=?
    ORDER BY b.latest_action_date DESC,b.id LIMIT 20`).all(personId,...sessions,through) as Bill[];
};

export interface Session {
  id: string;
  identifier: string;
  name: string | null;
  data_quality: string | null;
}
export interface Bill {
  id: string;
  session_id: string;
  identifier: string;
  title: string | null;
  chamber: string | null;
  classification: string | null;
  status: string | null;
  latest_action_date: string | null;
  latest_action_desc: string | null;
  text_url: string | null;
  lrb_analysis: string | null;
  died_without_hearing: number;
  committee_at_death: string | null;
  committee_chamber_at_death: string | null;
  committee_chair_at_death: string | null;
  /** Where the row came from: "openstates" (the Legislature's own
   * pages), "manual", or "legiscan" (shown with credit, never exported;
   * see lib/legiscan). */
  source: string | null;
}
export interface Person {
  id: string;
  name: string;
  party: string | null;
  current_role: string | null;
  chamber: string | null;
  district: number | null;
  image_url: string | null;
  email: string | null;
  office_phone: string | null;
  office_address: string | null;
  contact_url: string | null;
}

/** ORDER BY terms for "AB 2" before "AB 10": the prefix, then the number
 * as an integer (text puts AB 10 and AB 100 ahead of AB 2). */
const billNumberOrder = (t: string, dir = "") =>
  `substr(${t}.identifier, 1, instr(${t}.identifier, ' ') - 1) ${dir},
   CAST(substr(${t}.identifier, instr(${t}.identifier, ' ') + 1) AS INTEGER) ${dir}`;

/** A member's vote row is LegiScan's if its roll call (e) or its bill (b)
 * came from there; pages credit those (lib/legiscan). */
const ROW_SOURCE =
  "CASE WHEN 'legiscan' IN (e.source, b.source) THEN 'legiscan' ELSE e.source END AS source";

// order by real start (first recorded action), newest first: special-session
// ids like '2013s-oct' would otherwise sort alphabetically, not by month
export const allSessions = once(
  (): Session[] =>
    prep(
      `SELECT s.*, (SELECT MIN(a.date) FROM actions a JOIN bills b ON b.id = a.bill_id
         WHERE b.session_id = s.id) AS first_action
       FROM sessions s ORDER BY first_action DESC, s.id DESC`,
    ).all() as Session[],
);

// BUILD_SESSIONS cannot change mid-build
export const builtSessions = once((): Session[] => {
  const env = process.env.BUILD_SESSIONS ?? "2025,2026s1";
  const sessions = allSessions();
  if (env === "all") return sessions;
  const wanted = new Set(env.split(",").map((s) => s.trim()));
  return sessions.filter((s) => wanted.has(s.id));
});

// one query serves every page's layout
export const meta = once(
  (): Record<string, string> =>
    Object.fromEntries(
      (prep("SELECT key, value FROM meta").all() as { key: string; value: string }[]).map(
        (r) => [r.key, r.value],
      ),
    ),
);

/** The bill's officially declared companions: the same legislation
 * introduced in the other chamber. The edge comes from docs.legis's own
 * "See Also" cross-reference, never from matching titles -- 2025's AB 1
 * pairs with SB 18, which title-matching would have gotten wrong. The
 * table only exists after enrichment, so absence degrades to "no
 * companions" rather than a build failure. */
export const companionsFor = (billId: string) => {
  if (!hasTable("bill_companions")) return [];
  return prep(
      `SELECT b.id, b.identifier, b.session_id, b.status, bc.source_url
       FROM bill_companions bc JOIN bills b ON b.id = bc.companion_bill_id
       WHERE bc.bill_id = ? ORDER BY b.identifier`,
    )
    .all(billId) as {
    id: string; identifier: string; session_id: string; status: string | null;
    source_url: string;
  }[];
};

/** Wisconsin's federal delegation and the U.S. Senate roll calls, from
 * the senate.gov XML the pipeline mirrors. The tables are an enrichment:
 * when they are absent (an older snapshot), everything degrades to empty
 * and the federal pages simply do not build. */
const hasFederal = () => hasTable("federal_members");

export interface FederalMember {
  bioguide: string; lis_id: string | null; name: string; slug: string;
  party: string; chamber: string; district: number | null;
  term_start: string; term_end: string;
}
export const federalMembers = (): FederalMember[] =>
  hasFederal()
    ? (prep("SELECT * FROM federal_members ORDER BY chamber DESC, district").all() as FederalMember[])
    : [];

export interface FederalFinance {
  candidate_id: string; cycle: number; fetched_at: string; coverage_end: string | null;
  receipts: number | null; disbursements: number | null; cash_end: number | null;
  debts: number | null; individual_contributions: number | null;
  committee_contributions: number | null; party_contributions: number | null;
  candidate_contributions: number | null; transfers_in: number | null;
  transfers_out: number | null; individual_refunds: number | null; committee_refunds: number | null;
}

export const federalMoneyFor = (bioguide: string): FederalFinance[] =>
  hasTable("federal_finance_coverage") ? prep(`
    SELECT c.candidate_id, c.cycle, c.fetched_at, f.coverage_end,
           f.receipts, f.disbursements, f.cash_end, f.debts, f.individual_contributions,
           f.committee_contributions, f.party_contributions, f.candidate_contributions,
           f.transfers_in, f.transfers_out, f.individual_refunds, f.committee_refunds
    FROM federal_finance_coverage c LEFT JOIN federal_finance f
      ON f.candidate_id=c.candidate_id AND f.cycle=c.cycle
    WHERE c.bioguide=? ORDER BY c.cycle DESC`).all(bioguide) as FederalFinance[] : [];

export interface StateCampaign {
  entity_id: number; candidate: string; office: string; committee: string;
  cycle: number; source_url: string;
}
export const stateCampaignsFor = (bioguide: string) => {
  if (!hasTable("state_campaigns")) return [];
  const campaigns = prep("SELECT * FROM state_campaigns WHERE bioguide=? ORDER BY cycle DESC")
    .all(bioguide) as StateCampaign[];
  return campaigns.map(stateCampaignMoney);
};

/** Curated campaigns can be shown as pending before their first complete import. */
export const stateCampaignMoney = (campaign: StateCampaign) => {
  const start = `${campaign.cycle - 1}-01`;
  const end = [meta().imported_at?.slice(0, 7) ?? start, `${campaign.cycle}-12`].sort()[0];
  const collected = hasTable("state_campaigns") && hasTable("state_campaign_coverage")
    && hasTable("state_campaign_transactions") && prep(`SELECT 1 FROM state_campaigns
      WHERE entity_id=? AND cycle=? AND committee=?`)
      .get(campaign.entity_id, campaign.cycle, campaign.committee);
  const months = collected ? (prep(`SELECT month FROM state_campaign_coverage
    WHERE entity_id=? AND month BETWEEN ? AND ? ORDER BY month`)
    .all(campaign.entity_id, start, end) as { month: string }[]).map((r) => r.month) : [];
  const expected = (Number(end.slice(0, 4)) - (campaign.cycle - 1)) * 12 + Number(end.slice(5));
  const complete = expected > 0 && months.length === expected && months[0] === start && months.at(-1) === end;
  const totals = complete ? prep(`SELECT COUNT(*) AS count, MIN(date) AS first, MAX(date) AS last,
    SUM(CASE WHEN direction='INCOMING' THEN amount ELSE 0 END) AS receipts,
    SUM(CASE WHEN direction='OUTGOING' THEN amount ELSE 0 END) AS spending
    FROM state_campaign_transactions WHERE filer_entity_id=? AND date BETWEEN ? AND ?`)
    .get(campaign.entity_id, `${start}-01`, `${end}-31`) as {
      count: number; first: string | null; last: string | null; receipts: number | null; spending: number | null;
    } : null;
  const donors = complete ? prep(`SELECT other_entity_id, other_name AS name, SUM(amount) AS total
    FROM state_campaign_transactions WHERE filer_entity_id=? AND direction='INCOMING'
      AND other_entity_id IS NOT NULL AND date BETWEEN ? AND ?
    GROUP BY other_entity_id ORDER BY total DESC, other_entity_id LIMIT 10`)
    .all(campaign.entity_id, `${start}-01`, `${end}-31`) as { name: string; total: number }[] : [];
  return { ...campaign, complete, months, start, end, totals, donors };
};

/** Use the chamber's source ID: LIS for Senate votes, bioguide for House votes. */
export const federalVoteKey = (member: FederalMember): string =>
  member.chamber === "senate" ? member.lis_id! : member.bioguide;

export const federalVotesFor = memoBy((memberKey: string) =>
  prep(
      `SELECT v.*, r.vote_cast FROM federal_votes v
       JOIN federal_vote_records r ON r.vote_id = v.id
       WHERE r.member_id = ?
       ORDER BY v.date DESC, v.number DESC`,
    )
    .all(memberKey) as ReadonlyArray<Readonly<{
    id: string; congress: number; session: number; number: number; date: string;
    question: string | null; result: string | null; title: string | null;
    yeas: number; nays: number; majority_requirement: string | null;
    document: string | null; source_url: string; vote_cast: string;
  }>>,
);

/** Per-Congress totals for one senator: cast next to missed, the
 * "how are they representing us" summary in four columns. */
export const federalCongressStats = (memberKey: string) =>
  prep(
      `SELECT v.congress, COUNT(*) AS total,
              SUM(r.vote_cast = 'Not Voting') AS missed,
              MIN(v.date) AS first, MAX(v.date) AS last
       FROM federal_votes v JOIN federal_vote_records r ON r.vote_id = v.id
       WHERE r.member_id = ?
       GROUP BY v.congress ORDER BY v.congress DESC`,
    )
    .all(memberKey) as { congress: number; total: number; missed: number; first: string; last: string }[];

export const federalLatestVoteDate = (): string | null =>
  hasFederal()
    ? ((prep("SELECT MAX(date) AS d FROM federal_votes").get() as { d: string | null }).d)
    : null;

/** Whether any bill or roll call came from LegiScan, so pages credit it
 * only when it applies (lib/legiscan). */
export const usesLegiscan = once((): boolean =>
  !!prep(
    `SELECT 1 AS hit FROM bills WHERE source = 'legiscan'
     UNION ALL SELECT 1 FROM vote_events WHERE source = 'legiscan' LIMIT 1`,
  ).get(),
);

export const billsFor = (sessionId: string): Bill[] =>
  prep(`SELECT * FROM bills b WHERE session_id = ? ORDER BY ${billNumberOrder("b")}`)
    .all(sessionId) as Bill[];

// same-day actions keep the order the importer wrote them; their text ids
// would put a10 before a8
export const actionsFor = (billId: string) =>
  prep(
      "SELECT date, chamber, description, classification FROM actions WHERE bill_id = ? ORDER BY date, rowid",
    )
    .all(billId) as { date: string; chamber: string | null; description: string; classification: string }[];

export const sponsorsFor = (billId: string) =>
  prep(
      `SELECT s.name, s.person_id, s.is_primary, p.party, p.district, p.chamber,
         p.name AS full_name
       FROM sponsorships s LEFT JOIN people p ON p.id = s.person_id
       WHERE s.bill_id = ? ORDER BY s.is_primary DESC, s.name`,
    )
    .all(billId) as {
    name: string;
    /** The member's full name, when the sponsor resolved to a person. */
    full_name: string | null;
    person_id: string | null;
    is_primary: number;
    party: string | null;
    district: number | null;
    chamber: string | null;
  }[];

export const votesFor = (billId: string) =>
  prep("SELECT * FROM vote_events WHERE bill_id = ? ORDER BY date, id")
    .all(billId) as VoteEvent[];

export interface VoteEvent {
  id: string;
  bill_id: string;
  date: string | null;
  chamber: string | null;
  motion: string | null;
  result: string | null;
  yes_count: number | null;
  no_count: number | null;
  nv_count: number | null;
  source_url: string | null;
  source: string | null;
}

export const voteRecordsFor = (voteEventId: string) =>
  prep(
      `SELECT r.option, p.id AS person_id, p.name, p.party, p.district, p.chamber
       FROM vote_records r JOIN people p ON p.id = r.person_id
       WHERE r.vote_event_id = ? ORDER BY p.name`,
    )
    .all(voteEventId) as {
    option: string;
    person_id: string;
    name: string;
    party: string | null;
    district: number | null;
    chamber: string | null;
  }[];

export const people = (): Person[] =>
  prep("SELECT * FROM people ORDER BY name").all() as Person[];

// the district pages ask for the roster once per seat
export const sittingPeople = once(
  (): Person[] =>
    prep(
      "SELECT * FROM people WHERE current_role IN ('Representative', 'Senator') ORDER BY chamber, district",
    ).all() as Person[],
);

/** One member's roll calls, newest first. The profile takes a bounded
 * preview and the paged record pages take slices, so counting and
 * slicing happen in SQLite and a build never holds a whole career in
 * memory. */
export const personVotes = (personId: string, limit: number, offset = 0,
  { noLegiscan = false, through = null, builtOnly = false }: { noLegiscan?: boolean; through?: string | null; builtOnly?: boolean } = {}) =>
  prep(
      // noLegiscan drops LegiScan's rows for the public JSON (lib/legiscan)
      `SELECT r.option, e.id AS vote_event_id, e.date, e.motion, e.result, e.source_url,
              ${ROW_SOURCE},
              b.id AS bill_id, b.identifier, b.title, b.session_id
       FROM vote_records r
       JOIN vote_events e ON e.id = r.vote_event_id
       JOIN bills b ON b.id = e.bill_id
       WHERE r.person_id = ?
         AND NOT (? AND 'legiscan' IN (COALESCE(e.source, ''), COALESCE(b.source, '')))
         AND (? IS NULL OR (length(e.date) >= 10 AND substr(e.date, 1, 10) <= ?))
         ${builtOnly ? `AND b.session_id IN (${builtSessions().map(() => "?").join(",")})` : ""}
       ORDER BY e.date DESC, e.id LIMIT ? OFFSET ?`,
    )
    .all(personId, noLegiscan ? 1 : 0, through, through, ...(builtOnly ? builtSessions().map(s => s.id) : []), limit, offset) as {
    option: string;
    source: string | null;
    source_url: string | null;
    vote_event_id: string;
    date: string | null;
    motion: string | null;
    result: string | null;
    bill_id: string;
    identifier: string;
    title: string | null;
    session_id: string;
  }[];

export const personVoteCount = (personId: string): number =>
  (prep("SELECT COUNT(*) AS n FROM vote_records WHERE person_id = ?").get(personId) as {
    n: number;
  }).n;

/** bill id -> its lead author. The introduction line's order is the
 * Legislature's own ranking (its author index prints a description "only
 * under the first and second author"), and the scraper preserves that
 * order, so the first-listed primary sponsor is the lead author. One scan
 * serves every legislator page. */
const leadAuthors = once((): Map<string, string | null> => {
  const leads = new Map<string, string | null>();
  const rows = prep(
    "SELECT bill_id, person_id FROM sponsorships WHERE is_primary = 1 ORDER BY rowid",
  ).all() as { bill_id: string; person_id: string | null }[];
  for (const r of rows) {
    if (!leads.has(r.bill_id)) leads.set(r.bill_id, r.person_id);
  }
  return leads;
});

/** Every bill a member's name is on, newest first, each tagged with one of
 * the three official roles: lead author (first on the bill), coauthor
 * (same house, signed on), cosponsor (the other house). The profile reads
 * the whole list; the paged record pages take slices (a negative limit is
 * SQLite's "no limit"). */
export const personSponsorships = (personId: string, limit = -1, offset = 0) => {
  const leads = leadAuthors();
  const rows = prep(
      `SELECT s.is_primary, s.classification, b.id AS bill_id, b.identifier,
              b.title, b.status, b.session_id, b.died_without_hearing
       FROM sponsorships s JOIN bills b ON b.id = s.bill_id
       WHERE s.person_id = ?
       ORDER BY b.session_id DESC, ${billNumberOrder("b", "DESC")} LIMIT ? OFFSET ?`,
    )
    .all(personId, limit, offset) as {
    is_primary: number;
    classification: string;
    bill_id: string;
    identifier: string;
    title: string | null;
    status: string | null;
    session_id: string;
    died_without_hearing: number;
  }[];
  return rows.map((r) => ({
    ...r,
    role: leads.get(r.bill_id) === personId
      ? "lead"
      : r.classification === "cosponsor"
        ? "cosponsor"
        : "coauthor",
  }));
};

export const personSponsorshipCount = (personId: string): number =>
  (prep(
      "SELECT COUNT(*) AS n FROM sponsorships s JOIN bills b ON b.id = s.bill_id" +
        " WHERE s.person_id = ?",
    ).get(personId) as { n: number }).n;

function electionInPeriod(personId: string, cycle: number, exact: boolean) {
  const row = prep(`SELECT * FROM elections WHERE person_id = ? AND cycle_year ${exact ? "=" : ">="} ? ORDER BY cycle_year LIMIT 1`)
    .get(personId, cycle) as
    | {
        cycle_year: number;
        office: string;
        district: number;
        on_ballot: number | null;
        opponents_json: string | null;
      }
    | undefined;
  if (!row) return undefined;
  return {
    ...row,
    opponents: JSON.parse(row.opponents_json ?? "[]") as {
      name: string;
      party: string;
      ballot_status: string;
    }[],
  };
}

export const electionFor = memoBy((personId: string) =>
  electionInPeriod(personId, Number(meta().elections_cycle ?? 0), false),
);
export const election2026For = memoBy((personId: string) => electionInPeriod(personId, 2026, true));

/** Preserve 2026 race pages when their incumbents leave office. */
export const races2026 = once((): Person[] =>
  prep(`SELECT p.*, e.district AS district,
          CASE e.office WHEN 'State Assembly' THEN 'lower' WHEN 'State Senate' THEN 'upper'
            ELSE p.chamber END AS chamber
        FROM elections e JOIN people p ON p.id=e.person_id
        WHERE e.cycle_year=2026 AND e.district IS NOT NULL ORDER BY chamber, e.district`)
    .all() as Person[],
);

/** Where a session's never-heard bills died: one group per committee,
 * chamber and chair at death, so same-named committees in the two
 * chambers, and a committee that changed chairs, stay apart. Counts bills
 * and resolutions separately. */
export const graveyardFor = (sessionId: string) =>
  prep(
      `SELECT committee_at_death, committee_chamber_at_death, committee_chair_at_death,
              COUNT(*) AS n,
              SUM(CASE WHEN classification = 'bill' THEN 1 ELSE 0 END) AS bills
       FROM bills WHERE session_id = ? AND died_without_hearing = 1
       GROUP BY committee_at_death, committee_chamber_at_death, committee_chair_at_death
       ORDER BY n DESC, committee_at_death, committee_chamber_at_death, committee_chair_at_death`,
    )
    .all(sessionId) as {
    committee_at_death: string | null;
    committee_chamber_at_death: string | null;
    committee_chair_at_death: string | null;
    n: number;
    bills: number;
  }[];

export const graveyardBills = (
  sessionId: string,
  committee: string | null,
  chamber: string | null = null,
  chair: string | null = null,
) =>
  prep(
      `SELECT id, identifier, title, classification FROM bills b
       WHERE session_id = ? AND died_without_hearing = 1
       AND committee_at_death IS ? AND committee_chamber_at_death IS ?
       AND committee_chair_at_death IS ? ORDER BY ${billNumberOrder("b")}`,
    )
    .all(sessionId, committee, chamber, chair) as {
    id: string; identifier: string; title: string | null; classification: string | null;
  }[];

const HEARING_SELECT = `SELECT h.*, c.name AS committee_name, c.chamber AS committee_chamber,
       p.name AS chair_name, c.chair_person_id AS chair_person_id,
       v.url AS video_url
       FROM hearings h LEFT JOIN committees c ON c.id = h.committee_id
       LEFT JOIN people p ON p.id = c.chair_person_id
       LEFT JOIN hearing_videos v ON v.hearing_id = h.id`;

export const upcomingHearings = (since: string) =>
  prep(`${HEARING_SELECT} WHERE h.date >= ? ORDER BY h.date, h.time`)
    .all(since) as Hearing[];

export const recentHearings = (limit: number) =>
  prep(`${HEARING_SELECT} ORDER BY h.date DESC, h.time DESC LIMIT ?`)
    .all(limit) as Hearing[];

export const allHearings = () =>
  prep(`${HEARING_SELECT} ORDER BY h.date, h.time`).all() as Hearing[];

/** 'AB 656' -> its bill row in the newest built session that has it. */
export const findBillByIdentifier = memoBy((identifier: string) => {
  const built = builtSessions().map((s) => s.id);
  const rows = prep(
      `SELECT id, session_id FROM bills WHERE identifier = ?
       AND session_id IN (${built.map(() => "?").join(",")})`,
    )
    .all(identifier, ...built) as { id: string; session_id: string }[];
  // builtSessions() is newest first
  rows.sort((a, b) => built.indexOf(a.session_id) - built.indexOf(b.session_id));
  return rows[0] ?? null;
});

export interface Hearing {
  id: string;
  title: string | null;
  committee_id: string | null;
  date: string | null;
  time: string | null;
  location: string | null;
  agenda_bill_ids_json: string;
  source_url: string | null;
  committee_name: string | null;
  committee_chamber: string | null;
  chair_name: string | null;
  chair_person_id: string | null;
  video_url: string | null;
}

/** Exact-name profile resolver: returns a person id only when exactly one
 * person carries the name; ambiguity or no match stays unlinked. */
const nameToId = once(() => {
  const index = new Map<string, string | null>();
  for (const p of prep("SELECT id, name FROM people").all() as { id: string; name: string }[]) {
    index.set(p.name, index.has(p.name) ? null : p.id);
  }
  return index;
});
export const personIdByName = (name: string | null): string | null =>
  name ? (nameToId().get(name) ?? null) : null;

/** Every recorded action from `from` through `to`, newest first, on the
 * built sessions' bills; the bill's source rides along so a LegiScan row
 * is credited (lib/legiscan). */
export const actionsBetween = (from: string, to: string) => {
  const built = builtSessions().map((s) => s.id);
  return prep(
      `SELECT a.date, a.description, b.id AS bill_id, b.identifier, b.title, b.session_id,
              b.source, NULL AS source_url
       FROM actions a JOIN bills b ON b.id = a.bill_id
       WHERE a.date BETWEEN ? AND ? AND b.session_id IN (${built.map(() => "?").join(",")})
       ORDER BY a.date DESC, a.rowid DESC`,
    )
    .all(from, to, ...built) as {
    date: string; description: string; bill_id: string; identifier: string; title: string | null;
    session_id: string; source: string | null; source_url: null;
  }[];
};

/** Days each chamber held attributed floor votes: (chamber, date) -> count.
 * One scan serves every legislator page in the build. */
export const chamberVoteDays = once(
  () =>
    prep(
      `SELECT chamber, date, COUNT(*) AS n FROM vote_events
       WHERE date IS NOT NULL AND chamber IN ('lower', 'upper')
       AND id IN (SELECT DISTINCT vote_event_id FROM vote_records)
       GROUP BY chamber, date`,
    ).all() as { chamber: string; date: string; n: number }[],
);

/** One person's per-day participation: cast = aye/nay, nv = present-not-voting. */
export const personVoteDays = (personId: string) =>
  prep(
      `SELECT e.date, e.chamber,
              SUM(CASE WHEN r.option IN ('yes', 'no') THEN 1 ELSE 0 END) AS cast,
              SUM(CASE WHEN r.option NOT IN ('yes', 'no') THEN 1 ELSE 0 END) AS nv
       FROM vote_records r JOIN vote_events e ON e.id = r.vote_event_id
       WHERE r.person_id = ? AND e.date IS NOT NULL
       GROUP BY e.date, e.chamber`,
    )
    .all(personId) as { date: string; chamber: string; cast: number; nv: number }[];

/** Each party's Aye/Nay split on every roll call, keyed "event|party",
 * and the majority position it implies (ties carry no majority). One
 * scan serves every legislator and roll-call page. */
const partyPositions = once(() => {
  const rows = prep(
      `SELECT r.vote_event_id, p.party, r.option, COUNT(*) AS n
       FROM vote_records r JOIN people p ON p.id = r.person_id
       WHERE r.option IN ('yes', 'no') AND p.party IN ('Democratic', 'Republican')
       GROUP BY r.vote_event_id, p.party, r.option`,
    )
    .all() as { vote_event_id: string; party: string; option: string; n: number }[];
  const splits = new Map<string, { yes: number; no: number }>();
  for (const row of rows) {
    const key = `${row.vote_event_id}|${row.party}`;
    const c = splits.get(key) ?? { yes: 0, no: 0 };
    c[row.option as "yes" | "no"] += row.n;
    splits.set(key, c);
  }
  const majority = new Map<string, string>();
  for (const [key, c] of splits) {
    if (c.yes !== c.no) majority.set(key, c.yes > c.no ? "yes" : "no");
  }
  return { splits, majority };
});

/** Votes where this member's Aye/Nay opposed their own party's majority
 * position on the roll call (ties excluded, absences never counted). */
export const partyBreaks = (personId: string, party: string | null) => {
  if (party !== "Democratic" && party !== "Republican") return [];
  const { majority: majorities, splits } = partyPositions();
  const votes = prep(
      `SELECT r.option, e.id AS vote_event_id, e.date, e.motion, e.source_url,
              ${ROW_SOURCE},
              b.id AS bill_id, b.identifier, b.title, b.session_id
       FROM vote_records r
       JOIN vote_events e ON e.id = r.vote_event_id
       JOIN bills b ON b.id = e.bill_id
       WHERE r.person_id = ? AND r.option IN ('yes', 'no')
       ORDER BY e.date DESC, e.id`,
    )
    .all(personId) as {
    option: string; vote_event_id: string; date: string | null; motion: string | null;
    source_url: string | null; source: string | null; bill_id: string; identifier: string;
    title: string | null; session_id: string;
  }[];
  return votes
    .filter((v) => {
      const majority = majorities.get(`${v.vote_event_id}|${party}`);
      return majority !== undefined && majority !== v.option;
    })
    .map((v) => ({ ...v, split: splits.get(`${v.vote_event_id}|${party}`)! }));
};

/** A session's floor roll calls per chamber and each sitting member's
 * vote on them, for comparing two members (lib/agreement). LegiScan's
 * rows are left out: the matrix is published as a data file. Roll calls
 * no sitting member voted Aye or No on are dropped. */
export const voteMatrix = memoBy((sessionId: string) => {
  const official = "COALESCE(e.source, '') != 'legiscan' AND COALESCE(b.source, '') != 'legiscan'";
  const records = prep(
      `SELECT r.vote_event_id, r.person_id, r.option, e.chamber
       FROM vote_records r
       JOIN vote_events e ON e.id = r.vote_event_id
       JOIN bills b ON b.id = e.bill_id
       JOIN people p ON p.id = r.person_id
       WHERE b.session_id = ? AND e.chamber IN ('lower', 'upper') AND ${official}
         AND r.option IN ('yes', 'no') AND p.current_role IN ('Representative', 'Senator')`,
    )
    .all(sessionId) as { vote_event_id: string; person_id: string; option: string; chamber: string }[];
  const events = prep(
      `SELECT e.id, e.date, e.chamber, e.motion, b.identifier
       FROM vote_events e JOIN bills b ON b.id = e.bill_id
       WHERE b.session_id = ? AND e.chamber IN ('lower', 'upper') AND ${official}
       ORDER BY e.date, e.id`,
    )
    .all(sessionId) as { id: string; date: string | null; chamber: string; motion: string | null; identifier: string }[];
  const roster = new Map(sittingPeople().map((p) => [p.id, p]));
  const out: Partial<Record<"upper" | "lower", {
    rollCalls: typeof events; members: Person[]; votes: string[];
  }>> = {};
  for (const chamber of ["upper", "lower"] as const) {
    const mine = records.filter((r) => r.chamber === chamber);
    const voted = new Set(mine.map((r) => r.vote_event_id));
    const rollCalls = events.filter((e) => e.chamber === chamber && voted.has(e.id));
    if (!rollCalls.length) continue;
    const column = new Map(rollCalls.map((e, i) => [e.id, i]));
    const members = [...new Set(mine.map((r) => r.person_id))]
      .map((id) => roster.get(id)!)
      .sort((a, b) => a.name.localeCompare(b.name));
    const row = new Map(members.map((m, i) => [m.id, i]));
    const cells = members.map(() => Array<string>(rollCalls.length).fill("."));
    for (const r of mine) cells[row.get(r.person_id)!][column.get(r.vote_event_id)!] = voteChar(r.option);
    out[chamber] = { rollCalls, members, votes: cells.map((c) => c.join("")) };
  }
  return out;
});

/** Per-party Aye/Nay splits for one roll call, for the party-line /
 * bipartisan tag. Null when either party cast no recorded Aye/Nay. */
export const voteSplit = (voteEventId: string) => {
  const { splits } = partyPositions();
  const dem = splits.get(`${voteEventId}|Democratic`);
  const rep = splits.get(`${voteEventId}|Republican`);
  if (!dem || !rep) return null;
  const dir = (c: { yes: number; no: number }) =>
    c.yes === c.no ? null : c.yes > c.no ? "yes" : "no";
  const d = dir(dem);
  const r = dir(rep);
  return {
    dem, rep,
    label: d === null || r === null ? null : d === r ? "Bipartisan" : "Party-line",
  };
};

/** Sessions of the newest biennium, regardless of BUILD_SESSIONS. */
export const currentSessions = (): Session[] => {
  const sessions = allSessions();
  const newest = Math.max(...sessions.map((s) => bienniumOf(s.id)));
  return sessions.filter((s) => bienniumOf(s.id) === newest);
};

/** Bills before (or past) the governor this biennium, plus veto-override
 * roll calls, straight from official statuses. Bills only: resolutions
 * pass without ever going to the governor. */
export const governorsDesk = () => {
  const ids = currentSessions().map((s) => s.id);
  const marks = ids.map(() => "?").join(",");
  const byStatus = (status: string) =>
    prep(
      `SELECT id, session_id, identifier, title, latest_action_date, latest_action_desc
       FROM bills WHERE session_id IN (${marks}) AND status = ?
       AND classification = 'bill'
       ORDER BY latest_action_date DESC, id`,
    ).all(...ids, status) as {
      id: string; session_id: string; identifier: string; title: string | null;
      latest_action_date: string | null; latest_action_desc: string | null;
    }[];
  const overrides = prep(
      `SELECT e.id, e.bill_id, e.date, e.chamber, e.motion, e.result,
              e.yes_count, e.no_count, e.source_url,
              b.identifier, b.title, b.session_id
       FROM vote_events e JOIN bills b ON b.id = e.bill_id
       WHERE b.session_id IN (${marks}) AND e.motion LIKE '%NOTWITHSTANDING%'
       ORDER BY e.date DESC, e.id`,
    ).all(...ids) as {
      id: string; bill_id: string; date: string | null; chamber: string | null;
      motion: string | null; result: string | null; yes_count: number | null;
      no_count: number | null; source_url: string | null;
      identifier: string; title: string | null; session_id: string;
    }[];
  return {
    biennium: bienniumOf(ids[0]),
    awaiting: byStatus("passed"),
    enacted: byStatus("enacted"),
    vetoed: byStatus("vetoed"),
    overrides,
  };
};

/** The sitting governor, entirely from certified data: identity and 2026
 * candidacy from the WEC ballot-access report, last election from the
 * certified canvass. Party comes from the winning ticket, never assumed. */
export const governorInfo = () => {
  const row = prep(
      `SELECT incumbent, MAX(incumbent_noncandidacy) AS noncandidacy
       FROM statewide_races WHERE office = 'GOVERNOR' AND incumbent IS NOT NULL`,
    ).get() as { incumbent: string | null; noncandidacy: number } | undefined;
  if (!row?.incumbent) return null;
  const results = prep(
      `SELECT year, candidate, party, votes, total_cast FROM statewide_history
       WHERE office = 'GOVERNOR / LIEUTENANT GOVERNOR'
       AND year = (SELECT MAX(year) FROM statewide_history
                   WHERE office = 'GOVERNOR / LIEUTENANT GOVERNOR')
       ORDER BY votes DESC`,
    ).all() as {
      year: number; candidate: string; party: string | null;
      votes: number; total_cast: number;
    }[];
  const won = results.find((r) => r.candidate.includes(row.incumbent!)) ?? null;
  const runnerUp = results.filter((r) => r !== won)[0] ?? null;
  const candidates2026 = prep(
      `SELECT candidate, party, ballot_status FROM statewide_races
       WHERE office = 'GOVERNOR' ORDER BY candidate`,
    ).all() as { candidate: string; party: string | null; ballot_status: string | null }[];
  return {
    name: row.incumbent,
    party: won?.party ?? null,
    notRunning: row.noncandidacy === 1,
    lastElection: won
      ? { year: won.year, ticket: won.candidate, votes: won.votes,
          total: won.total_cast, runnerUp }
      : null,
    candidates2026,
  };
};

/** Everyone who has held one seat, newest first: term rows joined to
 * people, straight from the Legislature's service records. */
/** The first day the service records cover (the 2009 session): a stint
 * that starts here may have started earlier. */
export const serviceRecordsBegin = once((): string | null =>
  (prep("SELECT MIN(start) AS d FROM person_terms").get() as { d: string | null }).d,
);

/** The first hearing on record: hearing counts cover only from here. */
export const hearingsBegin = once((): string | null =>
  (prep("SELECT MIN(date) AS d FROM hearings").get() as { d: string | null }).d,
);

export const seatTerms = (chamber: string, district: number) =>
  prep(
      `SELECT t.person_id, p.name, p.party, p.current_role, t.start, t.end,
              t.end_label, t.end_url
       FROM person_terms t JOIN people p ON p.id = t.person_id
       WHERE t.chamber = ? AND t.district = ? ORDER BY t.start`,
    )
    .all(chamber, district) as {
    person_id: string; name: string; party: string | null; current_role: string | null;
    start: string; end: string | null; end_label: string | null; end_url: string | null;
  }[];

/** Per-session name resolution for display linking: every printed form
 * (surname, compound surname, initial-first, full name) of each member
 * serving that session's biennium, per chamber. A form shared by two
 * members maps to null and never links: exact-unique or nothing. */
export const sessionNameIndex = memoBy((sessionId: string) => {
  const by = bienniumOf(sessionId);
  const start = `${by}-01-01`;
  const end = `${by + 2}-01-01`;
  const rows = prep(
      `SELECT DISTINCT t.person_id, t.chamber, p.name
       FROM person_terms t JOIN people p ON p.id = t.person_id
       WHERE t.start < ? AND ? < COALESCE(t.end, '9999')`,
    )
    .all(end, start) as { person_id: string; chamber: string; name: string }[];
  const norm = (s: string) => s.toLowerCase().replace(/[^a-z]/g, "");
  const index: Record<string, Map<string, string | null>> = { lower: new Map(), upper: new Map() };
  for (const r of rows) {
    const map = index[r.chamber];
    if (!map) continue;
    const words = r.name.split(/\s+/);
    const first = words[0];
    const family = words[words.length - 1];
    const forms = new Set([r.name, family, `${first[0]}. ${family}`]);
    if (words.length >= 3) {
      const compound = words.slice(-2).join(" ");
      forms.add(compound);
      forms.add(`${first[0]}. ${compound}`);
    }
    for (const form of forms) {
      const key = norm(form);
      map.set(key, map.has(key) && map.get(key) !== r.person_id ? null : r.person_id);
    }
  }
  return index;
});

/** Statewide constitutional races from the WEC ballot-access report. */
export const statewideRaces = () =>
  prep("SELECT * FROM statewide_races ORDER BY office, candidate").all() as {
    office: string; incumbent: string | null; incumbent_noncandidacy: number;
    incumbent_on_ballot: number | null;
    candidate: string; party: string | null; ballot_status: string | null;
  }[];

/** "general" once the certified primary names the November candidates;
 * before it the candidates are the approved ballot-access filings. */
export const ballotPhase = (): "general" | "primary" =>
  meta().wec_ballot_phase === "general" ? "general" : "primary";

/** Party primaries whose nominee the certified results cannot settle. */
export const writeInPending = memoBy((office: string) =>
  hasTable("write_in_pending")
    ? (prep("SELECT party, reason FROM write_in_pending WHERE office = ? ORDER BY party")
        .all(office) as { party: string; reason: string }[])
    : [],
);

export interface BallotMeasure {
  election_date: string; number: number; title: string; question: string; notice_url: string;
  bill_id: string; identifier: string; session_id: string;
  first_bill_id: string; first_identifier: string; first_session_id: string;
  /** Each amended section of the constitution, as the enrolled text marks it. */
  changes: { treatment: string; text: ["same" | "del" | "ins", string][][] }[];
}

/** Statewide constitutional amendment questions for one election year, each
 * proved against both enrolled resolutions by importer/import_amendments. */
export const ballotMeasures = memoBy((year: number): BallotMeasure[] =>
  hasTable("ballot_measures")
    ? (prep(
        `SELECT m.*, b.identifier, b.session_id,
                f.identifier AS first_identifier, f.session_id AS first_session_id
         FROM ballot_measures m
         JOIN bills b ON b.id = m.bill_id JOIN bills f ON f.id = m.first_bill_id
         WHERE m.election_date LIKE ? ORDER BY m.election_date, m.number`,
      ).all(`${year}-%`) as (Omit<BallotMeasure, "changes"> & { changes_json: string })[])
        .map(({ changes_json, ...m }) => ({ ...m, changes: JSON.parse(changes_json) }))
    : [],
);

/** U.S. House races by district. The serving member is linked by district:
 * checks.check_congress holds the Commission's incumbent to that member. */
export const houseRaces = once(() => {
  if (!hasTable("congressional_races")) return [];
  const rows = prep("SELECT * FROM congressional_races ORDER BY district, party, candidate").all() as {
    district: number; incumbent_noncandidacy: number; incumbent_on_ballot: number | null;
    candidate: string; party: string | null; ballot_status: string | null;
  }[];
  const general = ballotPhase() === "general";
  const members = new Map(federalMembers().filter((m) => m.chamber === "house").map((m) => [m.district, m]));
  return [...new Set(rows.map((r) => r.district))].map((district) => {
    const race = rows.filter((r) => r.district === district);
    return {
      district,
      member: members.get(district) ?? null,
      // after the primary the question is the November ballot, not a filing
      retiring: general ? race[0].incumbent_on_ballot === 0 : race[0].incumbent_noncandidacy === 1,
      candidates: race.filter((r) => r.ballot_status === "Approve"),
      otherFilings: race.filter((r) => r.ballot_status !== "Approve").length,
      pending: writeInPending(`REPRESENTATIVE IN CONGRESS DISTRICT ${district}`).map((p) => p.party),
    };
  });
});

/** Certified statewide general-election results (WEC canvasses). */
export const statewideHistory = () =>
  prep(
      "SELECT * FROM statewide_history ORDER BY year DESC, office, votes DESC",
    ).all() as {
    year: number; office: string; candidate: string;
    party: string | null; votes: number;
    /** The contest's official Total Votes Cast, repeated on each row. */
    total_cast: number | null;
  }[];

export interface JudicialRace {
  year: number; election: string; office: string; district: number | null;
  total: number; source_url: string;
  candidates: { candidate: string; party: null; votes: number }[];
}

/** Certified Supreme Court and Court of Appeals races (WEC canvasses), newest
 * first, the Supreme Court before the Court of Appeals districts in a year. */
export const judicialRaces = once((): JudicialRace[] => {
  if (!hasTable("judicial_history")) return [];
  const rows = prep(
      `SELECT * FROM judicial_history
       ORDER BY year DESC, office DESC, district, votes DESC`,
    ).all() as {
    year: number; election: string; office: string; district: number | null;
    candidate: string; votes: number; total_cast: number; source_url: string;
  }[];
  const races = new Map<string, JudicialRace>();
  for (const r of rows) {
    const key = `${r.year}|${r.election}|${r.office}|${r.district}`;
    if (!races.has(key)) {
      races.set(key, { year: r.year, election: r.election, office: r.office, district: r.district,
                       total: r.total_cast, source_url: r.source_url, candidates: [] });
    }
    races.get(key)!.candidates.push({ candidate: r.candidate, party: null, votes: r.votes });
  }
  return [...races.values()];
});

/** Certified statewide referendum results (WEC canvasses), newest first. */
export const referendumResults = once(() =>
  hasTable("referendum_history")
    ? (prep(
        `SELECT * FROM referendum_history
         ORDER BY year DESC, CASE election WHEN 'general' THEN 0 WHEN 'primary' THEN 1 ELSE 2 END,
                  question`,
      ).all() as {
        year: number; election: string; question: number; title: string;
        yes: number; no: number; total_cast: number; source_url: string;
      }[])
    : [],
);

// chair, then co-chair, then vice-chair, then rank-and-file
const ROLE_ORDER =
  "CASE WHEN m.role = 'chair' THEN 0 WHEN m.role LIKE 'co-chair%' THEN 1 WHEN m.role LIKE 'vice%' THEN 2 ELSE 3 END";

/** One person's committee assignments, chairs first. */
export const committeesFor = (personId: string) =>
  prep(
      `SELECT c.id, c.name, m.role FROM committee_members m
       JOIN committees c ON c.id = m.committee_id
       WHERE m.person_id = ?
       ORDER BY ${ROLE_ORDER}, c.name`,
    )
    .all(personId) as { id: string; name: string; role: string }[];

/** Share of a member's aye/nay floor votes matching their party's majority
 * position, per session. Presented as a plain number, never a grade. */
export const partyAgreement = (personId: string, party: string | null) => {
  if (party !== "Democratic" && party !== "Republican") return [];
  const { majority: majorities } = partyPositions();
  const votes = prep(
      `SELECT r.vote_event_id, r.option, b.session_id
       FROM vote_records r
       JOIN vote_events e ON e.id = r.vote_event_id
       JOIN bills b ON b.id = e.bill_id
       WHERE r.person_id = ? AND r.option IN ('yes', 'no')`,
    )
    .all(personId) as { vote_event_id: string; option: string; session_id: string }[];
  const bySession = new Map<string, { agree: number; total: number }>();
  for (const v of votes) {
    const majority = majorities.get(`${v.vote_event_id}|${party}`);
    if (!majority) continue;
    const s = bySession.get(v.session_id) ?? { agree: 0, total: 0 };
    s.total += 1;
    if (v.option === majority) s.agree += 1;
    bySession.set(v.session_id, s);
  }
  return [...bySession.entries()]
    .map(([session, s]) => ({ session, pct: (s.agree / s.total) * 100, n: s.total }))
    .sort((a, b) => (a.session < b.session ? 1 : -1));
};

/** Official WEC general-election results for one seat, newest first.
 * Percentages use the canvass's own Total Votes Cast where present, so
 * they match the certified report exactly. */
export const electionHistoryFor = (chamber: string | null, district: number | null) =>
  !chamber || district == null ? [] : electionHistoryBySeat(`${chamber}|${district}`);

const electionHistoryBySeat = memoBy((seat: string) => {
  const [chamber, district] = seat.split("|");
  const rows = prep(
      `SELECT year, candidate, party, votes, total_cast FROM election_history
       WHERE chamber = ? AND district = ? ORDER BY year DESC, votes DESC`,
    )
    .all(chamber, Number(district)) as {
    year: number; candidate: string; party: string | null;
    votes: number; total_cast: number | null;
  }[];
  const byYear = new Map<number, typeof rows>();
  for (const r of rows) {
    if (!byYear.has(r.year)) byYear.set(r.year, []);
    byYear.get(r.year)!.push(r);
  }
  return [...byYear.entries()].map(([year, candidates]) => {
    const total = candidates[0].total_cast ?? candidates.reduce((s, c) => s + c.votes, 0);
    return { year, total, candidates };
  });
});

/** The seat's most recent general-election margin, for competitiveness
 * context: percentage-point gap between the top two candidates over the
 * official ballots cast, or null margin when unopposed. */
export const lastMarginFor = (chamber: string | null, district: number | null) => {
  const history = electionHistoryFor(chamber, district);
  if (!history.length) return null;
  const { year, total, candidates } = history[0];
  if (candidates.length < 2) return { year, margin: null };
  const gap = candidates[0].votes - candidates[1].votes;
  return { year, margin: total > 0 ? (gap / total) * 100 : null };
};

/** The district map the site draws (LTSB, 2023 Wis. Act 94). */
export const CURRENT_MAP = 2024;

/** Census ACS 5-year figures for one seat, keyed by measure, only when the
 * release describes the current map; null on older snapshots or another map. */
export const districtDemographicsFor = (chamber: string, district: number) => {
  if (!hasTable("district_demographics")) return null;
  const rows = prep(
      `SELECT acs_year, measure, estimate, moe FROM district_demographics
       WHERE chamber = ? AND district = ? AND map_year = ?`,
    )
    .all(chamber, district, CURRENT_MAP) as { acs_year: number; measure: string; estimate: number; moe: number }[];
  if (!rows.length) return null;
  return {
    acsYear: rows[0].acs_year,
    figures: Object.fromEntries(rows.map((r) => [r.measure, { estimate: r.estimate, moe: r.moe }])) as
      Record<string, { estimate: number; moe: number } | undefined>,
  };
};

/** Certified county aggregates for one statewide contest, alphabetical,
 * candidates ordered by statewide finish within each county. */
export const statewideCountiesFor = (office: string) =>
  prep(
      `SELECT year, county, candidate, party, votes FROM statewide_county_results
       WHERE office = ? ORDER BY year DESC, county, votes DESC`,
    )
    .all(office) as {
    year: number; county: string; candidate: string;
    party: string | null; votes: number;
  }[];

// donors report occupations in arbitrary casing; de-shout long all-caps
// words but keep short ones (CEO, RN, CPA) as likely acronyms
const deShout = (s: string): string => {
  const trimmed = s.trim();
  return /^not employed$/i.test(trimmed)
    ? "Not employed"
    : trimmed
        .split(/\s+/)
        .map((w) => (w.length > 3 && w === w.toUpperCase() ? w[0] + w.slice(1).toLowerCase() : w))
        .join(" ");
};

/** "While in office" means inside a recorded service term. Terms come
 * from the people files and end mid-biennium on recalls and
 * resignations; out-of-office gaps never count for or against anyone.
 * This rule is written exactly once. */
export const termsFor = (personId: string) =>
  prep(
      "SELECT chamber, district, start, end, end_label, end_url FROM person_terms"
      + " WHERE person_id = ? ORDER BY start",
    )
    .all(personId) as {
      chamber: string; district: number | null; start: string; end: string | null;
      end_label: string | null; end_url: string | null;
    }[];

const officeEntryFor = (personId: string): string => {
  const terms = termsFor(personId);
  return terms.length ? terms[0].start : OPEN_END;
};

// windows every contribution row to a service term of its recipient;
// EXISTS so overlapping term records can never double-count a receipt
const IN_TERM = `EXISTS (
  SELECT 1 FROM person_terms t
  WHERE t.person_id = c.person_id
  AND c.date >= t.start AND c.date <= COALESCE(t.end, '${OPEN_END}')
)`;
const WINDOWED = `(
  SELECT c.* FROM contributions c
  WHERE (@inOffice = 0 OR ${IN_TERM}) AND c.date >= @start AND c.date <= @end
) c`;
// Overview and donor reach describe today's legislators; individual profiles
// and donor URL eligibility retain former members' complete receipt history.
const SITTING_WINDOWED = `(
  SELECT c.* FROM ${WINDOWED} JOIN people p ON p.id = c.person_id
  WHERE p.current_role IN ('Representative', 'Senator')
) c`;
const NO_BOUNDS = { start: OPEN_START, end: OPEN_END, inOffice: 1 };

const windowedAll = <T>(sql: string, extra: Record<string, unknown> = {}): T[] =>
  prep(sql).all({ ...NO_BOUNDS, ...extra }) as T[];
const windowedGet = <T>(sql: string, extra: Record<string, unknown> = {}): T =>
  prep(sql).get({ ...NO_BOUNDS, ...extra }) as T;

// CFIS entity IDs keep distinct donors with the same name separate.
const topDonorsFor = (person: string, fromType: "Registrant" | "Individual", bounds: MoneyBounds) =>
  prep(
      `SELECT from_entity_id AS entityId, MAX(from_name) AS name,
              SUM(amount) AS total, COUNT(*) AS n
       FROM ${WINDOWED}
       WHERE c.person_id = @person
       AND from_type = @fromType AND from_entity_id IS NOT NULL
       GROUP BY from_entity_id ORDER BY total DESC LIMIT 5`,
    )
    .all({ ...NO_BOUNDS, ...bounds, person, fromType }) as { entityId: number; name: string; total: number; n: number }[];

/** Null means no linked history; a selected period may contain no receipts or net to zero. */
export const moneyFor = (personId: string, bounds: MoneyBounds = {}) => {
  // Missing receipt history is a coverage gap, not a zero-dollar total.
  const mapped = prep("SELECT COUNT(*) AS n FROM contributions WHERE person_id = ?")
    .get(personId) as { n: number };
  if (mapped.n === 0) return null;
  const entry = officeEntryFor(personId);
  const P = { ...NO_BOUNDS, ...bounds, person: personId };
  const summary = prep(
      `SELECT COUNT(*) AS n, COALESCE(SUM(amount), 0) AS total,
              COALESCE(SUM(CASE WHEN from_type = 'Individual' THEN amount ELSE 0 END), 0)
                AS individualTotal,
              MIN(date) AS first, MAX(date) AS last
       FROM ${WINDOWED} WHERE c.person_id = @person`,
    )
    .get(P) as {
      n: number; total: number; individualTotal: number;
      first: string | null; last: string | null;
    };
  const committees = topDonorsFor(personId, "Registrant", bounds);
  const occupations = prep(
      `SELECT occupation, SUM(amount) AS total, COUNT(*) AS n
       FROM ${WINDOWED}
       WHERE c.person_id = @person AND from_type = 'Individual'
       AND occupation IS NOT NULL AND TRIM(occupation) != ''
       GROUP BY LOWER(TRIM(occupation)) ORDER BY total DESC LIMIT 5`,
    )
    .all(P) as { occupation: string; total: number; n: number }[];
  for (const o of occupations) o.occupation = deShout(o.occupation);
  const quarters = prep(
      `SELECT substr(date, 1, 4) || '-Q' ||
              ((CAST(substr(date, 6, 2) AS INTEGER) + 2) / 3) AS q,
              SUM(amount) AS total
       FROM ${WINDOWED}
       WHERE c.person_id = @person AND date != ''
       GROUP BY q ORDER BY q`,
    )
    .all(P) as { q: string; total: number }[];
  // composition by CFIS source type, exactly as the committee reported it
  const byType = prep(
      `SELECT COALESCE(from_type, 'Other') AS type, SUM(amount) AS total, COUNT(*) AS n
       FROM ${WINDOWED} WHERE c.person_id = @person
       GROUP BY COALESCE(from_type, 'Other') ORDER BY total DESC`,
    )
    .all(P) as { type: string; total: number; n: number }[];
  const individuals = topDonorsFor(personId, "Individual", bounds);
  return { ...summary, entry, committees, occupations, quarters, byType, individuals };
};

interface CommitteeAgg {
  entityId: number; name: string; total: number; n: number;
  recipients: number; first: string; last: string;
}
// one committee aggregate serves the dollar ranking, the breadth
// ranking, and the donor pages; callers sort and slice
const committeeAggregation = (receipts: string) => `
  SELECT c.from_entity_id AS entityId, MAX(c.from_name) AS name,
         SUM(c.amount) AS total, COUNT(*) AS n,
         COUNT(DISTINCT c.person_id) AS recipients,
         MIN(c.date) AS first, MAX(c.date) AS last
  FROM ${receipts}
  WHERE c.from_type = 'Registrant' AND c.from_entity_id IS NOT NULL
  GROUP BY c.from_entity_id`;

const partyTotals = (extra: Record<string, unknown> = {}) =>
  windowedAll<{ party: string | null; total: number; legislators: number }>(
    `SELECT p.party, COALESCE(SUM(c.amount), 0) AS total,
            COUNT(DISTINCT c.person_id) AS legislators
     FROM ${SITTING_WINDOWED} JOIN people p ON p.id = c.person_id
     GROUP BY p.party ORDER BY total DESC`,
    extra,
  );

// covered = sitting members whose linked committees actually carry
// receipts; a receipt-less mapping is an incomplete link, not coverage, and
// a former member's old receipts don't cover their successor
/** How many sitting legislators have collected receipts, of how many. */
export const moneyCoverage = (): { covered: number; sitting: number } => coverage();

/** Sitting members by party, and how many have collected receipts. */
export const moneyCoverageByParty = once(() =>
  prep(`SELECT p.party, COUNT(*) AS sitting,
               SUM(EXISTS (SELECT 1 FROM contributions c WHERE c.person_id = p.id)) AS covered
        FROM people p WHERE p.current_role IN ('Representative', 'Senator')
        GROUP BY p.party ORDER BY p.party`).all() as { party: string | null; sitting: number; covered: number }[],
);

const coverage = once(() => ({
  covered: (prep(`SELECT COUNT(DISTINCT c.person_id) AS n FROM contributions c
    JOIN people p ON p.id = c.person_id WHERE p.current_role IN ('Representative', 'Senator')`).get() as { n: number }).n,
  sitting: (prep("SELECT COUNT(*) AS n FROM people WHERE current_role IN ('Representative', 'Senator')")
    .get() as { n: number }).n,
}));

/** The profile receipt data, grouped within the same period and service scope. */
export const moneyOverview = (bounds: MoneyBounds = {}) => {
  const summary = windowedGet<{
    n: number; total: number; first: string | null; last: string | null;
    individualTotal: number; smallDollarTotal: number; committeeTotal: number;
  }>(
    `SELECT COUNT(*) AS n, COALESCE(SUM(amount), 0) AS total,
            MIN(c.date) AS first, MAX(c.date) AS last,
            COALESCE(SUM(CASE WHEN c.from_type = 'Individual' THEN amount ELSE 0 END), 0) AS individualTotal,
            COALESCE(SUM(CASE WHEN c.from_type = 'Individual' AND amount < 200 THEN amount ELSE 0 END), 0) AS smallDollarTotal,
            COALESCE(SUM(CASE WHEN c.from_type = 'Registrant' THEN amount ELSE 0 END), 0) AS committeeTotal
     FROM ${SITTING_WINDOWED}`,
    bounds,
  );
  const agg = committeeAggFor(bounds);
  const topCommittees = [...agg].sort((a, b) => b.total - a.total).slice(0, 20);
  const widestCommittees = [...agg]
    .sort((a, b) => b.recipients - a.recipients || b.total - a.total)
    .slice(0, 20);
  const topLegislators = windowedAll<{
    id: string; name: string; party: string | null; chamber: string | null;
    district: number | null; total: number; n: number;
  }>(
    `SELECT c.person_id AS id, p.name, p.party, p.chamber, p.district,
            SUM(c.amount) AS total, COUNT(*) AS n
     FROM ${SITTING_WINDOWED} JOIN people p ON p.id = c.person_id
     GROUP BY c.person_id ORDER BY total DESC LIMIT 20`,
    bounds,
  );
  const topOccupations = windowedAll<{ occupation: string; total: number; n: number }>(
    `SELECT c.occupation AS occupation, SUM(c.amount) AS total, COUNT(*) AS n
     FROM ${SITTING_WINDOWED}
     WHERE c.from_type = 'Individual'
     AND c.occupation IS NOT NULL AND TRIM(c.occupation) != ''
     GROUP BY LOWER(TRIM(c.occupation)) ORDER BY total DESC LIMIT 10`,
    bounds,
  );
  for (const o of topOccupations) o.occupation = deShout(o.occupation);
  return {
    ...summary, ...coverage(),
    topCommittees, widestCommittees, topLegislators,
    byParty: partyTotals(bounds), topOccupations,
  };
};

// Share each period's donor aggregation across the overview and donor pages.
const committeeAgg = memoBy((key: string) =>
  windowedAll<CommitteeAgg>(committeeAggregation(SITTING_WINDOWED), JSON.parse(key)),
);
const committeeAggFor = (bounds: MoneyBounds = {}) =>
  committeeAgg(JSON.stringify({ ...NO_BOUNDS, ...bounds }));

/** Include full-history donors at $1,000 and retain existing donor URLs. */
export const donorCommittees = once(() => {
  const allRecipients = committeeAggregation(WINDOWED);
  const retained = new Set(windowedAll<CommitteeAgg>(allRecipients).filter((c) => c.total >= 1000).map((c) => c.entityId));
  return windowedAll<CommitteeAgg>(allRecipients, { inOffice: 0 })
    .filter((c) => c.total >= 1000 || retained.has(c.entityId))
    .sort((a, b) => b.total - a.total);
});

export const donorCommitteesFor = (bounds: MoneyBounds) =>
  committeeAggFor(bounds).filter((c) => hasDonorPage(c.entityId)).sort((a, b) => b.total - a.total);

const donorIds = once(() => new Set(donorCommittees().map((c) => c.entityId)));
export const hasDonorPage = (entityId: number | null): boolean =>
  entityId != null && donorIds().has(entityId);

// Aggregate once per view instead of rescanning all receipts for every donor page.
const donorDetails = memoBy((key: string) => {
  const bounds = JSON.parse(key);
  const recipients = windowedAll<{
    entityId: number;
    id: string; name: string; party: string | null; chamber: string | null;
    district: number | null; total: number; n: number; first: string; last: string;
  }>(
    `SELECT c.from_entity_id AS entityId, c.person_id AS id, p.name, p.party, p.chamber, p.district,
            SUM(c.amount) AS total, COUNT(*) AS n,
            MIN(c.date) AS first, MAX(c.date) AS last
     FROM ${SITTING_WINDOWED} JOIN people p ON p.id = c.person_id
     WHERE c.from_entity_id IS NOT NULL AND c.from_type = 'Registrant'
     GROUP BY c.from_entity_id, c.person_id ORDER BY total DESC`,
    bounds,
  );
  const byParty = windowedAll<{
    entityId: number; party: string | null; total: number; legislators: number;
  }>(
    `SELECT c.from_entity_id AS entityId, p.party, SUM(c.amount) AS total,
            COUNT(DISTINCT c.person_id) AS legislators
     FROM ${SITTING_WINDOWED} JOIN people p ON p.id = c.person_id
     WHERE c.from_entity_id IS NOT NULL AND c.from_type = 'Registrant'
     GROUP BY c.from_entity_id, p.party ORDER BY total DESC`,
    bounds,
  );
  const group = <T extends { entityId: number }>(rows: T[]) => {
    const result = new Map<number, Omit<T, "entityId">[]>();
    for (const { entityId, ...row } of rows) {
      if (!result.has(entityId)) result.set(entityId, []);
      result.get(entityId)!.push(row);
    }
    return result;
  };
  return { recipients: group(recipients), byParty: group(byParty) };
});

/** One committee donor's giving to today's legislators within the selected scope. */
export const donorCommitteeFor = (entityId: number, bounds: MoneyBounds = {}) => ({
  summary: committeeAggFor(bounds).find((c) => c.entityId === entityId) ?? null,
  recipients: donorDetails(JSON.stringify({ ...NO_BOUNDS, ...bounds })).recipients.get(entityId) ?? [],
  byParty: donorDetails(JSON.stringify({ ...NO_BOUNDS, ...bounds })).byParty.get(entityId) ?? [],
});

/** Committees for the directory and each committee's own page: membership,
 * throughput, and the next scheduled hearing when one exists. Two counted
 * figures, neither inferred: hearings held (joined on committee_id) and
 * bills that died here without ever getting one.
 *
 * The second matches on name *and* chamber. The importer records both
 * (`committee_at_death`, `committee_chamber_at_death`) precisely so a
 * same-named committee in the other house is never blamed, and every one
 * of the 9,465 graveyard bills carries a chamber. Matching on name alone
 * gave Assembly and Senate Education the same 567 bills. One query feeds
 * the directory and the page, so the two can never disagree. */
export const allCommittees = once(() =>
  prep(
      `SELECT c.id, c.name, c.chamber, c.chair_person_id, p.name AS chair_name,
              COUNT(m.person_id) AS member_count,
              (SELECT COUNT(*) FROM hearings h WHERE h.committee_id = c.id) AS hearings_held,
              (SELECT COUNT(*) FROM hearings h
                WHERE h.committee_id = c.id AND h.date < date('now')) AS hearings_past,
              (SELECT MIN(h.date) FROM hearings h
                WHERE h.committee_id = c.id AND h.date >= date('now')) AS next_hearing,
              (SELECT COUNT(*) FROM bills b
                WHERE b.died_without_hearing = 1
                AND b.committee_at_death = c.name
                AND COALESCE(b.committee_chamber_at_death, '') = COALESCE(c.chamber, '')
              ) AS died_here
       FROM committees c
       LEFT JOIN committee_members m ON m.committee_id = c.id
       LEFT JOIN people p ON p.id = c.chair_person_id
       GROUP BY c.id HAVING member_count > 0 ORDER BY c.name`,
    )
    .all() as {
      id: string; name: string; chamber: string | null;
      chair_person_id: string | null; chair_name: string | null; member_count: number;
      /** every hearing on record, scheduled ones included */
      hearings_held: number;
      /** hearings dated before the build */
      hearings_past: number;
      next_hearing: string | null; died_here: number;
    }[],
);

// mirror of importer/committees.py normalize_name, for matching the
// graveyard's committee_at_death names to committee pages
const normalizeCommitteeName = (name: string): string => {
  let key = name.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  for (;;) {
    const stripped = key.replace(/^(joint |committee on )/, "");
    if (stripped === key) return key;
    key = stripped;
  }
};

// the graveyard aggregate takes no parameters: one scan (with each
// referral's normalized key precomputed) serves every committee page
const graveyardAgg = once(() =>
  (
    prep(
      `SELECT session_id, committee_at_death,
              committee_chamber_at_death AS chamber, COUNT(*) AS n
       FROM bills WHERE died_without_hearing = 1 AND committee_at_death IS NOT NULL
       GROUP BY session_id, committee_at_death, chamber
       ORDER BY session_id DESC`,
    ).all() as {
      session_id: string; committee_at_death: string;
      chamber: string | null; n: number;
    }[]
  ).map((g) => ({
    ...g,
    key: normalizeCommitteeName(g.committee_at_death),
    referralIsJoint: /^joint\b/i.test(g.committee_at_death),
  })),
);

/** One committee: members, hearings, and its Hearing None record.
 * Graveyard rows attach only on exact normalized-name + chamber match. */
export const committeeFor = (committeeId: string) => {
  const members = prep(
      `SELECT m.person_id AS id, m.role, p.name, p.party, p.chamber, p.district,
              p.current_role
       FROM committee_members m JOIN people p ON p.id = m.person_id
       WHERE m.committee_id = ?
       ORDER BY ${ROLE_ORDER}, p.name`,
    )
    .all(committeeId) as {
      id: string; role: string; name: string; party: string | null;
      chamber: string | null; district: number | null; current_role: string | null;
    }[];
  const committee = prep("SELECT id, name, chamber FROM committees WHERE id = ?")
    .get(committeeId) as { id: string; name: string; chamber: string | null };
  const hearings = prep(`${HEARING_SELECT} WHERE h.committee_id = ? ORDER BY h.date DESC LIMIT 15`)
    .all(committeeId) as Hearing[];
  const key = normalizeCommitteeName(committee.name);
  // chamber committees require the referral's chamber to match; joint
  // committees require the referral text to say Joint. Same-named
  // committees in different chambers can never merge.
  const graveyard = graveyardAgg()
    .filter((g) => {
      if (g.key !== key) return false;
      if (committee.chamber == null) return g.referralIsJoint;
      return !g.referralIsJoint && g.chamber === committee.chamber;
    })
    .map(({ key: _k, referralIsJoint: _j, ...row }) => row);
  return { committee, members, hearings, graveyard };
};

/** The state's subject index, aggregated. */
/** One entry per subject page. The index reprints a heading from session to
 * session with small differences ("Corrections, Department of" was once
 * keyed "corrections department of"); those share a slug and one page, titled
 * as the newest session prints it, with each bill counted once. */
export const subjectIndex = once(() => {
  const rows = prep(
      `SELECT s.subject, s.bill_id FROM bill_subjects s
       JOIN bills b ON b.id = s.bill_id
       ORDER BY b.session_id`,
    )
    .all() as { subject: string; bill_id: string }[];
  const bySlug = new Map<string, { heading: string; subjects: Set<string>; bills: Set<string> }>();
  for (const r of rows) {
    const slug = subjectSlug(r.subject);
    const entry = bySlug.get(slug) ?? { heading: r.subject, subjects: new Set(), bills: new Set() };
    entry.heading = r.subject; // oldest session first, so the newest heading wins
    entry.subjects.add(r.subject);
    entry.bills.add(r.bill_id);
    bySlug.set(slug, entry);
  }
  return [...bySlug.entries()]
    .map(([slug, e]) => ({ slug, title: subjectDisplay(e.heading), subjects: [...e.subjects], n: e.bills.size }))
    .sort((a, b) => a.title.localeCompare(b.title));
});

/** Every bill filed under one subject heading, whole rows so lists can
 * tell where each stands (BillList, rowStory). */
export const billsForSubject = (subject: string): Bill[] =>
  prep(
      `SELECT b.* FROM bill_subjects s JOIN bills b ON b.id = s.bill_id
       WHERE s.subject = ?
       ORDER BY b.session_id DESC, ${billNumberOrder("b")}`,
    )
    .all(subject) as Bill[];

export const subjectsForBill = (billId: string) =>
  prep("SELECT subject FROM bill_subjects WHERE bill_id = ? ORDER BY subject")
    .all(billId) as { subject: string }[];

/** Official documents attached to a bill; note text is docs.legis's own,
 * displayed verbatim. */
export const documentsFor = (billId: string) =>
  prep("SELECT note, url FROM bill_documents WHERE bill_id = ? ORDER BY note")
    .all(billId) as { note: string; url: string }[];

// "AB 12: Fiscal Estimate From DOA" -> "Fiscal Estimate From DOA"
export const documentLabel = (note: string) => note.replace(/^[A-Z]+\s*\d+:\s*/, "");

type Version = { note: string; url: string; media_type: string | null };
export type BillText = { label: string; url: string; pdf: string | null };

/** Every printed text of a bill as docs.legis links, never copies: its
 * versions in the Legislature's order (each HTML with its PDF), then any
 * amendment offered but not already listed, in docs.legis order. Older
 * snapshots predate the versions table and list amendments alone. */
export const textsFor = (billId: string): BillText[] => {
  const versions = hasTable("bill_versions")
    ? prep("SELECT note, url, media_type FROM bill_versions WHERE bill_id = ? ORDER BY rowid")
      .all(billId) as Version[]
    : [];
  const byLabel = new Map<string, BillText>();
  for (const v of versions) {
    const text = byLabel.get(v.note);
    const pdf = v.media_type === "application/pdf";
    if (!text) byLabel.set(v.note, { label: v.note, url: v.url, pdf: null });
    else if (pdf && !text.pdf) text.pdf = v.url;
    // a PDF listed first gives way to its HTML
    else if (!pdf && text.url.endsWith(".pdf") && !text.pdf) [text.pdf, text.url] = [text.url, v.url];
  }
  const urls = new Set([...byLabel.values()].flatMap((t) => [t.url, t.pdf]));
  const documents = prep("SELECT note, url FROM bill_documents WHERE bill_id = ? ORDER BY rowid")
    .all(billId) as { note: string; url: string }[];
  for (const d of documents) {
    const label = documentLabel(d.note);
    if (/amendment/i.test(label) && !byLabel.has(label) && !urls.has(d.url)) {
      byLabel.set(label, { label, url: d.url, pdf: null });
    }
  }
  return [...byLabel.values()];
};

/** The archive lists no title or date; suffix is the letter a few older
 * orders carry ("12A"), "" otherwise. */
export type ExecutiveOrder = { year: number; number: number; suffix: string; url: string };
export type GovernorOrders = {
  folder: string; governor: string; years: { year: number; orders: ExecutiveOrder[] }[];
};

/** Governors' executive orders as the docs.legis archive lists them, each
 * governor, year and order newest first. Links only. An
 * older snapshot without the table lists none. */
export const executiveOrders = once((): GovernorOrders[] => {
  if (!hasTable("executive_orders")) return [];
  const rows = prep(`SELECT folder, governor, year, number, suffix, url FROM executive_orders
    ORDER BY folder DESC, year DESC, number DESC, suffix DESC`).all() as (ExecutiveOrder & { folder: string; governor: string })[];
  const governors: GovernorOrders[] = [];
  for (const { folder, governor, ...order } of rows) {
    let g = governors.at(-1);
    if (g?.folder !== folder) governors.push(g = { folder, governor, years: [] });
    let y = g.years.at(-1);
    if (y?.year !== order.year) g.years.push(y = { year: order.year, orders: [] });
    y.orders.push(order);
  }
  return governors;
});

/** ---- New laws, veto tracker, key votes ---- */

export const bienniumOf = (sessionId: string): number => {
  const y = Number(sessionId.slice(0, 4));
  return y % 2 ? y : y - 1;
};

const ACT_RE = /Wisconsin Act (\d+)/i;
// the approval action prints M-D-YYYY; stored as ISO like every other date
const APPROVED_RE = /on (\d{1,2})-(\d{1,2})-(\d{4})/;
const approvedIso = (description: string): string | null => {
  const m = APPROVED_RE.exec(description);
  return m ? `${m[3]}-${m[1].padStart(2, "0")}-${m[2].padStart(2, "0")}` : null;
};
// matches every passage-stage motion phrasing on floor roll calls,
// including the terse all-caps docs ('PASSAGE', 'CONCURRENCE AS AMENDED');
// the negative guard keeps procedural motions that merely mention passage
// (refused to reconsider the vote by which the bill passed) out
const PASSAGE_RE = /read a third time|concurred in|passed|passage|concurrence/i;
const NOT_PASSAGE_RE = /refused|reconsider|nonconcur|reject|laid on table|suspend/i;
const isPassage = (motion: string | null): boolean =>
  motion != null && PASSAGE_RE.test(motion) && !NOT_PASSAGE_RE.test(motion);

export interface LawVote {
  id: string; chamber: string | null; motion: string | null;
  yes: number; no: number; date: string | null;
}
export interface Law {
  bill_id: string; session_id: string; identifier: string; title: string | null;
  act: number; approved: string | null; partial: boolean; votes: LawVote[];
}

/** Each chamber's last recorded passage roll call on one bill. Voice and
 * paper votes leave no roll-call document and are omitted, never guessed. */
const passageVotes = (billId: string): LawVote[] => {
  const events = prep(
      `SELECT id, chamber, motion, yes_count, no_count, date FROM vote_events
       WHERE bill_id = ? AND source_url LIKE '%/votes/%'
       AND COALESCE(yes_count, 0) + COALESCE(no_count, 0) > 0
       ORDER BY date, id`,
    )
    .all(billId) as {
      id: string; chamber: string | null; motion: string | null;
      yes_count: number; no_count: number; date: string | null;
    }[];
  const last = new Map<string, LawVote>();
  for (const e of events) {
    if (!e.chamber || !isPassage(e.motion)) continue;
    last.set(e.chamber, {
      id: e.id, chamber: e.chamber, motion: e.motion,
      yes: e.yes_count, no: e.no_count, date: e.date,
    });
  }
  return ["upper", "lower"].flatMap((c) => (last.has(c) ? [last.get(c)!] : []));
};

/** Every act of law from one biennium, in act-number order. The act
 * number and approval date come verbatim from the governor's approval
 * action in the official bill history. */
export const lawsFor = memoBy((biennium: number): Law[] => {
  const rows = prep(
      `SELECT b.id, b.session_id, b.identifier, b.title, a.description
       FROM bills b JOIN actions a ON a.bill_id = b.id
       WHERE b.status = 'enacted'
       AND CAST(substr(b.session_id, 1, 4) AS INTEGER) IN (?, ?)
       AND a.description LIKE '%Wisconsin Act %'`,
    )
    .all(biennium, biennium + 1) as {
      id: string; session_id: string; identifier: string;
      title: string | null; description: string;
    }[];
  const laws = rows
    .map((r) => ({
      bill_id: r.id, session_id: r.session_id, identifier: r.identifier,
      title: r.title,
      act: Number(ACT_RE.exec(r.description)![1]),
      approved: approvedIso(r.description),
      partial: /partial veto/i.test(r.description),
      votes: passageVotes(r.id),
    }))
    .sort((a, b) => a.act - b.act);
  return laws;
});

export interface CourtChallenge {
  docket_id: number; bill_id: string; court: string; case_name: string;
  docket_number: string | null; date_filed: string | null; date_terminated: string | null;
  date_last_filing: string | null; url: string;
  session_id: string; identifier: string; title: string | null;
}

/** Curated federal court cases challenging an act (pipeline
 * importer/court_challenges.json), newest filing first. Older snapshots
 * lack the table and show none. */
const courtChallenges = once((): CourtChallenge[] =>
  hasTable("court_challenges")
    ? prep(
        `SELECT c.docket_id, c.bill_id, c.court, c.case_name, c.docket_number, c.date_filed,
           c.date_terminated, c.date_last_filing, c.url, b.session_id, b.identifier, b.title
         FROM court_challenges c JOIN bills b ON b.id = c.bill_id
         ORDER BY c.date_filed DESC, c.docket_id`,
      ).all() as CourtChallenge[]
    : []);

export const courtChallengesFor = (billId: string) =>
  courtChallenges().filter((c) => c.bill_id === billId);

/** Every challenge to an act whose bill page this build has. */
export const builtCourtChallenges = () => {
  const built = new Set(builtSessions().map((s) => s.id));
  return courtChallenges().filter((c) => built.has(c.session_id));
};

/** Bienniums covered by this build that produced acts, newest first. */
export const lawBienniums = () =>
  [...new Set(builtSessions().map((s) => bienniumOf(s.id)))]
    .sort((a, b) => b - a)
    .map((biennium) => ({ biennium, laws: lawsFor(biennium) }))
    .filter((b) => b.laws.length > 0);

/** The governor's official veto message for a bill, when docs.legis
 * attaches one. */
export const vetoMessageUrl = (billId: string): string | null =>
  (prep(
      "SELECT url FROM bill_documents WHERE bill_id = ? AND note = 'Veto Message'",
    ).get(billId) as { url: string } | undefined)?.url ?? null;

export interface VetoBiennium {
  biennium: number;
  fullVetoes: {
    bill_id: string; session_id: string; identifier: string;
    title: string | null; date: string | null;
  }[];
  partialVetoes: Law[];
  attempts: {
    bill_id: string; session_id: string; identifier: string; title: string | null;
    date: string; description: string; vote: LawVote | null;
  }[];
}

/** Vetoes and override attempts per built biennium, straight from the
 * official history: full vetoes (bill status), partial vetoes (approval
 * text), and every "notwithstanding the objections" attempt with its
 * roll call where one was recorded. */
export const vetoTracker = (): VetoBiennium[] =>
  [...new Set(builtSessions().map((s) => bienniumOf(s.id)))]
    .sort((a, b) => b - a)
    .map((biennium) => {
      const years = [biennium, biennium + 1];
      const fullVetoes = (prep(
          `SELECT b.id AS bill_id, b.session_id, b.identifier, b.title, a.date
           FROM bills b LEFT JOIN actions a ON a.bill_id = b.id
             AND LOWER(a.description) LIKE '%vetoed by the governor%'
           WHERE b.status = 'vetoed'
           AND CAST(substr(b.session_id, 1, 4) AS INTEGER) IN (?, ?)
           GROUP BY b.id ORDER BY MAX(a.date) DESC, b.id`,
        )
        .all(...years)) as VetoBiennium["fullVetoes"];
      const partialVetoes = lawsFor(biennium).filter((l) => l.partial);
      const attemptRows = prep(
          `SELECT b.id AS bill_id, b.session_id, b.identifier, b.title,
                  a.date, a.description
           FROM actions a JOIN bills b ON b.id = a.bill_id
           WHERE LOWER(a.description) LIKE '%notwithstanding the objections%'
           AND CAST(substr(b.session_id, 1, 4) AS INTEGER) IN (?, ?)
           ORDER BY a.date DESC, b.id`,
        )
        .all(...years) as {
          bill_id: string; session_id: string; identifier: string;
          title: string | null; date: string; description: string;
        }[];
      const attempts = attemptRows.map((a) => {
        const vote = prep(
            `SELECT id, chamber, motion, yes_count AS yes, no_count AS no, date
             FROM vote_events WHERE bill_id = ? AND substr(date, 1, 10) = ?
             AND LOWER(motion) LIKE '%notwithstanding%'
             AND source_url LIKE '%/votes/%' LIMIT 1`,
          )
          .get(a.bill_id, a.date.slice(0, 10)) as LawVote | undefined;
        return { ...a, vote: vote ?? null };
      });
      return { biennium, fullVetoes, partialVetoes, attempts };
    })
    .filter((b) => b.fullVetoes.length || b.partialVetoes.length || b.attempts.length);

/** Roll calls that qualify as key votes, by rule: the final recorded
 * passage vote of every bill that became law, any floor vote decided by
 * five or fewer, and every veto-override vote. One scan serves every
 * legislator page. */
const keyEvents = once((): Map<string, string[]> => {
  const m = new Map<string, string[]>();
  const add = (id: string, kind: string) => {
    const kinds = m.get(id) ?? [];
    if (!kinds.includes(kind)) kinds.push(kind);
    m.set(id, kinds);
  };
  const lawEvents = prep(
      `SELECT e.id, e.bill_id, e.chamber, e.motion FROM vote_events e
       JOIN bills b ON b.id = e.bill_id
       WHERE b.status = 'enacted' AND e.source_url LIKE '%/votes/%'
       AND COALESCE(e.yes_count, 0) + COALESCE(e.no_count, 0) > 0
       ORDER BY e.date, e.id`,
    )
    .all() as { id: string; bill_id: string; chamber: string | null; motion: string | null }[];
  const lastPassage = new Map<string, string>();
  for (const e of lawEvents) {
    if (e.chamber && isPassage(e.motion)) {
      lastPassage.set(`${e.bill_id}|${e.chamber}`, e.id);
    }
  }
  for (const id of lastPassage.values()) add(id, "became law");
  for (const { id } of prep(
      `SELECT id FROM vote_events WHERE source_url LIKE '%/votes/%'
       AND COALESCE(yes_count, 0) + COALESCE(no_count, 0) > 0
       AND ABS(yes_count - no_count) <= 5`,
    ).all() as { id: string }[]) {
    add(id, "close vote");
  }
  for (const { id } of prep(
      `SELECT id FROM vote_events WHERE source_url LIKE '%/votes/%'
       AND LOWER(motion) LIKE '%notwithstanding%'`,
    ).all() as { id: string }[]) {
    add(id, "veto override");
  }
  return m;
});

/** One member's votes on the key roll calls, newest first. */
export const keyVotesFor = (personId: string) => {
  const keys = keyEvents();
  const rows = prep(
      `SELECT r.option, e.id AS vote_event_id, e.date, e.motion,
              e.yes_count, e.no_count, e.source_url, ${ROW_SOURCE},
              b.identifier, b.title, b.session_id
       FROM vote_records r
       JOIN vote_events e ON e.id = r.vote_event_id
       JOIN bills b ON b.id = e.bill_id
       WHERE r.person_id = ? ORDER BY e.date DESC, e.id`,
    )
    .all(personId) as {
      option: string; vote_event_id: string; date: string | null;
      motion: string | null; yes_count: number | null; no_count: number | null;
      source_url: string | null; source: string | null;
      identifier: string; title: string | null; session_id: string;
    }[];
  return rows
    .filter((r) => keys.has(r.vote_event_id))
    .map((r) => ({ ...r, kinds: keys.get(r.vote_event_id)! }));
};

/** ---- Committee money: PACs, conduits, parties, independent expenditures ---- */

export interface CfCommittee {
  entity_id: number;
  name: string;
  committee_type: string | null;
  assigned_id: string | null;
}

/** entity id -> registration type, so a PAC, a party transfer and a
 * conduit pass-through are never shown as the same kind of donor. */
const cfCommittees = once(
  (): Map<number, CfCommittee> =>
    new Map(
      (prep("SELECT * FROM cf_committees").all() as CfCommittee[]).map((c) => [c.entity_id, c]),
    ),
);

export const cfTypeOf = (entityId: number | null): string | null =>
  entityId == null ? null : cfCommittees().get(entityId)?.committee_type ?? null;

/** One committee's money: totals, top donors, top recipients. */
export const cfCommitteeFor = (entityId: number, bounds: MoneyBounds = {}) => {
  const P = { start: bounds.start ?? OPEN_START, end: bounds.end ?? OPEN_END, entityId };
  const committee = prep("SELECT * FROM cf_committees WHERE entity_id = ?")
    .get(entityId) as CfCommittee | undefined;
  if (!committee) return null;
  // We collect a candidate committee's receipts through the verified
  // legislator map, not this table, so its rows here are only the stray
  // stanced ones. Totalling those would present a fraction of the
  // committee's money as all of it.
  if (committee.committee_type === "State Candidate"
      || committee.committee_type === "Federal Candidate") {
    return null;
  }
  const totals = prep(
      `SELECT COALESCE(SUM(CASE WHEN direction = 'INCOMING' THEN amount END), 0) AS raised,
              COALESCE(SUM(CASE WHEN direction = 'OUTGOING' THEN amount END), 0) AS spent,
              COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last
       FROM cf_transactions WHERE filer_entity_id = @entityId AND date >= @start AND date <= @end`,
    ).get(P) as {
      raised: number; spent: number; n: number; first: string | null; last: string | null;
    };
  const side = (direction: "INCOMING" | "OUTGOING") =>
    prep(
        `SELECT other_entity_id AS entityId, MAX(other_name) AS name,
                MAX(other_type) AS type, SUM(amount) AS total, COUNT(*) AS n
         FROM cf_transactions
         WHERE filer_entity_id = @entityId AND date >= @start AND date <= @end AND direction = @direction AND other_name IS NOT NULL
         GROUP BY COALESCE(other_entity_id, other_name)
         ORDER BY total DESC LIMIT 50`,
      )
      .all({ ...P, direction }) as {
        entityId: number | null; name: string; type: string | null;
        total: number; n: number;
      }[];
  return {
    committee,
    ...totals,
    donors: side("INCOMING"),
    payees: side("OUTGOING"),
    advocacy: prep(
        `SELECT date, amount, stance, related_name, related_office, related_district, purpose
         FROM cf_transactions WHERE filer_entity_id = @entityId AND date >= @start AND date <= @end AND stance IS NOT NULL
         AND related_name IS NOT NULL
         ORDER BY date DESC LIMIT 100`,
      ).all(P) as {
        date: string; amount: number; stance: string; related_name: string | null;
        related_office: string | null; related_district: string | null; purpose: string | null;
      }[],
  };
};

/** Express advocacy: money spent for or against candidates by someone
 * other than the candidate. It never appears in a candidate's own
 * filings, which is exactly why it is worth surfacing separately.
 * Candidate committees also file stanced rows for their own ads; those
 * are the candidate's own spending, not third-party advocacy, and are
 * excluded here so the two are never conflated. */
export const independentExpenditures = (limit = 500) =>
  prep(
      `SELECT t.id, t.date, t.amount, t.stance, t.related_name, t.related_office,
              t.related_district, t.purpose, t.other_name, t.filer_entity_id,
              t.report_id, t.report_name,
              c.name AS filer_name, c.committee_type AS filer_type
       FROM cf_transactions t
       LEFT JOIN cf_committees c ON c.entity_id = t.filer_entity_id
       WHERE t.stance IS NOT NULL AND t.related_name IS NOT NULL
       AND COALESCE(t.filer_type, '') NOT IN ('State Candidate', 'Federal Candidate')
       ORDER BY t.date DESC, t.amount DESC LIMIT ?`,
    )
    .all(limit) as {
      id: number; date: string; amount: number; stance: string; related_name: string | null;
      related_office: string | null; related_district: string | null;
      purpose: string | null; other_name: string | null; filer_entity_id: number;
      report_id: number | null; report_name: string | null;
      filer_name: string | null; filer_type: string | null;
    }[];

/** Conduits pass earmarked individual money through to a candidate; the
 * conduit is the filer, but the money is not the conduit's own. */
export const conduitFlows = (limit = 200) =>
  prep(
      `SELECT c.name AS conduit, t.final_recipient_name AS recipient,
              SUM(t.amount) AS total, COUNT(*) AS n
       FROM cf_transactions t JOIN cf_committees c ON c.entity_id = t.filer_entity_id
       WHERE t.final_recipient_name IS NOT NULL
       GROUP BY c.name, t.final_recipient_name
       ORDER BY total DESC LIMIT ?`,
    )
    .all(limit) as { conduit: string; recipient: string; total: number; n: number }[];

export const sessionStats = (sessionId: string) =>
  prep(
      `SELECT COUNT(*) AS bills,
              SUM(CASE WHEN status = 'enacted' THEN 1 ELSE 0 END) AS enacted,
              SUM(CASE WHEN status = 'vetoed' THEN 1 ELSE 0 END) AS vetoed,
              SUM(died_without_hearing) AS graveyard
       FROM bills WHERE session_id = ?`,
    )
    .get(sessionId) as { bills: number; enacted: number; vetoed: number; graveyard: number };


/** Local council votes from reviewed municipal sources. */

export interface LocalBody {
  tenant: string; slug: string; city: string; name: string;
  insite_url: string; seats: number;
}
export const localBodies = once((): LocalBody[] =>
  hasTable("local_bodies")
    ? (prep("SELECT * FROM local_bodies ORDER BY city").all() as LocalBody[])
    : [],
);

export interface LocalMember {
  tenant: string; person_id: number; name: string; record_name: string | null; slug: string;
  seat: number | null; seat_basis: string | null; member_type: string | null;
  is_current: number; vote_count: number;
  image_url: string | null; image_basis: string | null;
  email: string | null; phone: string | null;
}
export const localMembers = memoBy(
  (tenant: string) =>
    prep(
      `SELECT m.*, (SELECT COUNT(*) FROM local_votes v
          WHERE v.tenant = m.tenant AND v.person_id = m.person_id) AS vote_count
       FROM local_members m WHERE m.tenant = ? ORDER BY m.seat, m.name`,
    ).all(tenant) as LocalMember[],
);

export const localTenantStats = memoBy((tenant: string) =>
  prep(
      `SELECT COUNT(DISTINCT e.event_id) AS meetings,
              COUNT(DISTINCT a.event_item_id) AS actions,
              (SELECT COUNT(*) FROM local_votes v WHERE v.tenant = e.tenant) AS votes,
              MIN(e.date) AS first, MAX(e.date) AS last
       FROM local_events e LEFT JOIN local_actions a
         ON a.tenant = e.tenant AND a.event_id = e.event_id
       WHERE e.tenant = ?`,
    ).get(tenant) as {
    meetings: number; actions: number; votes: number;
    first: string | null; last: string | null;
  },
);

/** Recount positive (Aye or Yes) and negative (No or Nay) votes, retaining source wording. */
const DISSENT_SQL = `
  SELECT a.event_item_id, a.matter_file, a.matter_url, a.title, a.action,
         e.date, e.insite_url,
         SUM(v.value IN ('Aye', 'Yes')) AS ayes, SUM(v.value IN ('No', 'Nay')) AS noes
  FROM local_actions a
  JOIN local_events e ON e.tenant = a.tenant AND e.event_id = a.event_id
  JOIN local_votes v ON v.tenant = a.tenant AND v.event_item_id = a.event_item_id
  WHERE a.tenant = ?
  GROUP BY a.event_item_id
  HAVING ayes > 0 AND noes > 0
  ORDER BY e.date DESC, a.event_item_id DESC`;

export const localActionsWithDissent = (tenant: string, limit: number) =>
  prep(`${DISSENT_SQL} LIMIT ?`).all(tenant, limit) as {
    event_item_id: number; matter_file: string | null; matter_url: string | null;
    title: string | null; action: string; date: string; insite_url: string;
    ayes: number; noes: number;
  }[];

/** The councils' next scheduled meetings, for the calendar's device-only
 * merge; empty until a snapshot carries the table. */
export const localUpcomingMeetings = () =>
  hasTable("local_upcoming")
    ? (prep(
        `SELECT u.tenant, b.city, u.date, u.time, u.location, u.insite_url
         FROM local_upcoming u JOIN local_bodies b ON b.tenant = u.tenant
         ORDER BY u.date, u.tenant`,
      ).all() as {
        tenant: string; city: string; date: string; time: string | null;
        location: string | null; insite_url: string;
      }[])
    : [];
