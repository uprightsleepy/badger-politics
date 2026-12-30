/** Outside spending keeps every filing, its provenance, and independent filters. */
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import Database from "better-sqlite3";
import { serveDist, launchBrowser } from "./lib/serve.mjs";
import { gotoLayoutReady } from "./lib/readiness.mjs";

const base = process.env.BASE_URL ?? "http://127.0.0.1:8957";
const server = process.env.BASE_URL ? null : await serveDist(8957);
const db = new Database(process.env.WI_DATABASE_PATH ?? "../data/wi.sqlite", { readonly: true });
const filings = db.prepare(`SELECT t.*, c.name AS filer_name FROM cf_transactions t
  LEFT JOIN cf_committees c ON c.entity_id=t.filer_entity_id
  WHERE t.stance IS NOT NULL AND t.related_name IS NOT NULL
  AND COALESCE(t.filer_type,'') NOT IN ('State Candidate','Federal Candidate')
  ORDER BY t.date DESC,t.amount DESC LIMIT 100000`).all();
const conduits = db.prepare(`SELECT c.name AS conduit,t.final_recipient_name AS recipient,
  SUM(t.amount) AS total,COUNT(*) AS n FROM cf_transactions t
  JOIN cf_committees c ON c.entity_id=t.filer_entity_id WHERE t.final_recipient_name IS NOT NULL
  GROUP BY c.name,t.final_recipient_name ORDER BY total DESC LIMIT 60`).all();
