# scraper/

Thin wrappers around external data sources. openstates-scrapers (GPL-3.0)
is pinned as a submodule and only ever invoked via its CLI (`os-update`);
its modules are never imported and its code never copied in-tree. Runtime
patches live in `pipeline/patches/` (see its README for upstream intent)
and are applied by `scrape.py` before every run.

## Source policy review (2026-09-07)

Use `http.session()` for every network request, including enrichment and one-off
data tools. The upstream Wisconsin CLI receives the same transport through
`0003-wi-source-access.patch`. No browser impersonation, disabled TLS checks,
unreviewed redirects, or unthrottled fast mode is permitted.

`source_policies.json` limits hosts, paths, methods, and request intervals. The
nightly parser uses the daily policy job's matching checks for up to 24 hours.
Local commands without `SOURCE_POLICY_REPORT` check live robots.txt and cache
successful checks in memory for one hour. New directives, changed responses,
unavailable policies, and unreviewed URLs stop collection.
HTTP 401/403/429, exhausted API limits, and nonzero or unrecognized Retry-After
values stop the source for the rest of the process; wait until the published
reset before restarting. A successful 2xx response with a valid zero-second
Retry-After keeps normal source pacing. GET gateway failures have three paced
retries. POSTs are limited to read-only Legistar pagination and are never retried.

This is a scoped access review, not a blanket reuse license. Check the linked
terms again before changing retrieval or reuse, and periodically during operation.
Do not automatically accept a changed fingerprint. Record the new date, policy
URLs, permitted paths and rates after review. Keep raw policy captures private.
No new paid service or dependency is required.

## Shared daily checks (2026-09-08)

Madison council collection was reviewed on September 8, 2026: documented public
Legistar API GETs and public InSite meeting/department pagination, minimum one
second per request, with robots returning 404 on both hosts. City terms allow
public-information reuse subject to protected content; portraits and logos are
excluded. Its bounded history starts in 2025. See the complete
[policy evidence, ranked city queue and rollout](../../docs/research/wisconsin-city-expansion-2026-09.md).

