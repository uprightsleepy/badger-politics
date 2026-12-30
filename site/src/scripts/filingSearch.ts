import { filterFilings, filingHtml, FILING_PAGE_SIZE } from "../lib/spending";
import type { Filing, FilingFilters } from "../lib/spending";
import { pageBounds } from "../lib/paging";

const form = document.querySelector<HTMLFormElement>("#filing-search")!;
const list = document.querySelector<HTMLUListElement>("#filing-list")!;
const status = document.querySelector<HTMLElement>("#filing-filter-status")!;
const empty = document.querySelector<HTMLElement>("#filing-no-match")!;
const original = {html: list.innerHTML, status: status.textContent};
const keys = ["q", "group", "candidate", "stance", "from", "to"] as const;
let records: Promise<Filing[]> | undefined;
let generation = 0;
let resultPage = 1;
let timer: ReturnType<typeof setTimeout>;
const field = (name: string) => form.elements.namedItem(name) as HTMLInputElement | HTMLSelectElement;
const pagers = [...document.querySelectorAll<HTMLElement>("[data-search-pager]")];
const staticPagers = [...document.querySelectorAll<HTMLElement>("[data-static-pager]")];
const showPagers = (search: boolean) => {
  for (const el of pagers) el.hidden = !search;
  for (const el of staticPagers) el.hidden = search;
};
const load = () => records ??= fetch("/data/outside-spending.json", {signal: AbortSignal.timeout(15000)}).then(r => {
  if (!r.ok) throw new Error("Unavailable");
  return r.json() as Promise<Filing[]>;
}).catch(error => { records = undefined; throw error; });

async function render(updateUrl = true) {
  clearTimeout(timer);
  const ticket = ++generation;
  const filters: FilingFilters = Object.fromEntries(keys.map(k => [k, field(k).value.trim()]));
  const searching = keys.some(k => filters[k]);
  if (!form.checkValidity()) { list.removeAttribute("aria-busy"); form.reportValidity(); return; }
  if (filters.from && filters.to && filters.from > filters.to) {
    status.textContent = "Choose a through date on or after the from date. Previous results remain below.";
    list.removeAttribute("aria-busy");
    return;
  }
  if (updateUrl) {
    const url = new URL(location.href);
    for (const k of keys) filters[k] ? url.searchParams.set(k, filters[k]!) : url.searchParams.delete(k);
    if (searching && resultPage > 1) url.searchParams.set("fp", String(resultPage));
    else url.searchParams.delete("fp");
    history.replaceState(null, "", url);
  }
  if (!searching) {
    list.innerHTML = original.html;
    status.textContent = original.status;
    empty.hidden = true;
    showPagers(false);
    list.removeAttribute("aria-busy");
    return;
  }
  list.setAttribute("aria-busy", "true");
  status.textContent = "Searching all filings…";
  try {
    const all = await load();
    if (ticket !== generation) return;
    const matched = filterFilings(all, filters);
    const pages = Math.max(1, Math.ceil(matched.length / FILING_PAGE_SIZE));
    resultPage = Math.max(1, Math.min(resultPage, pages));
    const url = new URL(location.href);
    if (resultPage > 1) url.searchParams.set("fp", String(resultPage));
    else url.searchParams.delete("fp");
    history.replaceState(null, "", url);
    const bounds = pageBounds(resultPage, matched.length, FILING_PAGE_SIZE);
    list.innerHTML = matched.slice((resultPage - 1) * FILING_PAGE_SIZE, resultPage * FILING_PAGE_SIZE).map(filingHtml).join("");
    status.textContent = matched.length ? `Showing ${bounds.first.toLocaleString()}–${bounds.last.toLocaleString()} of ${matched.length.toLocaleString()} matching filings (${all.length.toLocaleString()} searched).` : `No matching filings (${all.length.toLocaleString()} searched).`;
    empty.hidden = matched.length > 0;
    showPagers(true);
    for (const el of document.querySelectorAll<HTMLButtonElement>("[data-search-prev]")) el.disabled = resultPage <= 1;
    for (const el of document.querySelectorAll<HTMLButtonElement>("[data-search-next]")) el.disabled = resultPage >= pages;
    for (const el of document.querySelectorAll("[data-search-position]")) el.textContent = `Page ${resultPage} of ${pages}`;
  } catch {
    if (ticket !== generation) return;
    list.innerHTML = original.html;
    empty.hidden = true;
    showPagers(false);
    status.textContent = "Search could not load. The original page is shown below; use the numbered pages or try Search All Filings again.";
  } finally {
    if (ticket === generation) list.removeAttribute("aria-busy");
  }
}
function restore() {
  const params = new URLSearchParams(location.search);
  for (const k of keys) field(k).value = params.get(k) ?? "";
  const requested = Number(params.get("fp"));
  resultPage = Number.isFinite(requested) ? Math.max(1, Math.floor(requested)) : 1;
  if (keys.slice(1).some(k => field(k).value)) form.querySelector("details")!.open = true;
  void render(false);
}
form.hidden = false;
form.addEventListener("submit", e => { e.preventDefault(); resultPage = 1; void render(); });
form.addEventListener("input", () => { clearTimeout(timer); resultPage = 1; timer = setTimeout(() => void render(), 180); });
form.addEventListener("reset", () => { clearTimeout(timer); setTimeout(() => { resultPage = 1; void render(); }, 0); });
for (const button of document.querySelectorAll("[data-search-prev], [data-search-next]")) button.addEventListener("click", () => {
  resultPage += button.hasAttribute("data-search-next") ? 1 : -1;
  void render().then(() => { status.focus({preventScroll:true}); status.scrollIntoView({block: "center", behavior: "instant"}); });
});
window.addEventListener("popstate", restore);
restore();
