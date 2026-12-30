import assert from "node:assert/strict";
import test from "node:test";
import { followingPreview } from "../../src/lib/homeFollowing.ts";

const empty = () => ({ bills: [], legislators: [], committees: [], districts: [], races: [], council: [] });
const feed = { statewide: [], cities: {}, districts: {
  'assembly-14': { name: 'Member', href: '/legislators/member/', rows: [
    { id: 'money:member', date: '2026-12-01', kind: 'money', title: 'Member receipts', detail: 'Individuals aggregated.', href: '/legislators/member/#money' }
  ] }
} };
test('follow preview covers every follow kind and keeps old out-of-area records ahead of general activity', async () => {
  const follows = { bills:['2013s-dec-ab1'], legislators:['former-member'], committees:['committee'], districts:['assembly-14'], races:['senate-5'], council:['green-bay/member'] };
  const payloads = {
    '/api/v1/bills/2013s-dec/ab1.json': { identifier:'AB 1', title:'Old bill', actions:[{date:'2013-12-02',description:'Introduced'},{date:'2028-01-01',description:'Future'}] },
    '/api/v1/legislators/former-member.json': {name:'Former member',votes:[{date:'2026-01-02',option:'yes',identifier:'AB 2',motion:'Passage'}]},
    '/api/v1/committees/committee.json': {name:'Committee',past_hearings:[{date:'2026-01-03',location:'Capitol'}],upcoming_hearings:[{date:'2028-01-01'}]},
    '/api/v1/local/green-bay/member.json': {name:'Council member',votes:[{date:'2026-01-04',value:'Aye',matter_file:'26-1',title:'Item'}]},
  };
  const result = await followingPreview(follows,feed,'2026-12-28',async path => { assert.ok(path in payloads,path); return payloads[path]; });
  assert.equal(result.total,6);
  assert.equal(result.rows.length,6);
  assert.equal(result.rows[0].kind,'money');
  assert.ok(result.rows.some(r => r.date==='2013-12-02'));
  assert.ok(result.rows.some(r => r.title.includes('2026') && r.date===null));
  assert.doesNotMatch(JSON.stringify(result),/Future|2028/);
});
test('follow preview handles unavailable records without claiming nothing happened', async () => {
  const result = await followingPreview({...empty(),bills:['2025-ab1'],committees:['empty']},feed,'2026-12-28',async path=>{
    if(path.includes('/bills/')) throw Error('404');
    return {name:'Empty committee',past_hearings:[]};
  });
  assert.equal(result.failed,1);
  assert.equal(result.rows.length,2);
  assert.ok(result.rows.every(r=>r.date===null));
  assert.match(result.rows[0].detail+result.rows[1].detail,/unavailable|could not load/i);
});
test('follow preview validates identifiers, deduplicates and bounds homepage requests', async () => {
  const calls=[];
  const result=await followingPreview({...empty(),bills:['../../private','2025-ab1','2025-ab1',...Array.from({length:40},(_,i)=>`2025-ab${i+2}`)]},feed,'2026-12-28',async path=>{calls.push(path);return {identifier:'AB',actions:[]};});
  assert.equal(result.total,41);
  assert.equal(result.rows.length,24);
  assert.equal(calls.length,24);
  assert.equal(new Set(calls).size,24);
});
test('following a current legislator includes aggregate campaign activity without another API download', async () => {
  const result=await followingPreview({...empty(),legislators:['member']},feed,'2026-12-28',async()=>assert.fail('unnecessary request'));
  assert.equal(result.rows[0].kind,'money');
  assert.equal(result.rows[0].href,'/legislators/member/#money');
});
test('bill preview uses the final recorded action when several share a date', async () => {
  const result=await followingPreview({...empty(),bills:['2025-ab1']},feed,'2026-12-28',async()=>({identifier:'AB 1',actions:[
    {date:'2026-04-03',description:'Report approved'},
    {date:'2026-04-03',description:'Published 4-4-2026'},
  ]}));
  assert.match(result.rows[0].title,/Published 4-4-2026/);
});
test('a followed legislator and district share one preview and retain both reasons', async () => {
  const result=await followingPreview({...empty(),legislators:['member'],districts:['assembly-14']},feed,'2026-12-28',async()=>assert.fail('unnecessary request'));
  assert.equal(result.total,2);
  assert.equal(result.rows.length,1);
  assert.match(result.rows[0].following,/Member/);
  assert.match(result.rows[0].following,/Assembly District 14/);
});
test('the same bill number in different sessions remains distinguishable in following labels', async () => {
  const result=await followingPreview({...empty(),bills:['2023-ab1','2025-ab1']},feed,'2026-12-28',async()=>({identifier:'AB 1',actions:[]}));
  assert.equal(new Set(result.rows.map(r=>r.following)).size,2);
  assert.ok(result.rows.some(r=>r.following.includes('2023')));
  assert.ok(result.rows.some(r=>r.following.includes('2025')));
});
