/** Verify every static filing page against SQLite, then exercise global search. */
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { parse } from "parse5";
import Database from "better-sqlite3";
import { serveDist, launchBrowser } from "./lib/serve.mjs";
import { gotoLayoutReady } from "./lib/readiness.mjs";
const base = process.env.BASE_URL ?? "http://127.0.0.1:8957";
const server = process.env.BASE_URL ? null : await serveDist(8957);
const db = new Database(process.env.WI_DATABASE_PATH ?? "../data/wi.sqlite", {readonly:true});
const filings = db.prepare(`SELECT t.*,c.name AS filer_name,c.committee_type AS filer_type_name FROM cf_transactions t
  LEFT JOIN cf_committees c ON c.entity_id=t.filer_entity_id WHERE t.stance IS NOT NULL AND t.related_name IS NOT NULL
  AND COALESCE(t.filer_type,'') NOT IN ('State Candidate','Federal Candidate') ORDER BY t.date DESC,t.amount DESC LIMIT 100000`).all();
const conduits = db.prepare(`SELECT c.name AS conduit,t.final_recipient_name AS recipient,SUM(t.amount) AS total,COUNT(*) AS n
  FROM cf_transactions t JOIN cf_committees c ON c.entity_id=t.filer_entity_id WHERE t.final_recipient_name IS NOT NULL
  GROUP BY c.name,t.final_recipient_name ORDER BY total DESC LIMIT 60`).all();
const currency = new Intl.NumberFormat("en-US", {style:"currency",currency:"USD",minimumFractionDigits:2,maximumFractionDigits:2});
const dollar = n => currency.format(n);
const href = p => p === 1 ? '/money/independent/' : `/money/independent/page/${p}/`;
const flatten = n => [n,...(n.childNodes??[]).flatMap(flatten)];
const attr = (n,key) => n.attrs?.find(a=>a.name===key)?.value;
const text = n => n.value ?? (n.childNodes??[]).map(text).join('');
const browser = await launchBrowser();
const page = await browser.newPage();
await page.setRequestInterception(true);
let failSearch = false;
page.on('request',r => failSearch && r.url().endsWith('/data/outside-spending.json') ? r.abort()
  : new URL(r.url()).origin===new URL(base).origin || r.url().startsWith('data:') ? r.continue() : r.abort());
