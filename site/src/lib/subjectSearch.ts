/** Search hints only: official headings and their bill membership stay unchanged. */
const aliases: [string[], string[]][] = [
  [["rent", "rents", "rental", "renting", "renters", "tenant", "tenants", "landlords", "eviction", "evictions"], ["Landlord and tenant"]],
  [["daycare", "childcare", "child care"], ["Day care"]],
  [["car insurance", "auto insurance", "vehicle insurance"], ["Insurance: Motor vehicle"]],
  [["guns", "gun", "gun safety"], ["Firearms and dangerous weapons"]],
  [["medicaid", "badgercare"], ["Medical assistance"]],
  [["health insurance"], ["Insurance: Health"]],
];
const normalize = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();

export function matchesSubject(query: string, heading: string): boolean {
  const q = normalize(query);
  if (!q) return false;
  const subject = normalize(heading);
  if ((` ${subject} `).includes(` ${q} `)) return true;
  return aliases.some(([terms, headings]) => terms.includes(q) && headings.some(h =>
    heading === h || heading.startsWith(`${h}: `)));
}