const dollar = n => `${Math.round(n)<0?"-":""}$${Math.abs(Math.round(n)).toLocaleString("en-US")}`;
const browser = await launchBrowser();
const page = await browser.newPage();
await page.setCacheEnabled(false);
await page.setRequestInterception(true);
page.on("request", r => new URL(r.url()).origin === new URL(base).origin || r.url().startsWith("data:") ? r.continue() : r.abort());
const errors = [];
page.on("pageerror", e => errors.push(e.message));
const visibleIds = () => page.$$eval("[data-filing-row]", rows => rows.filter(r => r.getClientRects().length > 0).map(r => Number(r.dataset.filingId)));
try {
  await page.setViewport({width:1280,height:1000});
  await gotoLayoutReady(page,base+"/money/independent/");
  assert.equal(await page.$$eval('[data-filing-row] dt',els=>els.filter(e=>e.textContent.trim()==="Paid To").length),filings.length,"each filing explicitly labels the payee separately from the campaign");
  const actual = await page.$$eval("[data-filing-row]", rows => rows.map(row => ({
    id:Number(row.dataset.filingId),amount:row.querySelector('[data-filing-amount]').textContent.trim(),
    text:row.textContent,date:row.querySelector('time').getAttribute('datetime'),links:[...row.querySelectorAll('a')].map(a=>a.href),
  })));
  assert.deepEqual(actual.map(r=>r.id),filings.map(f=>f.id),"every filing remains in the original order");
  for(const [i,f] of filings.entries()) {
    const row=actual[i];
    assert.equal(row.amount,dollar(f.amount));
    assert.equal(row.date,f.date);
    for(const value of [f.filer_name,f.filer_type,f.related_name,f.related_office,f.related_district,f.other_name,f.report_id!=null?f.report_name:null,f.other_name?f.purpose?.toLowerCase():null].filter(Boolean)) assert.ok(row.text.includes(value),`filing ${f.id} preserves ${value}`);
    assert.ok(row.text.includes(`Transaction ID ${f.id}`));
    assert.ok(row.links.includes(`https://campaignfinance.wi.gov/browse-data/registrant/${f.filer_entity_id}`));
    if(f.report_id!=null)assert.ok(row.links.includes(`https://campaignfinance.wi.gov/browse-data/report/${f.report_id}`));
  }
  const flows=await page.$$eval('[data-conduit-row]',rows=>rows.map(r=>({text:r.textContent,amount:r.querySelector('[data-conduit-amount]').textContent.trim()})));
  assert.equal(flows.length,conduits.length);
  conduits.forEach((c,i)=>{assert.equal(flows[i].amount,dollar(c.total));assert.ok(flows[i].text.includes(c.conduit));assert.ok(flows[i].text.includes(c.recipient));assert.ok(flows[i].text.includes(c.n.toLocaleString("en-US")));});
  for(const stance of ["for","against"]) {
    await page.click(`[data-facet="${stance}"]`);
    assert.deepEqual(await visibleIds(),filings.filter(f=>f.stance.toLowerCase()===stance).map(f=>f.id));
  }
  await page.click('[data-facet=""]');
  await page.$eval('#filing-filter',(input,q)=>{input.value=q;input.dispatchEvent(new Event('input',{bubbles:true}));},String(filings[0].id));
  assert.deepEqual(await visibleIds(),[filings[0].id]);
  const matchingStance=filings[0].stance.toLowerCase();
  await page.click(`[data-facet="${matchingStance==='for'?'against':'for'}"]`);
  assert.deepEqual(await visibleIds(),[],"query and stance filters combine");
  await page.click(`[data-facet="${matchingStance}"]`);
  assert.deepEqual(await visibleIds(),[filings[0].id]);
  await page.click('[data-facet=""]');
  await page.reload({waitUntil:"domcontentloaded"});
  await page.waitForFunction(()=>document.querySelector('#filing-filter').value.length>0);
  assert.deepEqual(await visibleIds(),[filings[0].id],"shared search URL survives reload");
  await page.$eval('#filing-filter',input=>{input.value='no-such-filing-xyz';input.dispatchEvent(new Event('input',{bubbles:true}));});
  assert.deepEqual(await visibleIds(),[]);
  assert.ok(await page.$eval('#filing-no-match',el=>!el.classList.contains('hidden')&&el.textContent.includes('No filings match')));
  await page.click('[data-filter-clear="filing-filter"]');
  assert.equal((await visibleIds()).length,filings.length);
  const axe=await readFile(new URL('../node_modules/axe-core/axe.min.js',import.meta.url),'utf8');
  for(const width of [320,390,768,1280]) {
    await page.setViewport({width,height:1000});
    for(const scale of [1,1.25]) {
      await page.evaluate(s=>document.documentElement.style.fontSize=`${s*100}%`,scale);
      const layout=await page.evaluate(()=>({spill:Math.max(document.documentElement.scrollWidth,document.body.scrollWidth)-innerWidth,
        split:[...document.querySelectorAll('[data-filing-amount],[data-conduit-amount]')].some(el=>{const range=document.createRange();range.selectNodeContents(el);return new Set([...range.getClientRects()].map(r=>r.top)).size>1;})}));
      assert.ok(layout.spill<=1&&!layout.split,`${width}px/${scale}: no overflow or split amounts`);
    }
  }
  await page.evaluate(()=>document.documentElement.style.fontSize='100%');
  // Exercise distant rows and keyboard focus destinations after viewport changes.
  const checkScrolledFiling=async(index)=>{
    const selector=`[data-filing-id="${filings[index].id}"]`;
    // Avoid racing the site's smooth-scroll animation in this visibility assertion.
    await page.$eval(`${selector} [data-filing-amount]`,el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    await page.waitForFunction(sel=>{
      const el=document.querySelector(sel), amount=el.querySelector('[data-filing-amount]');
      const box=amount.getBoundingClientRect();
      return box.height>0&&box.bottom>0&&box.top<innerHeight;
    },{timeout:5000},selector);
    assert.equal(await page.$eval(`${selector} [data-filing-amount]`,el=>el.innerText.trim()),dollar(filings[index].amount));
    await page.focus(`${selector} a`);
    const nextLink=await page.evaluateHandle(()=>{
      const links=[...document.querySelectorAll('a[href]')];
      return links.slice(links.indexOf(document.activeElement)+1).find(el=>el.getClientRects().length>0);
    });
    assert.ok(nextLink.asElement(),"a filing has a following keyboard destination");
    await page.keyboard.press('Tab');
    assert.ok(await page.evaluate(expected=>document.activeElement===expected,nextLink),"Tab advances to the next link, including after a single-link filing");
    await nextLink.dispose();
    assert.ok(await page.evaluate(()=>Math.max(document.documentElement.scrollWidth,document.body.scrollWidth)-innerWidth<=1));
  };
  for(const width of [320,390,768,1280]) {
    await page.setViewport({width,height:1000});
    for(const index of [0,Math.floor(filings.length/2),filings.length-1]) await checkScrolledFiling(index);
  }
  // A report link is optional. The filing remains navigable when it is absent.
  const optionalReport=await page.$(`[data-filing-id="${filings[0].id}"] a[href*="/browse-data/report/"]`);
  if(optionalReport) {
    const markup=await optionalReport.evaluate(el=>{const saved=el.outerHTML;el.remove();return saved;});
    await checkScrolledFiling(0);
    await page.$eval(`[data-filing-id="${filings[0].id}"] span.basis-full`,(el,html)=>el.insertAdjacentHTML('beforeend',html),markup);
  }
  await page.evaluate(()=>window.scrollTo(0,0));
  // Audit the visible financial fields and controls without thousands of identical offscreen rows.
  await page.evaluate(()=>document.querySelectorAll('[data-filing-row]').forEach((el,i)=>{if(i>3)el.hidden=true;}));
  await page.evaluate(axe);
  const violations=await page.evaluate(async()=>(await axe.run(document,{runOnly:['wcag2a','wcag2aa','wcag21aa','wcag22aa','best-practice']})).violations.map(v=>({id:v.id,nodes:v.nodes.length})));
  assert.deepEqual(violations,[]);
  await page.setJavaScriptEnabled(false);
  await page.goto(base+'/money/independent/',{waitUntil:'load'});
  assert.equal(await page.$$eval('[data-filing-row]',els=>els.length),filings.length,"all records exist without JavaScript");
  await checkScrolledFiling(filings.length-1);
  assert.deepEqual(errors,[]);
  console.log(`Outside spending: ${filings.length} filings and ${conduits.length} conduit flows match SQLite; provenance, filters, no-JS completeness, four widths, enlarged amounts and accessibility passed.`);
} finally {await browser.close();server?.close();db.close();}
