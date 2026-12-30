import campaigns from "../../../pipeline/importer/state_campaigns.json" with { type: "json" };
import type { StateCampaign } from "./db.ts";

/** Reviewed election outcomes belong to one campaign identity and cycle,
 * never to a financial ranking or the office a person currently holds. */
export const campaignElectionResult = (
  campaign: Pick<StateCampaign, "entity_id" | "candidate" | "office" | "cycle">,
) => {
  const matches = campaigns.filter((c) => c.entity_id === campaign.entity_id
    && c.candidate === campaign.candidate && c.office === campaign.office && c.cycle === campaign.cycle);
  const result = matches.length === 1 ? matches[0].election_result : null;
  return result && Number(result.election_date.slice(0, 4)) === campaign.cycle ? result : null;
};
