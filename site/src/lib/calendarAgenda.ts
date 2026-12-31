import { esc, safeHref } from "./html.ts";
import { fmtDate } from "./format.ts";
export interface CalendarEntry {
  type: string; label: string; detail?: string; url?: string;
  links?: {label:string;url:string}[];
}
export const agendaHtml = (events: Record<string, CalendarEntry[]>, month: string) => {
  const dates = Object.keys(events).filter(date => date.startsWith(month) && events[date].length).sort();
  if (!dates.length) return '<li class="rounded-xl border border-rule p-4">No events are listed for this month in our saved records. Check the official schedule before making plans.</li>';
  const kinds: Record<string,string> = {election:"Election Day", hearing:"Committee Hearing", council:"Council Meeting Record"};
  return dates.map(date => `<li class="mt-5"><h3 class="t-question"><time datetime="${esc(date)}">${fmtDate(date)}</time></h3><ul role="list" class="mt-2 border-b border-rule">${events[date].map(e => {
    const href = safeHref(e.url);
    return `<li class="border-t border-rule py-3" data-agenda-event><p class="text-fine font-bold text-granite">${esc(kinds[e.type] ?? "Event")}</p><h4 class="mt-1 font-bold">${esc(e.label)}</h4>${e.detail ? `<p class="mt-1 text-small">${esc(e.detail)}</p>` : ""}${href ? `<a class="inline-flex min-h-11 items-center text-small underline" href="${esc(href)}">Official Notice</a>` : ""}${(e.links ?? []).map(l => safeHref(l.url) ? `<a class="mr-4 inline-flex min-h-11 items-center text-small underline" href="${esc(safeHref(l.url)!)}">${esc(l.label)}</a>` : "").join("")}</li>`;
  }).join("")}</ul></li>`).join("");
};