Appleton and Waukesha received the same scoped review on September 8. Their
official city sites link to the verified public Legistar tenants; API and
InSite robots return 404. Only documented API GETs and ordinary meeting/department
pagination are enabled, with the existing one-second per-host floor and denial
protections. Each city adds at most two uncached meetings per run from 2025.
District identities use the shared curated roster; no city-page or portrait
collector is added. The linked review records policy URLs, samples and dev steps.
Green Bay uses the shared CivicClerk adapter from July 1, 2026. Its public OData
schema documents the event and meeting records used by the portal. Collection
is limited to two meeting downloads per run, with a five-second request floor.
Native revisions remain in the private archive; missing names or removed votes
stop replacement. Published records are checked again after seven days or when
event metadata changes. The current roster refreshes each run without inventing
term dates. See the [API schema](https://greenbaywi.api.civicclerk.com/v1/$metadata),
[official roster](https://www.greenbaywi.gov/617/Common-Council), and
[CivicPlus terms](https://www.civicplus.help/legal-center/docs/civicplus-terms-of-use).
The API robots file returns 404; the roster path is permitted by the city's
reviewed robots file. Only `/v1/Events`, `/v1/Meetings/{id}` and the roster page
are enabled. No authentication, staff endpoints, attachments or video collection.

Green Bay portrait support was reviewed September 9, 2026 against the same
[robots file](https://www.greenbaywi.gov/robots.txt), roster, CivicPlus terms,
[city copyright notice](https://www.greenbaywi.gov/site/copyright), and
[privacy page](https://www.greenbaywi.gov/privacy). The existing roster request
also captures same-origin portrait URLs whose alt text uniquely matches the
member's full name. The importer checks the name, district and source again.
No image files are downloaded or copied, and request scopes and the five-second
floor are unchanged. Native roster revisions retain the attribution evidence.
Older snapshots remain usable without portraits; the next roster refresh adds them.

Appleton and Waukesha portrait rosters were also reviewed September 9, 2026:
[Appleton council](https://appletonwi.gov/government/common_council.php) and
[Waukesha council](https://www.waukesha-wi.gov/about_the_common_council/index.php).
Each named district card supplies its own image; imports require both the full
name and district to match the current member. Two roster requests per run add
about ten seconds at the five-second floor. No image files are downloaded.
Neither roster/footer published a separate scraping or image-use restriction.
[Waukesha robots](https://www.waukesha-wi.gov/robots.txt) returns 404.
[Appleton robots](https://appletonwi.gov/robots.txt) redirects to the exact
[Revize policy URL](https://cms2.revize.com/revize/appletonwi/robots.txt), which
returns 404. Only that reviewed cross-origin policy redirect is allowed;
changed URLs/statuses and access denials still stop collection. No CMS record
routes are enabled. These new hosts require a fresh daily policy report.

Madison's [robots](https://www.cityofmadison.com/robots.txt) permits `/council`,
but its [Conditions & Use](https://www.cityofmadison.com/policy/conditions)
explicitly requires permission to reuse images. Its
[data policy](https://www.cityofmadison.com/policy/data) grants no image rights.
Madison portraits remain uncollected, with official roster and policy links on
the site. Its separately reviewed legislative records continue normally.

Racine's API metadata and 15 current
district identities are verified, with mappings prepared in `local_seats.json`;
its `Events` endpoint returns HTTP 400 for missing agenda-visibility settings.
Working meeting retrieval and vote validation are required before activation.
Affirmative permission is not a prerequisite where no applicable explicit
restriction prohibits collection.
Kenosha's Granicus host explicitly disallows our crawler. See the
[city access review](../../docs/research/municipal-access-routes-2026-09.md).
Racine and Kenosha remain disabled.

Review restrictions against the actual host, paths and intended use. Missing
policies or silence about scraping do not require an operator's approval. Record
explicit prohibitions separately from technical denials, failed policy checks,
and unverified formats. A website restriction does not automatically cover a
separate public API. Officially documented public APIs need no separate permission
request; follow their documented scope, authentication requirements and limits.
Runtime source scopes, denial protections and pacing still apply.

The policy-only job checks each active host once using the existing transport;
paused sources stay paused. It compares the complete normalized robots response
with the reviewed fingerprint, including comments. Terms and reuse still need
human review against the source links below; this job does not approve new rules.
The 24-hour limit follows [RFC 9309 caching guidance](https://www.rfc-editor.org/rfc/rfc9309.html#section-2.4).
The cache changes no permitted paths, methods, identifying User-Agent, or rates.

Reports include the policy configuration hash, check times, and per-host results.
They stay in the private checkpoint prefix. Every attempt writes a pending report
before source requests and a final report afterward. Readers choose the newest
attempt, including failures, so an interrupted or denied check cannot expose an
older approval. Configuration changes, missing/malformed reports, and checks
older than 24 hours stop the parser before collection.

Parser jobs restore the report to `.private/policies/report.json` and pass its
absolute path through `SOURCE_POLICY_REPORT`, including to the upstream CLI.
Configured reports are mandatory; there is no automatic live-check fallback.
Expiry is checked before every record request, including after pacing waits.
The first request in each collector still observes the source interval, and
live access denials, retry delays, and exhausted rate limits still stop the source.
See [scheduling and activation](../../docs/nightly-parser-hosting.md#daily-policy-job).

| Source / collector | Robots result and current decision | Terms / permitted scope |
| --- | --- | --- |
| Wisconsin Legislature (`scrape`, contacts, subjects, executive orders, session rosters, enrichers) | [docs robots](https://docs.legis.wisconsin.gov/robots.txt) restrict internal mechanisms and `/search`; only reviewed year/document and executive-order routes are enabled. The changed robots file (now disallowing `/search`) was reviewed and approved by the repo owner on 2026-10-11. [Schedule robots](https://committeeschedule.legis.wisconsin.gov/robots.txt) returns 404. Minimum 1 second/request. | Reviewed [Legislature](https://legis.wisconsin.gov/) and [records site](https://docs.legis.wisconsin.gov/); no separate public-site terms link or conflicting collection restriction found. Official legislative records and office contacts only; retain attribution. |
| CFIS (`fetch_cfis`, `fetch_cf_committees`) | [Robots](https://campaignfinance.wi.gov/robots.txt) leaves the three reviewed JSON procedures open to general crawlers. Named AI agents are blocked. Keep the 10-second minimum interval. | [Official public search](https://ethics.wi.gov/Pages/CampaignFinance/ViewReports.aspx), [Commission reuse notice, pp. 8-9](https://ethics.wi.gov/Resources/20251021%20Open%20Session%20Materials%20Revised.pdf). Use only for noncommercial civic reporting. No sale, commercial use, solicitations or AI training. Preserve `alwaysRespectPiiRedaction`. This is the public frontend's JSON interface. Do not use an AI browsing agent to collect its records or change identities to avoid restrictions. |
| WEC ballot, referendum-notice and canvass files (`fetch_wec`, `fetch_wec_results`) | [Robots](https://elections.wi.gov/robots.txt) permits the files paths and names no agents. Rechecked 2026-10-11 with the unchanged fingerprint. Results and report pages (`/election-result/...`, `/media/...`, `/sitemap.xml`) now answer the project identity with a Cloudflare challenge (HTTP 403, `cf-mitigated: challenge`); the files paths answer 200. GET only on `/sites/default/files/documents/*.pdf|xlsx` and `/sites/default/files/legacy/*.xlsx`, 10-second interval, pinned files fetched once. | The site publishes no separate terms of use; its footer carries a general copyright notice over public records (Wis. Stat. 19.31), the basis on which certified canvasses were already used. Never work around a denial: no other identity, browser or archive copy is used to read the challenged pages. See [canvass history](#canvass-history-2026-10-11). |
| OpenStates people/committees; congressional roster | Robots returned 404 on [api.github.com](https://api.github.com/robots.txt), [raw.githubusercontent.com](https://raw.githubusercontent.com/robots.txt), and [unitedstates.github.io](https://unitedstates.github.io/robots.txt). Only the specific roster repositories/paths are enabled, minimum 1 second/request. | [GitHub API terms](https://docs.github.com/en/site-policy/github-terms/github-terms-of-service#h-api-terms), [rate handling](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#handle-rate-limit-errors-appropriately), [people license](https://github.com/openstates/people/blob/main/LICENSE), [congress roster dedication](https://github.com/unitedstates/congress-legislators#public-domain). CC0/public-domain roster data; no unrelated GitHub user data. |
| Federal roll calls | [House robots](https://clerk.house.gov/robots.txt) returns 404. [Senate robots](https://www.senate.gov/robots.txt) redirects to its specific `file_not_found.htm` page; this known missing response is recorded explicitly, not interpreted as an allow-all file. XML paths only, minimum 1 second/request. | [House rights/reproductions](https://clerk.house.gov/PrivacyPolicy), [Senate XML publication](https://www.senate.gov/legislative/LIS/roll_call_lists/vote_menu_119_2.htm), [Senate privacy policy](https://www.senate.gov/general/privacy.htm). Attribute factual voting records; no photos, broadcast footage, endorsements, or campaign advertising. |
| Census ACS (`fetch_census`) | [api.census.gov/robots.txt](https://api.census.gov/robots.txt) answers 200 with an HTML "Request Rejected" page (a per-request support ID, so no fingerprint) to every client; no robots file is published. Recorded as a known missing page, not an allow-all file: a real robots file (non-HTML) stops collection for review. GET only on the pinned release's `/data/YYYY/acs/acs5/profile` and its `variables/DP0n_*.json` labels, minimum 2 seconds/request, about eight requests once per ACS release. | [Census Data API terms](https://www.census.gov/data/developers/about/terms-of-service.html): public-domain federal statistics; every display carries "This product uses the Census Bureau Data API but is not endorsed or certified by the Census Bureau." Data requests need a free key (`CENSUS_API_KEY`); never work around the missing-key redirect. Statistics only: LTSB stays the boundary source. |
| Milwaukee / West Allis council records | Robots returns 404 on [Web API](https://webapi.legistar.com/robots.txt), [Milwaukee InSite](https://milwaukee.legistar.com/robots.txt), [West Allis InSite](https://westalliswi.legistar.com/robots.txt). Reviewed public tenant API and meeting/department pagination only, minimum 1 second/request. | [Published API](https://webapi.legistar.com/Help), [Milwaukee policies](https://city.milwaukee.gov/Information-and-Services/webpolicies). Public meeting/vote facts and source links; no login, unpublished tenants, video or attachments collection. |
| Council profile pages | [Milwaukee robots](https://city.milwaukee.gov/robots.txt) returned HTTP 403 from the nightly runner on September 8; retrieval is **paused**, retaining the complete existing profile archive. [West Allis robots](https://www.westalliswi.gov/robots.txt) disallows `/api/`; reviewed district HTML remains enabled, minimum 1 second/request. | [Milwaukee disclaimer](https://city.milwaukee.gov/Information-and-Services/webpolicies/DisclaimerofLiabilit), [privacy](https://city.milwaukee.gov/Information-and-Services/webpolicies/Privacy), [West Allis site](https://www.westalliswi.gov/). No separate West Allis terms link found. Capture official office-contact facts and portrait URLs; this collector does not download image files. |
| DPI school district referenda (not collected) | [dpi.wi.gov robots](https://dpi.wi.gov/robots.txt) (2026-10-11) disallows only administrative and search paths. The data itself is the [School District Referenda Report](https://sfs.dpi.wi.gov/wisfpr/SchoolDistrictReferendaReport?moduleId=11) and [custom reports](https://sfs.dpi.wi.gov/Referenda/CustomReporting.aspx) on `sfs.dpi.wi.gov`, linked from [Referenda Information](https://dpi.wi.gov/sfs/reporting/safr/referenda-info). That host could not be reached for review from the build environment (its robots.txt is unchecked), so no collector exists; `source_policies.json` lists it paused. | [DPI website use](https://dpi.wi.gov/about-dpi/copyright-dpi-website-use-and-disclaimer): files are copyrighted by DPI for noncommercial use by the public under fair use; other reuse needs permission. Recent per-election results are also posted as Google Sheets, which are not an official bulk download. Review `sfs.dpi.wi.gov` robots and whether factual referendum results fall within that notice before adding a collector. |
| Eye on Lobbying | [Robots](https://lobbying.wi.gov/robots.txt) disallows all crawling. Automated retrieval **removed**; CLI fails without network requests. | May be restored later with **site approval** and a fresh policy review. [Official records access](https://ethics.wi.gov/Pages/AboutUs/PublicRecordsNotice.aspx) offers a route to request an approved extract. |
| WisconsinEye | [Robots](https://wiseye.org/robots.txt) permits crawling with a 10-second delay, but retrieval is **paused**. | [User agreement](https://wiseye.org/user-agreement/), especially sections 1 and 14, leaves metadata republication uncertain. Obtain approval/clarification before restoring retrieval. Existing local metadata can still match archived hearing links. |
| FollowTheMoney | [API robots](https://api.followthemoney.org/robots.txt) disallows all crawling. Network requests are **paused**; cached research remains available. | Previously documented API-key/license access does not resolve the current robots conflict. Obtain explicit approval covering automated API use before restoring either research helper. |
| Boundary utilities | [LTSB ArcGIS host](https://services1.arcgis.com/robots.txt) returned 403; [Milwaukee maps](https://milwaukeemaps.milwaukee.gov/robots.txt) disallows general crawlers. New requests are **paused**; committed boundaries/local caches remain. | [Milwaukee open data](https://data.milwaukee.gov/) resource files may be an alternative, but `/api/` is robots-disallowed. No active downloader exists for that host or West Allis GIS; review individual dataset terms before adding one. |
| CourtListener (`fetch_court_dockets`) | [Robots](https://www.courtlistener.com/robots.txt) and the [terms page](https://www.courtlistener.com/terms/) returned HTTP 403 (CloudFront) to the project User-Agent on 2026-10-11. Collection is **paused**; with no curated dockets the fetcher sends no request. | Free Law Project [API v4 docs](https://wiki.free.law/c/courtlistener/help/api/rest/v4/overview) (not reachable from the review environment; see the section below). Docket metadata only: court, case name, number, dates, docket link. No filings or documents are downloaded or rehosted. |
| Organization logos | Automatic retrieval is disabled. Existing assets/monogram fallback remain. | The former homepage checks lacked individual robots/terms reviews. The logo.dev terms recheck could not be completed (429). Review provider API/caching/attribution terms and each identity-verification source before restoring. |

## Canvass history (2026-10-11)

`fetch_wec_results` now pins certified canvasses back to 2014 (general
elections), the 2020-2025 spring elections (Supreme Court, Court of Appeals)
and the statewide referendum questions in those files. Because the results
pages are challenged, each file name was taken from a search engine's listing
of its results page and fetched once from the reviewed files path. Nothing
trusts the name: the importer requires each workbook's own election line
("2016 General Election", "2025 Spring Election") to match the pinned file's
year and kind, and every contest's ward sums to equal its certified Office
Totals.

Files from before 2021 sit under `legacy/` with a literal `%20` in their
stored names, so their URLs carry `%2520`. `source_access` still rejects any
escape left after its single decode, except escapes a host lists in
`literal_escapes`; only `elections.wi.gov` lists one, `%20`, which decodes to
a space and cannot form a slash or dot segment.

Not pinned: 2012 (no file name found), spring 2013-2019 and the 2015, 2018 and
2020 spring questions and the November 2024 question (no name found or the
guessed name 404'd), and the 2026 spring workbook. That workbook's County
Totals for the Supreme Court sum to 905,510 votes for Chris Taylor, but its
Office Totals give 905,490. Pin it once the Commission reconciles the file.

## Robots transport recovery (2026-09-08)

The nightly community stage stopped on a Legislature robots connection timeout,
then on an unexpected Milwaukee robots response. A fresh check of
[Milwaukee robots](https://city.milwaukee.gov/robots.txt), using the pipeline's
identifying User-Agent, returned HTTP 200 and the existing reviewed fingerprint.
The [disclaimer](https://city.milwaukee.gov/Information-and-Services/webpolicies/DisclaimerofLiabilit)
and [privacy policy](https://city.milwaukee.gov/Information-and-Services/webpolicies/Privacy)
were rechecked; the existing district-page scope and exclusions remain unchanged.
The failed runner did not record its response status, so the cause of that
unexpected response remains unconfirmed. Raw diagnostics stay private.

Robots checks retry only connection/timeouts and HTTP 502/503/504, up to three
times with 30/60/120-second waits (or the source's interval if longer). No record
request is sent until the live response passes the existing policy checks.
TLS failures, 401/403/429, nonzero or unrecognized Retry-After, exhausted limits,
changed fingerprints, and unexpected redirects still stop collection. Same-origin robots redirects
respect the source interval. Failure messages include the status received and
expected, or the transport error type and number of attempts.

## Milwaukee profile pause (2026-09-08)

A later nightly retry reached Milwaukee robots.txt and recorded HTTP 403 before
requesting any district page. Collection from `city.milwaukee.gov` is now paused
in `source_policies.json`; clarify access and review the policies linked above
before restoring it. A successful check from another machine does not override
the runner's denial. West Allis profile retrieval and both councils' separately
reviewed Legistar records remain enabled at their existing rates.

The profile collector requires all 15 archived Milwaukee districts and preserves
their records unchanged. Before the first retained import, it binds them to the
member IDs in the archived roster; subsequent runs keep those bindings. Run
profiles before `fetch_local_votes`, as `run.sh` and the nightly stage do. A new
member in the same seat cannot inherit the former member's cached portrait or
contact details. Missing, malformed, or ambiguously attributed archives fail.

Refresh metadata records the pause without advancing the last successful
collection date. Legacy archives have no reliable date, so it remains unknown.
The importer exposes this status through SQLite metadata and the static API;
council, district, and current-member pages display a missed-refresh notice.
Votes and other records still refresh and pass the existing integrity gates.
Profile output is replaced atomically only after West Allis succeeds. No source
denial is retried or suppressed, and no paid resource is added.

## Zero-second retry headers (2026-09-08)

The initial daily policy job stopped on West Allis with HTTP 200. A subsequent
single robots review returned the existing fingerprint and `Retry-After: 0`.
[RFC 9110](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3) defines this
value as a delay in seconds, so zero adds no wait. Successful 2xx responses now
accept that value while retaining the configured request interval. Access denials,
exhausted limits, error/redirect responses with Retry-After, and nonzero or malformed
values still stop collection. Policy fingerprints and source permissions are unchanged.
The nightly runner must produce a fresh successful report before collection resumes.

## Executive orders (2026-10-11)

`fetch_executive_orders` reads the Legislature's
[executive order archive](https://docs.legis.wisconsin.gov/code/executive_orders).
The records menu's `/document/executiveorders/top` entry redirects there. The
index links one folder per governor (`/code/executive_orders/2019_tony_evers`,
labelled "2019- Tony Evers"); each folder lists its orders as
"2020 Executive Order 72", linking the official PDF at
`/document/executiveorders/2020/72.pdf` (a few older orders carry a letter:
"1969 Executive Order 12A", `12a.pdf`). The listing states no title or date,
so none is recorded or shown. The index and the folder pages are the only GET
shapes added to the docs.legis scope; the folder pattern cannot reach anything
below a folder. Order PDFs are linked, never downloaded: `/document/executiveorders/YYYY/N`
redirects to `/code/executive_orders/{folder}/YYYY-N`, which serves the PDF
itself, and both stay outside the manifest. A former governor's folder is fetched
once; the index and the sitting governor's folder refresh each run (two
requests at the existing one-second floor). Raw pages and the parsed listing
stay in the private subjects bundle.

On 2026-10-11 the [docs robots file](https://docs.legis.wisconsin.gov/robots.txt)
was read with the pipeline User-Agent: HTTP 200, `text/plain`, one `User-agent: *`
group, no crawl delay. It disallows `/frame`, `/frame/`, `/scroll/`, `/feed/`,
`/doc/feed/`, `/breadcrumbs/`, `/preferences`, `/preferences/`, `/search` and one
LRB report PDF. Nothing under `/code/` or `/document/executiveorders/`, so the
archive is allowed; its feed (`/feed/code/executive_orders`) and tree view
(`/frame/...`) are disallowed and not used. The live file matches the reviewed
fingerprint in `source_policies.json`, and the policy gate approved the host.

The first live run read the index and all ten folders (11 requests): 1,874
orders, Warren P. Knowles (1965) through Tony Evers. Numbering is each
governor's own and some restart by year; Scott McCallum's first order continues
Tommy Thompson's series as 2001 No. 418 before his own restarts at 1, and the
archive files it in McCallum's folder as listed. The parser tests use reduced
real captures in `tests/fixtures/executive_orders/`.

## Advocacy rows naming a committee or a ballot question (2026-11-23)

The first full import after the pause stopped on the gate that requires
third-party advocacy to name both a candidate and a race. The two rows are
in the 2026 September reports and are filed correctly; the related entity
is just not a person. SEIU's independent expenditure committee reported
$8,129.54 against "Tiffany for Wisconsin", the registered State Candidate
committee (entity 16621) whose registration is the race, and Grassroots
North Shore reported $120.02 against the Commission's "Unregistered
Referendums" placeholder (entity 9681528) for a fall ballot question. The
gate now sets aside exactly those two shapes: a related name that is a
registered candidate committee in the registry, or the referendum
placeholder. Both rows are kept and shown as filed, with no race, and a
person named with no race still stops the run.

## CFIS cursor paging (2026-11-22)

The first finance stage after the pause stopped on October 2026: CFIS now
answers HTTP 400 (`skip` "cannot exceed 10000; use cursor for deeper
pagination") to any page offset above 10,000, and that month holds 136,245
transactions, 56,033 of them on October 19 alone. The site's own
transactions page now pages with a cursor, so `transaction_pages` does the
same: each page returns `nextCursor`, a (date, id) key, and the next request
echoes it (as a superjson Date) instead of an offset. Verified from the
review machine across 13,000 rows of October with no duplicate ids. The
month-level completeness check (paged rows equal the month's count, every
id unique), the request procedures, reviewed paths and ten-second pacing
are unchanged.

## GitHub API authentication (2026-11-22)

The first run after the long pause stopped in `fetch_people`: the
openstates/people directory listing on `api.github.com` answered HTTP 403.
GitHub rate-limits anonymous API calls per source address, and the shared
Actions runner addresses exhaust that budget, which the shared transport
correctly treats as a stop. Following GitHub's
[rate-limit guidance](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#handle-rate-limit-errors-appropriately),
the legislature stage now passes the workflow's read-only job token, and
`fetch_github_dir` sends it as a bearer header only to `api.github.com`; the
raw download host still receives anonymous requests. Paths, pacing and the
CC0 roster scope are unchanged, and a 403 or exhausted limit still stops
the source. The daily policy job's robots probe of `api.github.com` hit the
same 403 on 2026-11-24 and marked the host blocked, so the probe and the
policy job carry the token as well (2026-11-24).

## Green Bay robots recheck (2026-11-22)

Both Green Bay hosts changed their robots responses after the September
review; the repo owner reviewed and approved both on 2026-11-22. The
CivicClerk API host now publishes a Cloudflare-managed file (HTTP 200)
instead of 404: `User-agent: *` is `Allow: /` with
`Content-Signal: search=yes,ai-train=no,use=reference`, and a list of named
AI-training and SEO crawlers is disallowed. The collector is none of those
agents, trains nothing, and reads only `/v1/Events` and `/v1/Meetings/{id}`.
The city site's file (rules added 2026-10-20) adds `Crawl-delay: 10` to the
general group and disallows RSS, error, calendar, login and other utility
paths; `/617/Common-Council` stays permitted. The request floor for that host
rises from five to ten seconds to honor the new directive. Both fingerprints
are recorded; paths, identity and scope are unchanged.

## CFIS robots recheck (2026-12-21)

The repo owner reviewed and approved the changed [robots file](https://campaignfinance.wi.gov/robots.txt)
for the existing identified civic collector. The list of excluded agents
expanded. The four general exclusions listed in the November review and
the ten-second delay remain in place. The approved GET procedures under
`/api/trpc/` remain `publicFrontendApi.getTransactions`,
`publicFrontendApi.getTransactionsTotalCount` and `entity.searchEntities`.
The [public search guidance](https://ethics.wi.gov/Pages/CampaignFinance/ViewReports.aspx)
and [reuse notice](https://ethics.wi.gov/Resources/20251021%20Open%20Session%20Materials%20Revised.pdf)
are linked above. Only the reviewed fingerprint changed. Continue to enforce
redaction, noncommercial civic use and the existing identifying User-Agent.

## CFIS robots recheck (2026-11-22)

The nightly stopped on 2026-09-16 because the CFIS [robots file](https://campaignfinance.wi.gov/robots.txt)
changed, and the policy gate holds every stage until a person reviews the new
directives. Reviewed and approved by the repo owner on 2026-11-22: the file
still answers 200 at the same URL and keeps `Crawl-delay: 10`. Named AI and
aggressive agents (GPTBot, ChatGPT-User, Google-Extended, CCBot, anthropic-ai,
ClaudeBot, facebookexternalhit, Bytespider, Yeti) are disallowed everywhere;
the collector's own identifying User-Agent is none of them. The general group
now disallows `/registrant-dashboard`, `/admin`, `/staff-admin` and
`/browse-data/report/`, none of which the collector reads: its three reviewed
`/api/trpc/` procedures remain open. The manifest records the new fingerprint;
paths, pacing, identity, redaction and reuse scope are unchanged.

## Nightly finance windowing (2026-09-07)

The CFIS [robots file](https://campaignfinance.wi.gov/robots.txt) was rechecked
for the monthly job split; its reviewed fingerprint is unchanged. Keep the
conservative ten-second interval because the published `Crawl-delay: 10`
has ambiguous group placement. The collector's shorter page sleep counts
toward that interval; the transport waits only the remaining time. The split
does not change source pacing, permitted paths, request shapes, redaction,
or reuse scope in the review above.

Nightly committee collection uses the existing `--since YYYY-MM --until YYYY-MM`
interface once per month, with one worker at a time. Every month from January
2025 through the run's frozen start month is still refreshed. Receipt refresh
and historical audit accept `--as-of YYYY-MM-DD` to keep their month selection
and audit rotation stable across job boundaries and retries; this is not an
upstream point-in-time snapshot. All completed month outputs are merged with
the prior archive before the full import. Missing, conflicting, or incomplete
outputs stop publication. See [hosting and recovery](../../docs/nightly-parser-hosting.md).

## CFIS completeness recovery (2026-09-08)

The [CFIS robots file](https://campaignfinance.wi.gov/robots.txt) passed the existing
fingerprint check during diagnosis. The [public search guidance](https://ethics.wi.gov/Pages/CampaignFinance/ViewReports.aspx)
and [reuse notice](https://ethics.wi.gov/Resources/20251021%20Open%20Session%20Materials%20Revised.pdf)
were rechecked. Keep the reviewed paths, identifying User-Agent, redaction,
noncommercial civic scope, and ten-second request floor described above.

The transaction endpoint can return incomplete results depending on page size.
Receipt refresh, historical audit, and committee collection now require scanned
rows and unique transaction IDs to equal the reported count before writing a
month. An incomplete month gets at most two retakes, with a five-second wait
that counts toward the transport's ten-second floor. For counts of at most
1,000, retakes use 100-row pages; larger months keep 1,000-row pages. Recovery
also rechecks the count after fetching. Failed attempts are discarded in full;
missing rows are never excused because they appear irrelevant to receipt filters.
Access-policy failures still stop collection through the existing transport.

Normal collection keeps 1,000-row pages. Committee collection adds one count
request per month (about 3.5 minutes across 21 months at the current interval).
No service or dependency is added. Raw diagnostic responses stay private.

## Preserving lobbying data offline

`run.sh` no longer fetches lobbying pages. It still imports the complete existing
`_data/lobbying/interests-*.json` archive after rebuilding the database, so this
change does not discard collected registrations. Registrations are private: the
site has no lobbying pages or bill panels, and bulk exports delete these rows
before vacuuming the copied database. Publication requires an approved source.
`fetch_lobbying.parse_principals()` remains a network-free parser for locally
saved HTML; it is not a complete manual-upload workflow.

Do not replace the full archive with a one-page download: `import_lobbying`
rebuilds the entire table. Keep original HTML, session, official source URL and
download date outside public Git. Validate and merge partial approved updates
into the existing archive before running an import. Archive importers fail on
missing input rather than silently substituting empty data.
## Federal rollover and cache review (2026-12-28)

Rechecked [Senate robots](https://www.senate.gov/robots.txt),
[House robots](https://clerk.house.gov/robots.txt), and
[roster robots](https://unitedstates.github.io/robots.txt) through the existing
policy guard; their reviewed responses remain unchanged. Reviewed the
[Senate vote access guidance](https://www.senate.gov/legislative/HowTo/how_to_votes.htm),
[Senate internet policy](https://www.senate.gov/usage/internetpolicy.htm),
[House privacy policy](https://clerk.house.gov/PrivacyPolicy) and existing
public-domain congressional roster scope. No applicable prohibition on the
existing public-record routes was identified. This change uses the same hosts,
identifying User-Agent, one-second minimum pacing, cache and denial protections.

The scope is Senate `/legislative/LIS/roll_call_lists/vote_menu_C_S.xml` and
`/legislative/LIS/roll_call_votes/voteCS/vote_C_S_N.xml`, House
`/evs/YYYY/rollNNN.xml`, and the roster's
`/congress-legislators/legislators-current.json`. Frozen run dates now bound the
periods, including 2027; no future Senate session is probed. The
[official Congress dates](https://www.senate.gov/legislative/DatesofSessionsofCongress.htm)
put the new Congress at January 3 noon; date-only UTC plans conservatively select
the new period from January 4. This is a collection boundary, not a claim that
the first vote or future menu has been published. Malformed responses and gaps
fail validation; replacement writes preserve the previous file until complete.
House archive validation also allows the outgoing period's January 1-3 spillover,
as present in the saved official 2012 rolls 655-659. Period identity, member data
and tallies still must match. Explicit official vacatur is distinct from provider
error XML; the latter is rejected and never interpreted as end-of-year evidence.

### House listing reconciliation (2026-12-28)

The official [Votes page](https://clerk.house.gov/Votes) now links to the
[legacy listing](https://clerk.house.gov/evslegacy/2026/index.asp) under
`/evslegacy/YYYY/`; the former `/evs/YYYY/index.asp` returns 404. Rechecked the
[robots file](https://clerk.house.gov/robots.txt) (404) and
[public information and reuse policy](https://clerk.house.gov/PrivacyPolicy).
No applicable restriction prohibits reading these public record listings. Keep
the existing identifying User-Agent, one-second pacing, TLS and denial guards.

The added scope is GET `/evslegacy/YYYY/index.asp` and its explicitly linked
`ROLL_NNN.asp`/`ROLL_NNNN.asp` range pages. These identify the archive period and
complete roll ranges. Read every declared range, require contiguous numbers and
matching period/link identities, and recheck the index before accepting the year.
Unknown formats, shrinking listings, missing listed XML and access failures stop
collection. Unpublished empty/new-year formats require review; they are not
silently accepted as complete.

Do not enumerate XML URLs until an error: nonexistent numbers can return HTTP
200 with an `Error sanitizing file` body. Only the exact known error response,
bound to its filename and absent from a complete official listing, may be moved
from `house/` to private `house-rejected/`. Listed corrupt files require a validated
replacement. Preserve raw errors, listing pages and per-year receipts. The
importer accepts an empty roll only with explicit official vacatur evidence.

## Census ACS district profiles (2026-10-11)

`scraper.fetch_census` reads the ACS 5-year Data Profile for every Assembly
(`state legislative district (lower chamber)`) and Senate (`upper chamber`)
district in state 55: population, median age, share 65 and older, median
household income, share of adults 25+ with a bachelor's degree or higher, and
owner-occupied share of occupied homes, each with its 90% margin of error. It
first confirms each variable's label in the release's own metadata, so a
renumbered profile table stops the fetch instead of filling the wrong column.

The release is pinned (`ACS_YEAR`/`MAP_YEAR` in the fetcher) and its response
is committed as `importer/census_acs.json` (public domain, a few KB) rather
than carried in a nightly bundle: once that file holds the pinned year the
fetcher makes no request, so each release is fetched once. A run without the
file needs `CENSUS_API_KEY`; since at least 2026-10-11 the API redirects every
keyless data request to `missing_key.html` (metadata stays keyless), and the
fetcher stops with that message. Request a free key at
<https://api.census.gov/data/key_signup.html>, export it for the one fetch, and
commit the file. The nightly's import stage also receives the `CENSUS_API_KEY`
repository secret, so a bumped pin builds before its file is committed; with
the file present no request is made.

**Map vintage.** ACS district geographies follow the Census Bureau's biennial
state legislative district collection, not the release year. The
[2024 ACS geography changes](https://www.census.gov/programs-surveys/acs/technical-documentation/table-and-geography-changes/2024/geography-changes.html)
list Wisconsin among the states with new upper- and lower-chamber plans for the
2024 cycle, so the 2020-2024 release (ACS 2024) describes the 2024 maps (2023
Wis. Act 94) the site draws from LTSB. The 2022 and 2023 releases describe the
2022 maps and must not be shown. Each district's `NAME` repeats its map year
(for example `(2024)`); the importer refuses a row naming another map, and
loads nothing at all when the pinned release's map is not `CURRENT_MAP`.
Wisconsin's Great Lakes water is coded `ZZZ` and skipped. Before bumping the
pin, read that release's geography-changes page and set `MAP_YEAR` to match.

## Federal campaign finance (2026-09-09)

The [FEC bulk downloads](https://www.fec.gov/data/browse-data/?tab=bulk-data) publish
the [all-candidate summary format](https://www.fec.gov/campaign-finance-data/all-candidates-file-description/).
Collection uses only `www.fec.gov/files/bulk-downloads/YYYY/weballYY.zip`:
one current-cycle file per nightly federal stage (193 KB at review), no API key
or paid service. The [robots file](https://www.fec.gov/robots.txt) permits this
route and specifies a ten-second interval, enforced by the shared transport.
The official link redirects to the FEC's exact GovCloud S3 host
`cg-519a459a-0ea3-42c2-b7bc-fa1143481f74.s3-us-gov-west-1.amazonaws.com`;
its `robots.txt` returns 404. Only `/bulk-downloads/YYYY/weballYY.zip` on that
host is approved, also at ten seconds. Other buckets and paths remain blocked.
The [privacy/security policy](https://www.fec.gov/about/privacy-and-security-policy/)
and [data-use guidance](https://www.fec.gov/updates/using-information-obtained-from-fec-reports/)
were reviewed. This civic display uses candidate aggregates, no donor contact lists.
Keep the raw ZIP and validated summary in the private federal archive; no browser
requests or new hosting resources are required. The added storage is under 1 MB
per snapshot at the reviewed file size, within the existing cost target.

FEC IDs come from the existing congressional roster, filtered by current chamber;
never match candidate names. Store dollars as integer cents, preserve blanks,
reporting dates, refunds, and authorized-committee transfers. The display reports
the FEC's gross totals with its transfer caveat; it does not combine federal money,
state campaigns, or outside spending. Federal donor-level detail links to the FEC.

`importer/state_campaigns.json` lists explicitly verified state campaigns, with
an optional federal member ID. Tiffany's gubernatorial committee is CFIS entity
16621, registration 0104212; Crowley's is entity 16295, registration 0105751.
Each identity is verified against the campaign disclosure, CFIS registry, and
January 2026 state filing linked in the curation. Crowley's identity and the
[CFIS robots](https://campaignfinance.wi.gov/robots.txt), [public search guidance](https://ethics.wi.gov/Pages/CampaignFinance/ViewReports.aspx),
and [reuse notice, pp. 8–9](https://ethics.wi.gov/Resources/20251021%20Open%20Session%20Materials%20Revised.pdf)
were rechecked September 10, 2026. The existing noncommercial civic use, ten-second
floor, PII redaction and reviewed JSON routes remain applicable. No new source
scope is added. Similarly named committees and outside groups are excluded.
The existing reviewed CFIS monthly scans retain these committees' transactions
without adding requests, changing pacing, or weakening completeness checks.
Monthly coverage travels with the registry; the importer stores campaign records
separately and preserves the existing PAC and legislator tables. State totals stay
hidden until every cycle month through the snapshot's month has been collected.
The first full nightly run backfills 2025 onward; all committee activity in that
period is included, including activity before a campaign announcement.

After merging, run the policy-only workflow to approve the updated manifest before
manually starting collection, or allow the scheduled policy check to run first.
An old policy report is intentionally invalid for the expanded source manifest.
Portrait loading note: Appleton's council image URLs redirect to
`cms2.revize.com/revize/appletonwi/`; that host's root `robots.txt` disallows
general crawlers from images. Collect only the image URL metadata on the permitted
city roster, and leave image loading to visitors' browsers. Do not download images
or run automated image-load checks against that host. Waukesha redirects portraits
to its `webfile.waukesha-wi.gov/waukeshawi25/` image host (robots 404 at review).

## Local recovery operator hold (2026-12-23)

Legistar collection and policy probes are paused on all six recorded hosts at the
operator's direction. This is an operational hold after technical access denials,
not a new claim about published prohibitions. Existing policy URLs and route scopes
remain recorded in `source_policies.json`; no new permissions are inferred. The old
December 22 local review cannot override this hold.

Ordinary local collection with the approved historical descriptor verifies the
sealed September 15 five-council archive and collects only Green Bay through its
existing CivicClerk route. Historical coverage dates and incomplete coverage remain
unchanged. Verification of the current Wisconsin and CivicClerk policy pages was
inconclusive in the review environment; scopes and fingerprints were not expanded.
Runtime policy checks remain mandatory for requests to those sources.

Before a new legislative biennium, review the pinned session catalog, active bill
sessions, term mapping and event-calendar period. `scraper.scrape --as-of YYYY-MM-DD`
uses the frozen run date and stops before
collection if that biennium is missing. The current pin does not authorize a guessed
2027 catalog. Bills and votes from earlier sessions survive a later session refresh.

## Federal court challenges (2026-10-11)

`importer/court_challenges.json` is a human-verified list of CourtListener
docket ids and the enacted bills each case challenges, each with a public basis
URL and review date. Matching cases to acts is an editorial judgment, so nothing
is added from search results. `fetch_court_dockets` reads only
`/api/rest/v4/dockets/{id}/` for curated ids into `_data/federal/court-dockets.json`
(the existing federal bundle). The import and the integrity gate fail when a
curated docket or bill does not resolve. Only federal courts (W.D. Wis., E.D. Wis.,
7th Cir., Supreme Court) are in scope. State court records need a separate review.

Review findings. A single request to robots.txt and `/terms/` with the project
User-Agent got HTTP 403 from CloudFront. An earlier anonymous probe got 429. This
is a technical denial, not a published prohibition. Collection stays paused and
the denial is not worked around. The API documentation has moved to the Free Law
Project wiki, which the review environment could not reach. Secondary summaries of
the [v4 overview](https://wiki.free.law/c/courtlistener/help/api/rest/v4/overview)
and [API usage](https://wiki.free.law/c/courtlistener/help/api/rest/v4/api-usage)
pages say the following. Requests send `Authorization: Token <token>`. Docket
endpoints reject anonymous requests. The default limits are 5 requests per minute,
50 per hour and 125 per day, on rolling windows. Each project may have only one account.
Confirm these against the wiki before enabling collection. The fetcher's 12-second
floor matches the per-minute limit. There are at most 40 curated dockets, one
request each per run, and 429/Retry-After stops the source through the shared
transport.

Enabling collection (owner steps):

1. Read the v4 overview, the API usage page and the
   [terms](https://www.courtlistener.com/terms/) directly. Record the review date,
   the limits and the constraints here.
2. From the nightly runner's network, fetch `robots.txt` with the project
   User-Agent. Then replace the `paused` key in `source_policies.json` with the
   reviewed `robots` status, URL and `sha256` (`source_access.robots_fingerprint`).
3. Create one free CourtListener account for the project. Add its API token as
   the `COURTLISTENER_TOKEN` secret on the `nightly-parser` GitHub environment.
   `parser-stage.yml` gives the token only to the federal stage. For local runs,
   export the token in the shell. The fetcher fails if curated dockets exist and
   the token is missing, because the integrity gate would reject the import anyway.
4. Add curated entries, then run the policy-only workflow. The changed manifest
   invalidates older reports. After that passes, run collection.
