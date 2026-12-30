import { savedDistrict, type District } from "../lib/district";
import { savedCityDistrict } from "../lib/cityDistrict";
import { store } from "../lib/store";
import { safeHref } from "../lib/html";
import { fmtDate } from "../lib/format";
import { selectHomeActivity, type HomeFeed, type HomeKind } from "../lib/homeActivity";
import { followingPreview } from "../lib/homeFollowing";
import { getFollows } from "./follows";
import { wisconsinToday } from "../lib/today";

const status = document.getElementById("home-activity-status")!;
const citySelect = document.getElementById("home-city") as HTMLSelectElement;
const labels = { legislation: "Bills & votes", money: "Campaign money", meetings: "Meetings" };
let kind: HomeKind | "all" = "all";
let scope: "area" | "statewide" = "statewide";
let data: HomeFeed;
let district = savedDistrict();
let citySelection = store.get("bp-home-city") ?? savedCityDistrict()?.t ?? "";
const city = () => {
  return data.cities[citySelection] ? citySelection : "";
};
const element = <K extends keyof HTMLElementTagNameMap>(tag: K, text: string, className = "") => {
  const el = document.createElement(tag); el.textContent = text; el.className = className; return el;
};
let followsVersion = 0;
async function renderFollowing() {
  const version = ++followsVersion;
  const follows = getFollows();
  const section = document.getElementById("home-following")!;
  const note = document.getElementById("home-following-status")!;
  const list = document.getElementById("home-following-rows")!;
  section.hidden = !Object.values(follows).some(ids => ids.length);
  list.replaceChildren();
  if (section.hidden) return;
  note.textContent = "Loading your followed records…";
  const preview = await followingPreview(follows, data, wisconsinToday(), async path => {
    const response = await fetch(path, { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error("followed record unavailable");
    return response.json();
  });
  if (version !== followsVersion) return;
  section.hidden = !preview.total;
  for (const row of preview.rows.slice(0,3)) {
    const li = element("li", "", "border-t border-rule py-3");
    const label = element("p", `Following ${row.following} · ${row.kind === "following" ? "Saved item" : labels[row.kind]}`, "text-small text-granite");
    if (row.date) { const time = element("time", fmtDate(row.date)); time.dateTime=row.date; label.append(" · ",time); }
    const heading = element("h4", "", "t-question mt-1 text-[1.125rem]");
    const href = safeHref(row.href);
    if (href) { const a=element("a",row.title,"underline"); a.href=href; heading.append(a); }
    else heading.textContent=row.title;
    li.append(label,heading,element("p",row.detail,"mt-2 text-small")); list.append(li);
  }
  note.textContent = `Your follows come first, regardless of location. Showing ${Math.min(3,preview.rows.length)} previews, dated records newest first.`
    + (preview.total > 24 ? ` Checked 24 of ${preview.total} saved items; see Following for the full list.` : "")
    + (preview.failed ? ` ${preview.failed} followed record${preview.failed===1?"":"s"} could not load or are unavailable in public data.` : "");
}
function render() {
  const selectedCity = city();
  citySelect.value = selectedCity;
  const members = district ? [data.districts[`assembly-${district.ad}`], data.districts[`senate-${district.sd}`]].filter(Boolean) : [];
  const rows = selectHomeActivity(data, district, selectedCity, scope, kind);
  document.getElementById("home-activity-context")!.textContent = scope === "statewide"
    ? "Across Wisconsin: state government, Wisconsin in Congress, covered cities and legislative campaigns."
    : `Your area: ${district ? `Assembly District ${district.ad}, Senate District ${district.sd}` : "no state districts selected"}${selectedCity ? `; ${data.cities[selectedCity].name} city records` : "; no city selected"}.`;
  const list = document.getElementById("home-activity-rows")!;
  list.replaceChildren();
  for (const r of rows) {
    const li = element("li", "", "border-t border-rule py-4"); li.dataset.homeEntry = r.kind;
    const date = element("p", labels[r.kind]+" · ", "text-small text-granite");
    const time = element("time", fmtDate(r.date)); time.dateTime = r.date; date.append(time);
    const heading = element("h3", "", "t-question mt-1 text-[1.125rem]");
    const href = safeHref(r.href);
    if (href) { const a = element("a", r.title, "underline"); a.href = href; heading.append(a); }
    else heading.textContent = r.title;
    li.append(date, heading, element("p", r.detail, "mt-2 text-small")); list.append(li);
  }
  status.textContent = rows.length ? `Showing ${rows.length} recent records, newest dates first.`
    : scope === "area" && !district && !selectedCity ? "Choose your districts above or select a covered city to see local records."
    : "No matching recent records are available for this selection. This does not mean no activity occurred.";
  const notes = ["Recent records only. Full histories and reporting periods are linked below."];
  if (scope === "area") {
    if (district && members.length < 2) notes.push("A current representative's record is unavailable for one or both selected districts.");
    if (members.some(m => !m.moneyCovered)) notes.push("Campaign receipts are unavailable for one or more selected representatives; missing coverage is not $0.");
    if (selectedCity) notes.push(data.cities[selectedCity].coverage);
    else notes.push("No city is selected. Choose a covered city for its meeting records.");
  } else notes.push("City coverage varies; see the council pages for dates and gaps.");
  if (data.financeAsOf) notes.push(`Finance inputs are retained as of ${data.financeAsOf}; newer source changes are under review.`);
  document.getElementById("home-activity-coverage")!.textContent = notes.join(" ");
  const profiles = document.getElementById("home-activity-profiles")!; profiles.replaceChildren();
  if (scope === "area") for (const p of [...members, ...(selectedCity ? [data.cities[selectedCity]] : [])]) {
    const href = safeHref(p.href); if (!href) continue;
    const a = element("a", `${p.name}: full record`, "underline text-small"); a.href = href; profiles.append(a);
  }
  for (const b of document.querySelectorAll<HTMLButtonElement>("[data-home-scope]")) b.setAttribute("aria-pressed",String(b.dataset.homeScope===scope));
  for (const b of document.querySelectorAll<HTMLButtonElement>("[data-home-kind]")) b.setAttribute("aria-pressed",String(b.dataset.homeKind===kind));
}
async function start() {
  try {
    const response = await fetch("/data/home-activity.json");
    if (!response.ok) throw new Error("activity unavailable");
    data = await response.json();
    for (const [tenant, value] of Object.entries(data.cities)) {
      const option = element("option", value.name); option.value = tenant; citySelect.append(option);
    }
    scope = district || city() ? "area" : "statewide";
    render();
    document.getElementById("home-scope-controls")!.hidden = false;
    document.getElementById("home-kind-controls")!.hidden = false;
    for (const b of document.querySelectorAll<HTMLButtonElement>("[data-home-scope]")) b.addEventListener("click",()=>{scope=b.dataset.homeScope as typeof scope;render();});
    for (const b of document.querySelectorAll<HTMLButtonElement>("[data-home-kind]")) b.addEventListener("click",()=>{kind=b.dataset.homeKind as typeof kind;render();});
    citySelect.addEventListener("change",()=>{citySelection=citySelect.value;store.set("bp-home-city",citySelection);scope="area";kind=citySelection?"meetings":"all";render();});
  } catch {
    status.textContent = "Local activity could not load. Showing the statewide preview; reload to try again.";
  }
  void renderFollowing();
}
window.addEventListener("storage",event=>{if(event.key==="bp-follows"||event.key===null)void renderFollowing();});
window.addEventListener("pageshow",event=>{if(event.persisted)void renderFollowing();});
window.addEventListener("bp-location-change",(event)=>{
  const detail = (event as CustomEvent<{district: District | null; city: string}>).detail;
  district = detail ? detail.district : savedDistrict();
  citySelection = detail ? detail.city : store.get("bp-home-city") ?? savedCityDistrict()?.t ?? "";
  if (data) { scope=district||city()?"area":"statewide"; render(); }
});
void start();
