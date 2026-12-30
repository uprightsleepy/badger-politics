/** Governor results, exact cycle sums, disclosures, and narrow-screen comparisons. */
import assert from "node:assert/strict";
import Database from "better-sqlite3";
import { serveDist, launchBrowser, blockThirdPartyAssets } from "./lib/serve.mjs";
import { gotoLayoutReady } from "./lib/readiness.mjs";

const server = await serveDist(8950);
const origin = "http://127.0.0.1:8950";
const db = new Database(process.env.WI_DATABASE_PATH ?? "../data/wi.sqlite", {readonly:true});
const browser = await launchBrowser();
const page = await browser.newPage();
await blockThirdPartyAssets(page,origin);
const errors = [];
page.on("pageerror",e => errors.push(e.message));
const money = amount => amount.toLocaleString("en-US",{style:"currency",currency:"USD",minimumFractionDigits:2});
const cards = '[data-money-period="2026"]:not([hidden]) [data-campaign]';
const checkComparisonBars = async period => {
  const scope = `[data-money-period="${period}"][data-money-scope="all"]:not([hidden])`;
  const dates = [`${Number(period)-1}-01-01`,`${period}-12-31`];
  const sittingRecipient = "person_id IN (SELECT id FROM people WHERE current_role IN ('Representative','Senator'))";
  const committeeTotals = `SELECT SUM(amount) AS total, COUNT(DISTINCT person_id) AS recipients
    FROM contributions WHERE date BETWEEN ? AND ? AND ${sittingRecipient} AND from_type='Registrant'
    AND from_entity_id IS NOT NULL GROUP BY from_entity_id`;
  const expected = {
    'top-cmte':db.prepare(`${committeeTotals} ORDER BY total DESC LIMIT 20`).all(...dates),
    'top-leg':db.prepare(`SELECT SUM(c.amount) AS total FROM contributions c JOIN people p ON p.id=c.person_id
      WHERE c.date BETWEEN ? AND ? AND ${sittingRecipient} GROUP BY c.person_id ORDER BY total DESC LIMIT 20`).all(...dates),
    reach:db.prepare(`${committeeTotals} ORDER BY recipients DESC, total DESC LIMIT 20`).all(...dates),
    occ:db.prepare(`SELECT SUM(amount) AS total FROM contributions WHERE date BETWEEN ? AND ? AND ${sittingRecipient}
      AND from_type='Individual' AND occupation IS NOT NULL AND TRIM(occupation)!=''
      GROUP BY LOWER(TRIM(occupation)) ORDER BY total DESC LIMIT 10`).all(...dates),
    party:db.prepare(`SELECT SUM(c.amount) AS total FROM contributions c JOIN people p ON p.id=c.person_id
      WHERE c.date BETWEEN ? AND ? AND ${sittingRecipient} GROUP BY p.party ORDER BY p.party IS NULL, p.party`).all(...dates),
  };
  const sitting = db.prepare("SELECT COUNT(*) AS n FROM people WHERE current_role IN ('Representative','Senator')").get().n;
  const lists = await page.$$eval(`${scope} section:not([aria-labelledby^="mix-"])`, sections => sections.flatMap(section => {
    const rows = [...section.querySelectorAll('ol > li, ul:not([data-money-sources]) > li')];
    if (!rows.length) return [];
    return [{key:section.getAttribute('aria-labelledby').replace(/-\d+-all$/,''), rows:rows.map(row => ({
      amount:Number(row.querySelector('span.ml-auto')?.textContent.replace(/[^\d.-]/g,'')),
      recipients:row.textContent.match(/To ([\d,]+) of ([\d,]+) legislators/)?.slice(1).map(v=>Number(v.replaceAll(',',''))),
      width:row.querySelector('[data-money-bar] > span')?.style.width,
    }))}];
  }));
  assert.equal(lists.length,5,'all five overview rankings remain available');
  for (const list of lists) {
    const values = expected[list.key];
    const reach = list.key === 'reach';
    assert.equal(list.rows.length,values.length,`${list.key} keeps all SQLite ranking entries`);
    const maximum = reach ? sitting : Math.max(...values.map(r=>r.total));
    const signed = values.some(r=>r.total<0);
    for (const [i,row] of list.rows.entries()) {
      assert.equal(row.amount,Math.round(values[i].total),`${list.key} amount matches SQLite`);
      if (reach) assert.deepEqual(row.recipients,[values[i].recipients,sitting],'reach and denominator match SQLite');
      if (signed && !reach) assert.equal(row.width,undefined,'refunds keep signed figures without bars');
      else {
        assert.ok(row.width,'each comparison has a bar, including expanded rows');
        const value = reach ? values[i].recipients : values[i].total;
        assert.ok(Math.abs(parseFloat(row.width)-value/maximum*100)<0.001,'bar agrees with its SQLite measure');
      }
    }
  }
  const totals = db.prepare(`SELECT SUM(amount) total,
    SUM(CASE WHEN from_type='Individual' THEN amount ELSE 0 END) individuals,
    SUM(CASE WHEN from_type='Registrant' THEN amount ELSE 0 END) committees
    FROM contributions WHERE date BETWEEN ? AND ? AND ${sittingRecipient}`).get(`${Number(period)-1}-01-01`,`${period}-12-31`);
  const shares = [totals.individuals,totals.committees,totals.total-totals.individuals-totals.committees].filter(v=>v!==0);
  const widths = await page.$$eval(`${scope} [data-money-slice]`, els=>els.map(el=>parseFloat(el.getAttribute('stroke-dasharray'))));
  assert.equal(widths.length,shares.length);
  shares.forEach((value,i)=>assert.ok(Math.abs(widths[i]-value/totals.total*100)<0.001,'source share matches SQLite'));
  assert.ok(Math.abs(widths.reduce((sum,value)=>sum+value,0)-100)<0.001,'donut accounts for the complete total');
  const offsets = await page.$$eval(`${scope} [data-money-slice]`,els=>els.map(el=>-Number(el.getAttribute('stroke-dashoffset'))));
  let end=0;
  widths.forEach((value,i)=>{assert.ok(Math.abs(offsets[i]-end)<0.001,'slices meet without overlap');end+=value;});
};
try {
  for (const width of [320,390,768,1280]) {
    await page.setViewport({width,height:900});
    await gotoLayoutReady(page,origin+"/money/?period=2026");
    await page.waitForSelector(cards);
    for (const [id,label] of [[16621,"Not Elected · 2026"],[16295,"Elected Governor · 2026"]]) {
      const card = `${cards}[data-campaign="${id}"]`;
      const expected = db.prepare(`SELECT
        SUM(CASE WHEN direction='INCOMING' THEN amount ELSE 0 END) AS receipts,
        SUM(CASE WHEN direction='OUTGOING' THEN amount ELSE 0 END) AS spending
        FROM state_campaign_transactions WHERE filer_entity_id=? AND date BETWEEN '2025-01-01' AND '2026-12-31'`).get(id);
      assert.deepEqual(await page.$$eval(`${card} [data-campaign-totals] dd`,els=>els.map(e=>e.textContent.trim())),[money(expected.receipts),money(expected.spending)]);
      assert.equal(await page.$eval(`${card} [data-campaign-cycle]`,el=>el.textContent.trim()),"2025–2026 Totals");
      assert.ok((await page.$eval(`${card} [data-campaign-election]`,el=>el.textContent)).includes(label));
      assert.match(await page.$eval(`${card} [data-campaign-election] a`,el=>el.href),/^https:\/\/elections\.wi\.gov\/sites\/default\/files\/documents\/.+Signed\.pdf#page=1$/);
      await page.click(`${card} details:first-of-type summary`);
      assert.ok((await page.$eval(`${card} details[open]`,el=>el.innerText)).includes("Some filings or amendments may be missing"));
      await page.click(`${card} details:last-of-type summary`);
      assert.ok(await page.$$eval(`${card} details[open] dl dd`,els=>els.length)>0,"donor details stay available");
    }
    assert.ok((await page.$eval("#understanding-totals",el=>el.innerText)).includes("across all available years"));
    assert.ok(await page.evaluate(()=>Math.max(document.documentElement.scrollWidth,document.body.scrollWidth)<=innerWidth+1),`${width}px overflow`);
    // The overview keeps the complete rankings, with a shorter first view.
    const ranking = '[aria-labelledby="top-leg-2026-all"]';
    assert.equal(await page.$$eval(`${ranking} ol:first-of-type > li`,els=>els.filter(el=>!el.closest('details')).length),5);
    await page.click(`${ranking} summary`);
    assert.equal(await page.$$eval(`${ranking} ol > li`,els=>els.length),20);
    await checkComparisonBars('2026');
    await page.select('[data-money-period-select]','2024');
    await page.waitForFunction(()=>document.querySelector('[data-money-period="2024"][data-money-scope="all"]:not([hidden])'));
    assert.equal(await page.$$eval('[data-campaign]',els=>els.filter(el=>el.getClientRects().length).length),0,"2024 cannot borrow 2026 candidates/outcomes");
    await checkComparisonBars('2024');
    await page.select('[data-money-period-select]','all');
    await page.waitForSelector('[data-money-period="all"]:not([hidden]) [data-campaign]');
    assert.ok((await page.$eval('[data-money-period="all"] [data-campaign-election]',el=>el.textContent)).includes('2026'));
  }
  await page.setJavaScriptEnabled(false);
  // Animation-frame readiness intentionally cannot run with page scripts disabled.
  await page.goto(origin+'/money/',{waitUntil:'load'});
  assert.ok(await page.$('nav[aria-label="On this page"] a[href="#understanding-totals"]'));
  // Governor cards are only in the current default if the build cycle is 2026.
  if (await page.$(`${cards}`)) assert.equal(await page.$$eval(cards,els=>els.length),2);
  assert.deepEqual(errors,[]);
  console.log('Campaign money: certified outcomes, exact cycle sums, all-history context, disclosures, rankings, no-JS navigation and four widths passed.');
} finally { await browser.close(); server.close(); db.close(); }
