import { esc } from "./html.ts";
import { fmtDate, fmtCents } from "./format.ts";

export const FILING_PAGE_SIZE = 50;
export interface Filing {
  id: number; date: string; amount: number; stance: string; filer_entity_id: number;
  filer_name: string | null; filer_type: string | null; related_name: string | null;
  related_office: string | null; related_district: string | null; other_name: string | null;
  purpose: string | null; report_id: number | null; report_name: string | null;
}
export type FilingFilters = Partial<Record<"q" | "group" | "candidate" | "stance" | "from" | "to", string>>;
export const filterFilings = (rows: Filing[], filters: FilingFilters): Filing[] => {
  const words = (filters.q ?? "").toLowerCase().trim().split(/\s+/).filter(Boolean);
  return rows.filter(t => {
    const text = [t.id, t.filer_name, t.related_name, t.purpose, t.other_name, t.related_office, t.related_district].join(" ").toLowerCase();
    return words.every(w => text.includes(w))
      && (!filters.group || (t.filer_name ?? "").toLowerCase().includes(filters.group.toLowerCase()))
      && (!filters.candidate || (t.related_name ?? "").toLowerCase().includes(filters.candidate.toLowerCase()))
      && (!filters.stance || t.stance.toLowerCase() === filters.stance.toLowerCase())
      && (!filters.from || t.date >= filters.from) && (!filters.to || t.date <= filters.to);
  });
};
export const filingPageHref = (page: number) => page === 1 ? "/money/independent/" : `/money/independent/page/${page}/`;

/** The same escaped, public fields render the static pages and optional global search. */
export const filingHtml = (t: Filing): string => {
  const field = (label: string, body: string, extra = "") => `<div class="filing-cell ${extra}"><dt>${label}</dt><dd>${body}</dd></div>`;
  const small = (text: string) => `<span class="filing-note">${esc(text)}</span>`;
  const stance = t.stance.toUpperCase() === "FOR" ? "Supporting" : t.stance.toUpperCase() === "AGAINST" ? "Opposing" : t.stance;
  return `<li id="filing-${t.id}" data-filing-row data-filing-id="${t.id}" data-stance="${esc(t.stance.toLowerCase())}" class="filing-row">
    <dl class="filing-grid">
      ${field("Spending Group", `<a href="https://campaignfinance.wi.gov/browse-data/registrant/${t.filer_entity_id}">${esc(t.filer_name ?? "Committee not named")}</a>${t.filer_type ? small(t.filer_type) : ""}`)}
      ${field("Campaign Named", `<span class="filing-stance">${esc(stance)}</span><strong>${esc(t.related_name ?? "Not named in filing")}</strong>${small([t.related_office, t.related_district].filter(Boolean).join(" "))}`, "filing-detail")}
      ${field("Paid To", `${esc(t.other_name ?? "Not named in filing")}${t.other_name && t.purpose ? small(`For ${t.purpose.toLowerCase()}`) : ""}`, "filing-detail")}
      ${field("Reported Amount", `<span data-filing-amount>${fmtCents(t.amount)}</span>`, "filing-amount")}
    </dl>
    <div class="filing-meta"><time datetime="${esc(t.date)}">${fmtDate(t.date)}</time><span>Transaction ID ${t.id}</span>${t.report_id != null ? `<span class="filing-report">Filed on <a href="https://campaignfinance.wi.gov/browse-data/report/${t.report_id}">${esc(t.report_name ?? "the filed report")}</a></span>` : ""}</div>
  </li>`;
};
