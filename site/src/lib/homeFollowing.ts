import { FOLLOW_KINDS, isFollowId, splitBillId, type Follows } from "../scripts/follows.ts";
import type { HomeEntry, HomeFeed } from "./homeActivity.ts";
import { sessionPlainName } from "./format.ts";

export interface FollowEntry extends Omit<HomeEntry, "date" | "kind"> {
  date: string | null;
  kind: HomeEntry["kind"] | "following";
  following: string;
}
interface RecordDate { date?: string | null }
interface FollowRecord {
  name?: string; identifier?: string; title?: string;
  actions?: (RecordDate & { description?: string })[];
  votes?: (RecordDate & { option?: string; identifier?: string; motion?: string;
    value?: string; matter_file?: string; title?: string })[];
  past_hearings?: (RecordDate & { location?: string })[];
  upcoming_hearings?: (RecordDate & { location?: string })[];
}

/** A small preview, independent of location. Public records only; never mark follows seen here. */
export async function followingPreview(follows: Follows, data: HomeFeed | undefined, through: string,
  read: (path: string) => Promise<FollowRecord>) {
  const groups = FOLLOW_KINDS.map(kind => [...new Set(follows[kind])]
    .filter(id => isFollowId(kind, id)).map(id => ({ kind, id })));
  const total = groups.reduce((n, group) => n + group.length, 0);
  // Round-robin keeps one large follow category from excluding the other kinds.
  const selected: { kind: keyof Follows; id: string }[] = [];
  for (let i = 0; selected.length < Math.min(total, 24); i++) {
    for (const group of groups) if (group[i] && selected.length < 24) selected.push(group[i]);
  }
  const latest = <T extends RecordDate>(rows: T[] = []) => rows
    .filter(r => r.date && /^\d{4}-\d{2}-\d{2}/.test(r.date) && r.date.slice(0,10) <= through)
    .sort((a,b) => b.date!.localeCompare(a.date!))[0];
  let failed = 0;
  const rows: FollowEntry[] = [];
  async function load({kind,id}: typeof selected[number]): Promise<FollowEntry> {
    const bill = splitBillId(id);
    const href = kind === "bills" ? `/bills/${bill.session}/${bill.slug}/`
      : kind === "races" ? `/elections/2026/${id}/`
      : kind === "council" ? `/local/${id}/` : `/${kind}/${id}/`;
    const seat = id.replace(/^(assembly|senate)-/, (_, chamber: string) => `${chamber === "assembly" ? "Assembly" : "Senate"} District `);
    const label = kind === "races" ? `2026 ${seat}` : kind === "districts" ? seat : id.replaceAll("-", " ");
    const result: FollowEntry = { id:`following:${kind}:${id}`, date:null, kind:"following",
      title:label, following:label, href, detail:"No dated activity is available in this preview. Open the full record for coverage and history." };
    if (kind === "races") return {...result, detail:"Saved 2026 race. Open the race for ballot records and results; this is not a newly dated event."};
    const member = kind === "districts" ? data?.districts[id] : kind === "legislators"
      ? Object.values(data?.districts ?? {}).find(m => m.href === href) : undefined;
    if (member) {
      const row = latest(member.rows);
      return row ? {...row, following:kind === "districts" ? label : member.name}
        : {...result, title:member.name, following:label, href:member.href};
    }
    if (kind === "districts") return {...result, detail:"The current district record is unavailable in this preview. Open the district for its full record."};
    const path = kind === "bills" ? `bills/${bill.session}/${bill.slug}`
      : kind === "council" ? `local/${id}` : `${kind}/${id}`;
    try {
      const record = await read(`/api/v1/${path}.json`);
      result.title = result.following = record.name ?? record.identifier ?? label;
      if (kind === "bills") {
        result.following += ` (${sessionPlainName(bill.session, bill.session)})`;
        // Public bill actions are oldest first, including the order within a date.
        const action = latest([...(record.actions ?? [])].reverse());
        if (action) return {...result, kind:"legislation", date:action.date!.slice(0,10),
          title:`${record.identifier ?? label}: ${action.description ?? "Recorded action"}`, detail:record.title ?? "Recorded bill action"};
      } else if (kind === "committees") {
        // Reclassify by the displayed date; export-time upcoming/past buckets may be older.
        const hearing = latest([...(record.past_hearings ?? []), ...(record.upcoming_hearings ?? [])]);
        if (hearing) return {...result, kind:"meetings", date:hearing.date!.slice(0,10),
          title:`${result.title}: listed hearing`, detail:`${hearing.location ?? "Location unavailable"}. A listed hearing does not confirm it took place.`};
      } else {
        const vote = latest(record.votes);
        if (vote) return {...result, kind:"legislation", date:vote.date!.slice(0,10),
          title:`${result.title}: ${vote.option ?? vote.value ?? "recorded vote"} on ${vote.identifier ?? vote.matter_file ?? "an item"}`,
          detail:vote.motion ?? vote.title ?? "Recorded roll-call position"};
      }
      return result;
    } catch {
      failed++;
      return {...result, detail:"This followed record could not load or is unavailable in public data. Open its page for coverage; missing data does not mean no activity."};
    }
  }
  // Avoid a burst of requests on devices with many saved follows.
  for (let i=0; i<selected.length; i+=4) rows.push(...await Promise.all(selected.slice(i,i+4).map(load)));
  const unique = new Map<string, FollowEntry>();
  for (const row of rows) {
    const previous = unique.get(row.id);
    if (previous) previous.following += `; ${row.following}`;
    else unique.set(row.id, {...row});
  }
  return { rows:[...unique.values()].sort((a,b) => (b.date ?? "").localeCompare(a.date ?? "") || a.id.localeCompare(b.id)), total, failed };
}
