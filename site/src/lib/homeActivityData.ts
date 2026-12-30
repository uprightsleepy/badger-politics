import { governmentActivity, sittingPeople, personVotes, campaignReceiptDays, sponsoredActivity,
  localBodies, meta } from "./db.ts";
import { memoBy } from "./connection.ts";
import { billSlug, personSlug } from "./format.ts";
import type { HomeEntry, HomeFeed } from "./homeActivity.ts";

const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
/** One common static file, selected on the device. Never export LegiScan or donor identities. */
export const homeActivityData = memoBy((through: string): HomeFeed => {
  const data: HomeFeed = { statewide: [], districts: {}, cities: {}, financeAsOf: meta().finance_retained_as_of ?? null };
  const government = governmentActivity(through).filter(r => r.source !== "legiscan");
  const entry = (r: typeof government[number]): HomeEntry => ({
    id: r.id, date: r.date, kind: r.kind === "Councils" ? "meetings" : "legislation",
    title: r.title, detail: r.detail, href: r.href,
  });
  data.statewide = government.filter(r => r.kind !== "Councils").slice(0,40).map(entry);
  for (const p of sittingPeople()) {
    if (p.district == null || !["lower", "upper"].includes(p.chamber ?? "")) continue;
    const href = `/legislators/${personSlug(p.id)}/`;
    const votes: HomeEntry[] = personVotes(p.id,6,0,{noLegiscan:true,through,builtOnly:true})
      .map(v => ({ id:`vote:${p.id}:${v.vote_event_id}`, date:v.date!.slice(0,10), kind:"legislation",
        title:`${p.name}: ${v.option} on ${v.identifier}`, detail:v.motion ?? "Recorded roll-call position",
        href:`/votes/${v.vote_event_id}/` }));
    const bills: HomeEntry[] = sponsoredActivity(p.id,through).slice(0,6).map(b => ({
      id:`sponsor:${p.id}:${b.id}`, date:b.latest_action_date!.slice(0,10), kind:"legislation",
      title:`${b.identifier}, Sponsored by ${p.name}`, detail:b.latest_action_desc ?? b.title ?? "Recorded bill action",
      href:`/bills/${b.session_id}/${billSlug(b.identifier)}/`,
    }));
    const money: HomeEntry[] = campaignReceiptDays(p.id,through).slice(0,6).map(r => ({
      id:`money:${p.id}:${r.committee_entity_id}:${r.date}`, date:r.date, kind:"money",
      title:`${p.name}'s Campaign: ${currency.format(r.amount)} in Recorded Receipts`,
      detail:`${r.count.toLocaleString()} contribution records for committee ${r.committee_entity_id}. Contribution date; reports may arrive later or be amended. Individuals aggregated.`,
      href:href+'#money',
    }));
    data.districts[`${p.chamber === "lower" ? "assembly" : "senate"}-${p.district}`] = {
      name:p.name, href, moneyCovered:money.length>0, rows:[...votes,...bills,...money],
    };
    data.statewide.push(...money.slice(0,6));
  }
  for (const b of localBodies()) {
    const rows = government.filter(r=>r.id.startsWith(`local:${b.tenant}:`)).slice(0,6).map(entry);
    const raw = meta()[`local_coverage_${b.tenant}`];
    const coverage = raw ? JSON.parse(raw) : null;
    data.cities[b.tenant] = { name:b.city, href:`/local/${b.slug}/`, rows,
      coverage:`${coverage?.start_date ? `Coverage starts ${coverage.start_date}. ` : coverage?.since ? `Coverage starts in ${coverage.since}. ` : ""}${coverage?.pending_meetings ? `${coverage.pending_meetings} listed meetings await collection or refresh. ` : ""}Latest meeting record: ${rows[0]?.date ?? "unavailable"}. Meeting records do not confirm a meeting took place.`,
    };
    data.statewide.push(...rows.slice(0,6));
  }
  return data;
});
