import type { HomeEntry } from "./homeActivity.ts";
import { esc, safeHref } from "./html.ts";
import { fmtDate } from "./format.ts";
export const receiptDollars = new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"});
const labels = {legislation:"Bills & Votes", money:"Campaign Money", meetings:"Meeting Record"};
export const homeRowsHtml = (rows: HomeEntry[]) => [...new Set(rows.map(r => r.date))].map(date =>
  `<li data-home-day class="mt-5"><h3 class="t-question border-b border-rule pb-2"><time datetime="${esc(date)}">${fmtDate(date)}</time></h3><ol role="list">${rows.filter(r => r.date === date).map(r => {
    const href = safeHref(r.href);
    return `<li data-home-entry="${r.kind}" class="border-b border-rule py-3"><p class="text-fine font-bold text-granite">${labels[r.kind]}</p><div class="mt-1 flex flex-wrap items-baseline justify-between gap-x-5 gap-y-1"><h4 class="min-w-0 flex-[1_1_16rem] font-display text-[1.125rem] font-bold">${href ? `<a class="underline" href="${esc(href)}">${esc(r.title)}</a>` : esc(r.title)}</h4>${r.amount != null ? `<p class="whitespace-nowrap font-display text-xl font-bold tabular-nums" data-home-amount>${receiptDollars.format(r.amount)}<span class="block text-fine font-normal text-granite">Recorded Receipts</span></p>` : ""}</div><p class="mt-1 text-small">${esc(r.detail)}</p></li>`;
  }).join("")}</ol></li>`
).join("");