const errors=[];
page.on('pageerror',e=>errors.push(e.message));
const ids=()=>page.$$eval('[data-filing-row]',rows=>rows.filter(r=>r.getClientRects().length).map(r=>Number(r.dataset.filingId)));
const settled=()=>page.waitForFunction(()=>!document.querySelector('#filing-list').hasAttribute('aria-busy') && !document.querySelector('#filing-filter-status').textContent.includes('Searching'));
const setFilters=async values=>{
  await page.$eval('#filing-search',(form,v)=>{for(const k of ['q','group','candidate','stance','from','to']) form.elements.namedItem(k).value=v[k]??'';form.requestSubmit();},values);
  await settled();
};
try {
  const actual=[];
  for(let p=1;p<=Math.max(1,Math.ceil(filings.length/50));p++) {
    const response=await fetch(base+href(p));assert.equal(response.status,200);
    const nodes=flatten(parse(await response.text()));
    const rows=nodes.filter(n=>attr(n,'data-filing-row')!==undefined);
    assert.ok(rows.length<=50,`page ${p} stays bounded`);
    actual.push(...rows.map(row=>{const children=flatten(row);return {
      id:Number(attr(row,'data-filing-id')),amount:text(children.find(n=>attr(n,'data-filing-amount')!==undefined)).trim(),text:text(row),date:attr(children.find(n=>n.tagName==='time'),'datetime'),links:children.filter(n=>n.tagName==='a').map(n=>attr(n,'href')),labels:children.filter(n=>n.tagName==='dt').map(text),
    };}));
  }
  assert.deepEqual(actual.map(r=>r.id),filings.map(f=>f.id),'all static pages preserve every filing in source order without JavaScript');
  for(const [i,f] of filings.entries()) {
    const row=actual[i];assert.equal(row.amount,dollar(f.amount));assert.equal(row.date,f.date);assert.ok(row.labels.includes('Paid To'));
    for(const value of [f.filer_name,f.filer_type_name,f.related_name,f.related_office,f.related_district,f.other_name,f.report_id!=null?f.report_name:null,f.other_name?f.purpose?.toLowerCase():null].filter(Boolean)) assert.ok(row.text.includes(value),`filing ${f.id} preserves ${value}`);
    assert.ok(row.text.includes(`Transaction ID ${f.id}`));
    assert.ok(row.links.includes(`https://campaignfinance.wi.gov/browse-data/registrant/${f.filer_entity_id}`));
    if(f.report_id!=null)assert.ok(row.links.includes(`https://campaignfinance.wi.gov/browse-data/report/${f.report_id}`));
  }
  const index=await fetch(base+'/data/outside-spending.json').then(r=>r.json());
  assert.deepEqual(index.map(r=>r.id),filings.map(f=>f.id));
  const allowed=['id','date','amount','stance','related_name','related_office','related_district','purpose','other_name','filer_entity_id','report_id','report_name','filer_name','filer_type'].sort();
  index.forEach((row,i)=>{assert.deepEqual(Object.keys(row).sort(),allowed,'search exports only displayed filing fields');for(const key of allowed)assert.equal(row[key],key==='filer_type'?filings[i].filer_type_name:filings[i][key]);});
  await page.setViewport({width:1280,height:1000});await gotoLayoutReady(page,base+href(1));
  assert.equal((await ids()).length,Math.min(50,filings.length));
  for(const stance of ['for','against']) {
    await setFilters({stance});const expected=filings.filter(f=>f.stance.toLowerCase()===stance);
    assert.deepEqual(await ids(),expected.slice(0,50).map(f=>f.id));
    if(expected.length>50){
      const buttons=await page.$$('[data-search-next]');await buttons.at(-1).focus();await page.keyboard.press('Enter');
      await settled();assert.deepEqual(await ids(),expected.slice(50,100).map(f=>f.id));
      await page.waitForFunction(()=>document.activeElement?.id==='filing-filter-status');
      await page.keyboard.press('Tab');assert.ok(await page.$eval('[data-search-prev]',el=>el===document.activeElement),'bottom paging resumes keyboard navigation at new results');
    }
  }
  const far=filings.at(-1);
  await setFilters({q:String(far.id),group:far.filer_name??'',candidate:far.related_name??'',from:far.date,to:far.date,stance:far.stance.toLowerCase()});
  assert.ok((await ids()).includes(far.id),'combined search reaches beyond initial page');
  await page.reload({waitUntil:'domcontentloaded'});await settled();assert.ok((await ids()).includes(far.id),'URL restores all filters');
  await page.goto(base+'/following/',{waitUntil:'domcontentloaded'});await page.goBack({waitUntil:'domcontentloaded'});await settled();assert.ok((await ids()).includes(far.id),'Back restores global search');
  await setFilters({q:'no-such-filing-xyz'});assert.deepEqual(await ids(),[]);assert.ok(await page.$eval('#filing-no-match',el=>!el.hidden));
  await page.click('#filing-search button[type="reset"]');await page.waitForFunction(()=>document.querySelectorAll('[data-filing-row]').length===50);
  const axe=await readFile(new URL('../node_modules/axe-core/axe.min.js',import.meta.url),'utf8');
  for(const path of [href(1),'/money/independent/conduits/']) {
    await gotoLayoutReady(page,base+path);
    if(path.includes('conduits')) {
      const flows=await page.$$eval('[data-conduit-row]',rows=>rows.map(r=>({text:r.textContent,amount:r.querySelector('[data-conduit-amount]').textContent.trim()})));
      assert.equal(flows.length,conduits.length);
      conduits.forEach((c,i)=>{assert.equal(flows[i].amount,dollar(c.total));assert.ok(flows[i].text.includes(c.conduit)&&flows[i].text.includes(c.recipient)&&flows[i].text.includes(c.n.toLocaleString('en-US')));});
    }
    for(const width of [320,390,768,1280]) {
      await page.setViewport({width,height:1000});
      for(const scale of [1,1.25]) {
        await page.evaluate(s=>document.documentElement.style.fontSize=`${s*100}%`,scale);
        const layout=await page.evaluate(()=>({spill:Math.max(document.documentElement.scrollWidth,document.body.scrollWidth)-innerWidth,split:[...document.querySelectorAll('[data-filing-amount],[data-conduit-amount]')].some(el=>{const range=document.createRange();range.selectNodeContents(el);return new Set([...range.getClientRects()].map(r=>r.top)).size>1;})}));
        assert.ok(layout.spill<=1&&!layout.split,`${path} ${width}px/${scale}: no overflow or split amounts`);
      }
    }
    await page.evaluate(()=>document.documentElement.style.fontSize='100%');await page.evaluate(axe);
    assert.deepEqual(await page.evaluate(async()=>(await axe.run(document,{runOnly:['wcag2a','wcag2aa','wcag21aa','wcag22aa','best-practice']})).violations.map(v=>({id:v.id,nodes:v.nodes.length}))),[]);
  }
  for(const width of [320,390,768,1280]) {
    await page.setViewport({width,height:1000});
    const largest = filings.reduce((best, filing, i) => Math.abs(filing.amount) > Math.abs(filings[best].amount) ? i : best, 0);
    for(const index of new Set([0,Math.floor(filings.length/2),filings.length-1,largest])) {
      await gotoLayoutReady(page,base+href(Math.floor(index/50)+1));const selector=`[data-filing-id="${filings[index].id}"]`;
      await page.$eval(selector,el=>el.scrollIntoView({block:'center',behavior:'instant'}));
      assert.equal(await page.$eval(`${selector} [data-filing-amount]`,el=>el.innerText.trim()),dollar(filings[index].amount));
      for(const scale of [1,1.25]) {
        await page.evaluate(s=>document.documentElement.style.fontSize=`${s*100}%`,scale);
        assert.ok(await page.$eval(`${selector} [data-filing-amount]`,el=>{const range=document.createRange();range.selectNodeContents(el);return new Set([...range.getClientRects()].map(r=>r.top)).size===1 && el.getBoundingClientRect().right<=innerWidth && el.getBoundingClientRect().left>=0;}),'even the largest filing amount remains intact at enlarged text sizes');
      }
      await page.evaluate(()=>document.documentElement.style.fontSize='100%');
      await page.focus(`${selector} a`);
      const next=await page.evaluateHandle(()=>{const links=[...document.querySelectorAll('a[href],button:not([disabled]),input,select,summary')].filter(el=>el.getClientRects().length);return links[links.indexOf(document.activeElement)+1];});
      await page.keyboard.press('Tab');assert.ok(await page.evaluate(n=>document.activeElement===n,next),'filing links remain keyboard navigable');await next.dispose();
    }
  }
  failSearch=true;await gotoLayoutReady(page,base+href(1)+'?q=failed-fetch');
  await page.waitForFunction(()=>document.querySelector('#filing-filter-status').textContent.includes('could not load'));
  assert.equal((await ids()).length,50,'failed search retains static records');
  failSearch=false;await page.click('#filing-search button[type="submit"]');await settled();assert.equal((await ids()).length,0,'retry succeeds');
  await page.setJavaScriptEnabled(false);await page.goto(base+href(Math.ceil(filings.length/50)),{waitUntil:'load'});
  assert.ok((await ids()).includes(far.id),'last page works without JavaScript');assert.deepEqual(errors,[]);
  console.log(`Outside spending: ${filings.length} filings on ${Math.ceil(filings.length/50)} static pages and ${conduits.length} conduit flows match SQLite; global filters, provenance, no-JS, four widths, enlarged amounts, keyboard and accessibility passed.`);
} finally {await browser.close();server?.close();db.close();}
