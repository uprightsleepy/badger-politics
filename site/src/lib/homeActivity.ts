import type { District } from "./district.ts";

export type HomeKind = "legislation" | "money" | "meetings";
export interface HomeEntry {
  id: string; date: string; kind: HomeKind; title: string; detail: string; href: string;
  amount?: number;
}
export interface HomeFeed {
  statewide: HomeEntry[];
  districts: Record<string, { name: string; href: string; moneyCovered: boolean; rows: HomeEntry[] }>;
  cities: Record<string, { name: string; href: string; coverage: string; rows: HomeEntry[] }>;
  financeAsOf: string | null;
}

/** Deduplicate shared city records, then filter before taking the short preview. */
export function selectHomeActivity(data: HomeFeed, district: District | null, city: string,
  scope: "area" | "statewide", kind: HomeKind | "all", limit = 6): HomeEntry[] {
  const rows = scope === "statewide" ? data.statewide : [
    ...(district ? data.districts[`assembly-${district.ad}`]?.rows ?? [] : []),
    ...(district ? data.districts[`senate-${district.sd}`]?.rows ?? [] : []),
    ...(data.cities[city]?.rows ?? []),
  ];
  return [...new Map(rows.map((r) => [r.id, r])).values()]
    .filter((r) => kind === "all" || r.kind === kind)
    .sort((a,b) => b.date.localeCompare(a.date) || a.id.localeCompare(b.id)).slice(0,limit);
}
