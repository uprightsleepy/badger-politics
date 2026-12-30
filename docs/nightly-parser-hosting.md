# Nightly parser hosting and operations

Current operating mode: repository-level GitHub Actions is disabled, including
manual dispatch and schedules. Use the local Docker runner described below;
keep existing checkpoints private and intact. Cloud workflow instructions are
inactive reference material. Pushing verified code does not authorize running
cloud jobs or deploying; see [deploys](deploys.md) for the local release rules.

Implementation dated 2026-09-07. The workflow and resumable parser are
implemented, and the GCP IAM/storage plan has been applied. Scheduled
collection is disabled unless the repository variable
`NIGHTLY_PARSER_ENABLED` is explicitly set to `true`. Seed and rehearse before
enabling it. Infrastructure application is recorded separately below.

## Recommendation and cost goals

Run the parser on a **standard Linux GitHub-hosted runner** in this public
repository. Reuse the private `badgerpolitics-prod-snapshots` bucket for
compressed source state and validated SQLite snapshots. Keep site releases
in the existing gated `deploy.yml` workflow, with production promotion
remaining explicit. A successful full parser run on `main` triggers that
workflow to rebuild and release dev from the newest validated snapshot.
Failed, cancelled, and policy-only runs do not trigger a release.

`AGENTS.md` sets a total infrastructure ceiling below $10/month excluding
domains and prefers $0–5. `CLAUDE.md` and the README retain the older
approximately $2/month target; `CLAUDE.md` also rejects additional paid
GCP resources. Design for $2, including existing hosting, storage, data
ingestion, and API usage. This draft adds no compute, scheduler, registry,
database, or new bucket. IAM has no standing compute charge; storing and
moving additional data in the existing bucket still needs a usage budget.

Standard GitHub-hosted runner compute is free for public repositories.
This avoids a compute bill growing with a slow, politely throttled scrape.
The recommendation depends on the repository remaining public and using
standard runners. [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

## What the current pipeline needs

`pipeline/run.sh` does much more than parse a new download: it scrapes,
rebuilds SQLite from current and archived sessions, imports offline data,
enriches records, checks integrity, builds the whole static site, deploys,
and uploads a snapshot. `--skip-deploy` still builds the site. The nightly
workflow instead runs the parser-only stages in `pipeline/nightly/`.
Runners install the pinned
scraper CLI separately from the pipeline environment using upstream's
existing Poetry lock, exported with hashes and platform markers.

A fresh runner cannot start with just a SQLite snapshot. Preserve the raw
archive, historical sessions, WEC reports, lobbying and WisconsinEye
offline inputs, and the HTTP/enrichment caches under `pipeline/_data/`.
Without them an import can lose history, fail on missing files, or repeat
large downloads. Keep paused sources paused and retain the current source
access checks; this draft does not initiate or alter collection.

At review time the bucket is regional Standard storage in `us-central1`,
with uniform bucket access, public access prevention, a blanket 30-day
delete rule, and seven-day soft delete. Its live objects total about
2.06 GiB; this does not include soft-deleted bytes. The local source archive
is about 3.56 GiB uncompressed, plus about 0.85 GiB in the upstream scraper's
`_cache/`. Both are included in the source seed. Cloud Run and Cloud Scheduler APIs are
disabled in the production project. No end-to-end nightly runtime or peak
memory benchmark has been established.

## Cost comparison

Cloud Run remains a fallback if the scraper cannot be split into jobs that
fit the hosted runner limit or needs stronger scheduling guarantees. First
prefer checkpointed, sequential Actions jobs for a multi-hour pipeline.
Cloud Run's free allowance
is shared across a billing account: 240,000 vCPU-seconds and 450,000
GiB-seconds monthly. Jobs are billed for their full instance lifetime,
including time waiting for upstream sites. In Iowa, excess usage is
$0.000018/vCPU-second and $0.000002/GiB-second.
[Cloud Run pricing](https://cloud.google.com/run/pricing)

Illustrative 30-night compute costs, **not measured runtimes**:

| Host / allocation | Minutes per night | Monthly compute after unused free allowance |
| --- | ---: | ---: |
| Public GitHub Actions, standard Linux | 30–330 per job | $0 |
| Cloud Run, 2 vCPU / 8 GiB | 30 | $0 |
| Cloud Run, 2 vCPU / 8 GiB | 60 | $0.83 |
| Cloud Run, 2 vCPU / 8 GiB | 120 | $6.01 |
| Cloud Run, 2 vCPU / 8 GiB | 180 | $11.63 |
| Cloud Run, 2 vCPU / 8 GiB | 240 | $17.24 |
| Cloud Run, 2 vCPU / 8 GiB | 360 | $28.48 |
| Cloud Run, 2 vCPU / 8 GiB | 480 | $39.71 |

Four to eight hours every night is 120–240 runner-hours in a 30-day month.
Public standard-runner compute remains $0 for that use; paid private-repo
minute allowances are not the limit here. However, **each hosted job has
a six-hour maximum**, including setup and state transfer. Plan for a
330-minute job timeout with collection stages bounded below five hours,
leaving time for state restoration, checks, and upload. Treat long nightly
execution as the baseline to measure, not a reason to assume free Cloud Run.
[Actions execution limits](https://docs.github.com/en/actions/reference/limits)

An eight-hour pipeline can use sequential jobs in one workflow, each
restoring only its required inputs and handing immutable checkpoints to
the next job. Do not split it into independently scheduled, overlapping
scrapers or reduce source delays to meet a time limit. Use source or date
boundaries that preserve the cumulative import. If the Wisconsin scraper
alone exceeds the limit, it needs a supported resumable boundary before
Actions can host it reliably; a longer overall workflow timeout cannot
extend an individual job's six-hour limit. Keep publication after all
stages and final integrity checks.

The Cloud Run examples exclude storage, network, scheduler, image storage,
and other projects consuming the free allowance. Its writable filesystem
uses instance memory, so restoring several GiB of source files must be
included in sizing; an apparently cheap 1–2 GiB configuration is not a
safe assumption. [Cloud Run filesystem contract](https://cloud.google.com/run/docs/container-contract#file_system)

Cloud Scheduler includes three jobs per billing account, then costs
$0.10/job/month. Artifact Registry includes 0.5 GB of storage and charges
for additional image storage; a working pipeline image has not been sized.
An always-on VM would also require sizing, patching, and network cost
review. Neither adds a cost advantage over free Actions compute here.
[Scheduler pricing](https://cloud.google.com/scheduler/pricing),
[Artifact Registry pricing](https://cloud.google.com/artifact-registry/pricing)

## Storage and transfer budget

Cloud Storage's eligible US regional free allowance includes 5 GB-months,
5,000 Class A operations, 50,000 Class B operations, and 100 GB monthly
outbound transfer from North America excluding China and Australia.
Free allowances are shared; available headroom has not been verified
against the whole billing account. Use compressed bundles rather than
uploading tens of thousands of individual files each night.
[Google Cloud free tier](https://docs.cloud.google.com/free/docs/free-cloud-features)

Model one complete compressed state bundle of `R` GiB per successful night,
one persistent seed of the same size, and one `S` GiB SQLite snapshot.
Seven live checkpoint days plus seven soft-delete days means approximately
14 bundles; 30 live snapshot days plus seven soft-delete days means 37
snapshots. Lifecycle deletion is asynchronous, so leave extra headroom.

```text
steady-state stored GiB ≈ 15 × R + 37 × S
monthly download GiB   ≈ 30 × R × full_restore_equivalents + site_deploys × S
                        + retries/bootstrap
storage cost           ≈ max(0, stored_GiB − remaining_free_GiB) × $0.020
```

For planning, `R = 1 GiB`, `S = 0.09 GiB`, and 30 site deploys give roughly
18.33 GiB stored and 32.7 GiB downloaded per month. Storage is about
$0.27/month if all 5 GiB of storage allowance is available, or $0.37 without
it; eligible transfer and bundle operations fit the free allowance when
unused elsewhere. Without free transfer, 32.7 GiB at $0.12/GiB costs about
$3.92 alone. Recheck shared allowance and actual compressed sizes before
enabling the schedule. This is a scenario, not the current invoice.
[Cloud Storage rates](https://cloud.google.com/storage/pricing)

For multiple jobs, account for every handoff: four full 1 GiB restores per
night plus 30 snapshot downloads would be 122.7 GiB/month, already above
the nominal 100 GB free allowance. Additional full checkpoint uploads also
multiply retained storage. Transfer only the source bundles needed by each
stage, measure total bytes across the entire workflow, and include staged
checkpoints in the budget. Free compute does not make repeated GCS restores
free. The single-bundle scenario above is not an estimate for four full
restores or four full checkpoint uploads per night.

The combined monthly forecast is **existing Firebase Hosting + existing
API/other charges + incremental storage/transfer**, with $0 Actions
compute. Do not call the total $0: current hosting traffic and billing
account usage have not been audited. Firebase Hosting includes 10 GB
storage and 360 MB/day transfer; excess Blaze usage is charged. Retained
hosting releases and visitor traffic need headroom too.
[Firebase pricing](https://firebase.google.com/pricing)

The parser enforces a 1 GiB limit on the total compressed source state and
a per-run restore budget equivalent to 50 GiB/month at 30 nights. Stage
handoffs count toward that budget; retries and other workflows still need
additional headroom. Each source directory is a separate bundle. It also
stores temporary database checkpoints, a final compressed SQLite file, and
private diagnostics (at most 10 MiB per stage/attempt). Include those in
retained-storage estimates; the simplified formula above excludes them.
Record compressed sizes, elapsed time, and peak memory on rehearsal runs.
If the total forecast exceeds $2, revisit retention and transfer before
activation; $10 is the absolute project ceiling, not the operating target.

The September 7 finance split adds three cumulative CFIS handoffs and one
bundle per committee month. Monthly workers start empty and upload only
their own transactions and registry; they do not each restore the full
archive. An offline rehearsal of the frozen seed measured 29.06 MiB per
cumulative CFIS bundle and at most 23.08 MiB for all 21 monthly bundles
combined, using the full registry in each month as a conservative bound.
That adds about 110.26 MiB uploaded and downloaded per successful run,
3.23 GiB downloaded per 30 nights, and 1.51 GiB stored across seven live
plus seven soft-delete days (about $0.03/month at the rate above).
All source handoffs together measured 22.12 GiB per 30 nights; temporary
SQLite handoffs, snapshots, deployment downloads, diagnostics, metadata
operations, and retries are additional. Actual source growth and live
run sizes still require measurement. Monthly merge downloads count toward
the existing 50 GiB/month guard. No additional GCP resource is required.

## Terraform changes

- `infra/snapshot-storage.tf` imports the existing bucket into management,
  preserving its region, storage class, public access prevention, uniform
  access, and seven-day soft-delete window. It prevents Terraform destroy
  and disables forced deletion of contents. It scopes 30-day expiration
  to `snapshots/` and adds seven-day expiration for
  `parser-state/checkpoints/`. The seed and current manifest do not expire.
- `infra/nightly-parser.tf` creates `gha-nightly-parser` and binds it to
  `.github/workflows/nightly-parser.yml` on `main`, for `schedule` and
  `workflow_dispatch` only. It grants source-state reads, append-only
  checkpoints/snapshots, and replacement of exactly
  `parser-state/latest.json` and `parser-state/lock.json`. It can read
  snapshot metadata/content to recognize interrupted publication. Seed replacement and snapshot deletion are
  excluded. Object-name listing is bucket-wide because GCS IAM cannot
  prefix-filter that permission. This account has no Firebase Hosting role.
- `infra/github-deploy.tf` maps workflow, ref, and event claims for that
  binding, and workflow, ref, and environment claims for the deployer: only
  `deploy.yml` on `main` in the `badgerpolitics-dev` or `badgerpolitics-prod`
  environment can assume it, so parser stages cannot release the site. The
  deployer reads only objects under `snapshots/`.

The import block is declarative: a plan reads the existing bucket; only an
approved apply records the import and changes its lifecycle policy. Do not
create a replacement bucket or put Terraform state into the archive bucket.
Objects outside the two expiring prefixes will no longer expire, so review
existing object prefixes before applying. No bucket-wide IAM policy is
replaced. [GitHub OIDC claims](https://docs.github.com/en/actions/reference/security/oidc),
[Cloud Storage roles](https://docs.cloud.google.com/storage/docs/access-control/iam-roles)

## Stages, contention, and recovery

`nightly-parser.yml` runs CI, then calls `parser-stage.yml` sequentially for
legislature, finance mapping, finance receipt refresh, finance audit,
individual committee months, committee merge, community, federal, import,
and enrichment. Each job has 330 minutes including setup, restoration, and
checkpoint upload; the
processing step has a five-hour deadline. A single stage that exceeds this
needs a smaller supported source/date boundary. There is no parallel
scraping and no reduction in source pacing.

### Daily policy job

The municipal expansion changes the source manifest. After merging it, let any
current parser run finish, then follow the policy-only activation below. Start
a fresh parser run with `resume_run` blank so it collects all new cities before import;
do not resume an old import checkpoint that lacks their archives.
The community stage creates those archives automatically; no seed upload or
infrastructure change is needed. Madison adds at most five previously uncached
meetings per run, Appleton and Waukesha two each. All report pending history on the site. See the
[city expansion review](research/wisconsin-city-expansion-2026-09.md).

The trusted workflow has one policy-first schedule at 01:17 UTC. Policy
checks finish before collection starts. The schedule uses
`NIGHTLY_PARSER_ENABLED`, the workflow concurrency group, and the existing GCS
execution lock. The policy job checks robots responses without downloading
records, importing data, or publishing a snapshot. Its processing limit is
20 minutes; an interrupted check remains unusable until refreshed successfully.

Before the first parser run after merging this change, dispatch **nightly parser**
on `main` with **policy_only = true** and wait for it to pass. Then dispatch it
with **policy_only = false** and **resume_run blank**. The Actions run titles
distinguish `source policy checks` from `nightly parser`.

Each parser stage reads the newest private report from
`parser-state/checkpoints/policies/`. Each source contacted must match the current
policy configuration and have a successful check less than 24 hours old.
An unrelated blocked host does not authorize collection from it and does not
invalidate successful checks for other hosts. An incomplete policy refresh
remains visible; collectors never search backwards for a more convenient result.
Reports carry pending/failed results as well as successes; readers never fall
back to an older success. Individual requests also enforce expiry, reviewed
paths, pacing, and live access/rate-limit responses. See the
[source policy details](../pipeline/scraper/README.md#shared-daily-checks-2026-09-08).

If a report is missing or expired, run the policy-only job before resuming a
failed parser. Changed directives or access denials require review; do not edit
report timestamps or fingerprints to force a pass. Paused sources remain paused,
and the separate archived-profile rules continue to preserve Milwaukee data.

This reuses the existing identity and append-only checkpoint permissions, with
no IAM or paid-resource changes. At a conservative 20 KiB per report and two
reports/day, seven live plus seven soft-delete days use under 1 MiB. Even 40
parser stages/day downloading a report add under 25 MiB/month. Including listing,
metadata reads and uploads, the incremental storage/API allowance is under
$0.02/month at [Cloud Storage's rates](https://cloud.google.com/storage/pricing)
before free allowances. Source archives,
SQLite snapshots, and their integrity gates are unchanged.

Finance rebuilds the legislative database for committee matching. Its inputs
include historical session rosters and legacy service records, which are
required for historical attribution and the curated term-event checks.

The September 7 rehearsal reached the original finance stage's five-hour
processing limit. The database rebuild took 17 seconds, committee matching
about 44 minutes, receipt refresh 41 seconds, and the historical audit
about 50 minutes. The all-month committee collector then ran for about
3 hours 25 minutes before the shared deadline stopped it. These are
observed component timings, not an end-to-end successful runtime.

Finance preparation now checkpoints each of those components separately.
The run freezes `finance_as_of` at its UTC start date. Receipt refresh and
the rotating audit use that date even if a retry crosses midnight, and the
committee plan includes **every month from January 2025 through that
date's month**, exactly the previous collection range. This freezes window
selection, not the upstream records themselves. The newest two committee
months are refreshed on every run; older months are re-read three a night
on a deterministic rotation, so the whole archive is re-verified about
weekly, the same policy the legislator receipts already follow.

The `finance-months` matrix has `max-parallel: 1` and fails fast. Its jobs
may finish in any order; each uses the existing collector with matching
`--since` and `--until` values, and creates an immutable monthly bundle and
completion receipt. Each receipt is bound to the run, revision, baseline
generation, frozen date, and month. A failed month has no reusable receipt.
Completed months are reused on resume without another source download.

The merge requires every planned receipt and verified bundle, validates
transaction IDs and month boundaries, and applies monthly outputs in
chronological order. The latest chronological committee observation wins.
Earlier candidate receipts, verified person mappings, and archive files
outside the refresh range remain intact. Duplicate transaction IDs across
months stop the run for reconciliation; they are never silently discarded
by SQLite replacement. A completed coverage marker is required before
downstream import and publication. Importers still rebuild from the whole
cumulative archive in one job, after all collection has finished.

CFIS keeps its reviewed ten-second request interval, redaction flag,
policy checks, and stop-on-throttling behavior. No requests run in parallel.
A single committee month still has a five-hour processing budget; if one
exceeds it, subdivide that window through the same complete-merge protocol.
The split avoids the original shared deadline but does not establish that
the entire workflow finishes within one night. Rehearse and measure before
enabling unattended scheduling.

Each job owns an isolated local SQLite file. Import finishes before
enrichment starts, and SQLite's backup API includes committed WAL writes in
the private handoff. The `.bill_counts.json` integrity baseline travels in
the manifest and is required on restore. No runner writes a shared SQLite
file, and site releases read only a completed, immutable snapshot.

The workflow concurrency group serializes runs; the generation-protected
GCS lock also covers cloud-writing `run.sh` executions. `run.sh --local`
retains its previous no-GCS behavior: coordinate those scrapes manually,
and never run two local imports against the same working database.

Checkpoints contain exact object generations and SHA-256 digests. Archives
reject traversal, links, special files, duplicate entries, oversized inputs,
and existing restore destinations. All collector output stays private;
bounded diagnostic tails are stored beside the checkpoint and expire after
seven days, followed by the existing seven-day soft-delete window. GCP
authentication is renewed after each processing step before uploads.

OpenStates jurisdiction filenames contain colons on Linux. Checkpoint
restores preserve those names on Linux while rejecting Windows drive paths
and, on Windows, colon names that could address alternate data streams.
Use Linux (including a Linux filesystem in WSL) to inspect these checkpoints.

For a failed run, rerun the failed jobs in GitHub, or manually dispatch the
workflow with `resume_run` set to the original numeric run ID. Completed
stages and committee months are reused. Resume requires the same source
commit and last-successful manifest generation; stale resumes fail. A new run on a
different commit starts with a blank `resume_run`. Interrupted partial
stages are rerun; only completed stages have reusable checkpoints.

After merging this split, start a fresh manual `nightly-parser.yml` run with
blank `resume_run`; checkpoints from the old finance implementation are
bound to its different revision. Keep the schedule disabled until that
rehearsal finishes and its runtime and combined cost forecast are reviewed.

Only a successful enrichment/integrity stage produces the final SQLite
snapshot. Publication copies that immutable candidate to `snapshots/` and
then advances `latest.json` with a generation precondition. A retry can
recognize a snapshot already copied before interruption. The two writes
are not atomic: a complete validated snapshot can be visible to deployment
before the source-state manifest advances. It never exposes a partial DB.

After the parser succeeds, `deploy.yml` runs CI, builds all sessions, verifies
the site, and releases dev. The footer's last-pulled date and API `imported_at`
come from that snapshot; the latest legislative action date only changes when
the source records do. The release checks live API metadata against its build.
This reuses the existing runner, Hosting project, and snapshot-download budget.

Locks are not automatically stolen. Normal success/failure cleanup releases
only its own lock. After cancellation or host failure, inspect the lock's
execution ID and confirm that execution has stopped before an operator
deletes **that generation**. Never remove a lock just because a job is slow.
If a checkpoint expires, restore fails; it does not silently fall back to
an older seed. Recover a reviewed baseline explicitly, preserving the bill
count baseline and the offline source archive.

## Running on a PC while the hosted schedule is paused

Keep `NIGHTLY_PARSER_ENABLED=false` and check that no other scraper or
manual parser is running. The two cron events can still appear as skipped
runs. The setting stays off until an operator changes it. Choose one local
environment. The Docker volume and a WSL home directory have separate
locks and do not coordinate with each other or the hosted workflow.

### Docker Desktop on Windows

With Git for Windows and Docker Desktop running Linux containers, run
the following from the repository root in PowerShell. The default command
runs CI only. It builds a local tool image with an empty build context,
then starts the existing shell script with a read-only copy of the Git
history and working files. It includes unignored new files. Keep secrets
in ignored files. No Ubuntu user distribution is needed. The x64 build
pulls Node from Docker Hub and downloads uv and OpenTofu from public
GitHub releases. Each archive must match its pinned SHA-256 before
extraction. The build requires no GitHub Container Registry login.

```powershell
.\pipeline\run-docker.ps1 -Mode ci
```

Use `-Mode verify-seed` to check the private backup, `-Mode run` for a live
collection or `-Mode resume -RunId ID` to resume a local collection.
Seed verification, run, finance and ordinary resume mount the private seed read-only.
The collection modes keep state, logs and snapshots in the local
`badger-politics-nightly` Docker volume. Keep the volume between runs.
The launcher passes no host tokens to the container.

If a source check stops collection, use `-Mode report` to see why. It reads
the newest local attempt with the existing image, a read-only volume and
networking disabled. An interrupted check never falls back to an older one.
If the first attempt stopped before collection, resolve the block and start a
new run. If a resume stopped, keep the original run ID.

### Legistar access check

After any provider retry window has passed, use `-Mode legistar` in PowerShell
or `--legistar` with the Linux launcher to check access independently. This
mode uses the project User-Agent and policy checks. Docker mounts neither
the private seed nor the checkpoint volume. The check requests only
`/robots.txt`, starting with the shared API and then the five city portals.
The reviewed response is HTTP 404 at each exact URL. A changed response,
redirect or denial stops the check. It cannot approve a later run.

For a persistent HTTP 403, save the UTC time, host, status and any denial
reference in the private recovery notes. Respect any retry timing. Avoid
repeated probes. The denial precedes all city-specific API requests.
Ask [Granicus Support](https://support.granicus.com/articles/en_US/Knowledge/Troubleshooting-Common-Legistar-Issues)
about the policy URL and approved public access for the affected jurisdictions.
The [API examples](https://webapi.legistar.com/Home/Examples) describe tenant
tokens for data endpoints. Never send a token to a robots URL.

### Collect other sources while Legistar is unavailable

After finance is complete, pass the original finance ID to
`-Mode collect-available -RunId ID` or `--collect-available ID`. This local
mode excludes all Legistar hosts from policy checks and collection. It
never publishes, prunes, changes the current manifest or completes a full
nightly stage. It needs the existing volume and does not import a seed.

The runner checks disjoint groups of hosts separately. It refreshes
municipal profiles from city websites, preserving paused Milwaukee profiles.
Only Green Bay votes are requested, through CivicClerk. Election downloads
keep the normal pinned-file cache. Federal votes, federal finance, the
offline docket archive, Wisconsin subject indexes, executive orders and
Capitol contacts use the existing collectors. A temporary legislative
database supplies the bill IDs for the analysis, companion and amendment
page caches. The database is discarded when the command exits.

Each completed command writes a compressed source archive and a receipt to
`parser-state/checkpoints/available/<local-run-id>/` in the Docker volume.
The 13 receipts include the source revision, baseline, finance generation,
policy digest, command and output hash. Repeating the same command verifies
completed steps and runs only missing work. Keep the original ID even when
the runner prints a linked ID. The linked run is limited to the reviewed
revision change for Appleton vacancies and community command order.
No partial receipt can satisfy a full stage or release check.

If a group fails, other independent groups can finish. The command exits
with an incomplete status and lists the affected steps. Review the private
logs in `logs/<execution>/` and honor any access or retry instructions before
another attempt. `-Mode report` shows only the most recent policy group.
Allow several GiB of local working space for expanded source archives and
the temporary database. Partial archives remain in the local volume.

### Validate a local database with September council records

After all 13 collection receipts are saved, run the following in PowerShell
from the repository root. Replace ID with the original finance run ID.

```powershell
.\pipeline\run-docker.ps1 -Mode build-local -RunId ID
```

This recovery mode accepts the reviewed December finance and collection
revisions and the exact private September 15 database in
`.private/deploy-failed.sqlite`. Current public exports omit donor fields
needed for internal aggregation. Keep both input and output databases private.
The old September `.private/exports/wi-filtered.sqlite` predates the donor
redaction step and must also stay private.
Docker prepares the Python environment from the lockfile before attaching
private inputs. The build container runs without a network and reads both the
database and the checkpoint volume through read-only mounts. It verifies
source receipts and the prior bill-count floor,
rebuilds from the saved archives and applies the cached enrichment pages.
A missing receipt, cache miss or failed check stops the build.

Milwaukee, Madison, Appleton, Waukesha and West Allis retain their September
meeting history, member identities, profiles and original coverage metadata.
That archive had 82 meetings pending across Madison, Appleton and Waukesha.
It contributes no upcoming meetings. The saved Green Bay collection includes
August 18 and December 15. The local builder restores July 7 and July 21
from the September archive after comparing council identities. The original
coverage metadata still counts meetings awaiting collection or refresh.

The November seed lacked 7,805 legislator receipts from November 2015 through
October 2016 and August 2026. The December 22 collector reused those months.
The local builder verifies the exact missing IDs, committee mappings and
unchanged overlapping rows before adding the archived receipts. It leaves the
separate committee transactions from the new monthly scans untouched.
Changed gaps or conflicting rows stop recovery for review. The `recovery`
entry in both `local_build` and the report gives the historical source and counts.

To repair the original validated December build without rerunning Docker,
run this from the repository root in the pipeline Python environment.

```powershell
python pipeline/build_local.py --recover-existing .private/nightly-builds/ORIGINAL_DIRECTORY
```

The command verifies both database digests and writes a separate
`recovered-*` directory only after checking the repaired copy. It accepts
only the reviewed original build. Do not use it to merge later source scans.

Each attempt gets a new directory under `.private/nightly-builds/` for
private command logs. A successful build writes `wi-local.sqlite` and
`validation.json` after the normal importer checks, SQLite integrity check
and foreign key check pass. The report includes council coverage and the
database checksum. The `local_build` metadata marks this database as local
only. Keep it out of release workflows. The command leaves the site database,
nightly checkpoints, published snapshots and current manifest untouched.

### Resume from finance with the December 22, 2026 Legistar review

Use `-Mode resume-legistar -RunId ID` or `--resume-legistar ID` only for a
local run that has already finished the finance merge and where record access
is available. A data denial requires access review before another attempt.
Use the original volume and source revision or the reviewed linked run
described above. This mode does not mount the seed. It verifies
the current baseline and completed finance months before checking all active
sources. It continues with community, federal, import and enrichment. A
successful integrity check advances the local snapshot only. This mode
retains the original checkpoints and never deploys.

The six policy URLs are [Web API](https://webapi.legistar.com/robots.txt),
[Milwaukee](https://milwaukee.legistar.com/robots.txt),
[West Allis](https://westalliswi.legistar.com/robots.txt),
[Madison](https://madison.legistar.com/robots.txt),
[Appleton](https://cityofappleton.legistar.com/robots.txt) and
[Waukesha](https://waukesha.legistar.com/robots.txt). The local checks
returned 403 where the previous review recorded 404.
[RFC 9309 section 2.3.1.3](https://www.rfc-editor.org/rfc/rfc9309.html#section-2.3.1.3)
allows attempts at other resources when the policy file is unavailable.
This mode accepts a direct 403 or 404 only for those exact files. A returned
policy, redirect, authentication challenge, retry instruction, exhausted
limit, server error or network failure stops the run. The private execution
log records the actual statuses in `legistar-robots.json`. The scoped policy
report cannot authorize an ordinary run.

The [public API](https://webapi.legistar.com/Home/Examples) and existing
[municipal review](research/wisconsin-city-expansion-2026-09.md) still
govern collection. Keep the identified collector, one-second minimum per
host, public council GETs and read-only InSite department and meeting
pagination. Use no new routes or credentials. If a records request returns
401, 403 or 429, stop and review access and retry timing before restarting.
The standard local and hosted workflows keep their existing checks.

### Local finance checkpoints

For a local run through the campaign finance merge, use `-Mode finance`.
It checks only the Legislature, OpenStates roster and Wisconsin campaign
finance hosts. The same path, identity, pacing and policy checks apply in
each collector. The run saves the legislature, monthly and merged finance
checkpoints, releases the lock and stops before community collection.
It leaves the last successful snapshot and manifest unchanged.

Save the printed run ID. After a successful legislature checkpoint,
`-Mode finance -RunId ID` continues an interrupted finance run.
Use `-Mode resume -RunId ID` with the same code to finish the full nightly
when all sources are available. It checks **all** active hosts again before
reusing any checkpoints. A partial report cannot authorize a full run.

### Linux or WSL

Use a Linux shell or WSL with a Linux home directory, Git, GNU tar, uv and
the initialized scraper submodule. From the repository root in PowerShell,
choose one command at a time.

```powershell
wsl.exe --exec bash pipeline/run-local.sh --ci
wsl.exe --exec bash pipeline/run-local.sh --verify-seed
wsl.exe --exec bash pipeline/run-local.sh --run
```

- `--ci` runs the six CI checks in a temporary checkout, including a
  history scan of the original repository. Install Node 22, npm, the native
  module build tools, Chrome, GNU time, curl and OpenTofu in Linux. Set
  `BROWSER_PATH` if Chrome lives outside `/usr/bin/google-chrome`.
  Dependency setup and the pinned scanner need network access.
- `--verify-seed` checks the original private seed in
  `.private/nightly-seed/manifest-upload.json` and its sibling archives.
  It leaves the files in place. With the pipeline dependencies already
  installed, `python -m nightly.local --verify-seed` from `pipeline/` works offline.
- `--run` runs the Python tests, lint, workflow checks and schema check,
  then checks source policies and runs the existing parser stages in order.
  Run `--ci` separately for the site, secret and infrastructure checks.
  Use a trusted checkout. The first run imports a verified seed, including
  historical bill counts. Later runs restore the last good local manifest.
  Live collection may take hours. The default uses public source access.
  If needed, supply a read-only `GITHUB_TOKEN` for the GitHub API in the
  Linux environment. No Actions runner registration or GCP login is needed.
- `--finance` or `--finance ID` starts or resumes the same limited local run
  as Docker's finance mode. Use `--resume-run ID` to finish the full nightly.

### Recovery

After a completed first stage, retry with
`wsl.exe --exec bash pipeline/run-local.sh --resume-run ID`, replacing
`ID` with the printed numeric local run ID. Resume requires unchanged
pipeline sources, dependencies, scraper pin and starting manifest.
Use a fresh run if the first stage never finished. A policy denial stops
collection and requires review. Never bypass it to resume.

Private files live under `~/.local/state/badger-politics/` in Linux or in
the Docker volume described above.
Inspect `logs/` for failures and `snapshots/` for the validated SQLite gzip.
Only a successful publication removes superseded local checkpoints and
snapshots. Current bundles have no time limit. If a machine crash leaves
`parser-state/lock.json`, confirm that exact execution has stopped before
removing the local lock. Keep these files outside Git. This path never
uploads a snapshot, replaces the working database or deploys the site.

Before restoring hosted service, check storage access with the parser
identity, clear any confirmed abandoned hosted lock by generation and
verify every reference in the hosted manifest. Source bundles written by
a hosted run under `parser-state/checkpoints/` normally expire after seven days.
The hardened runner holds current and previous accepted recovery inputs against
lifecycle deletion. This protection requires the prepared metadata-update IAM
grant; old published manifests are not retroactively protected merely by merging
code. Verify their references and migrate before restarting. The local archive
and hosted state advance independently.

## Bootstrap and activation

1. Apply the reviewed Terraform plan and set `GCP_PARSER_SA` from
   `nightly_parser_service_account`. Reuse `GCP_WIF_PROVIDER`. Configure
   the GitHub environment `nightly-parser` to allow `main` only. Keep
   `NIGHTLY_PARSER_ENABLED` unset until rehearsal succeeds.
2. In the trusted local checkout, verify a complete `_data/`, the upstream
   `_cache/`, and `data/.bill_counts.json`. Seed with an operator identity:

   ```bash
   cd pipeline
   uv run --locked python -m nightly seed --revision "$(git rev-parse HEAD)"
   ```

   The command compresses every source bundle and checks the combined
   1 GiB budget before uploading. It refuses to replace an existing current
   manifest. Keep the `.private/nightly-seed/` bundles and an offline archive
   copy; never commit or upload them as Actions artifacts. The parser
   service account deliberately cannot create or replace the seed.
3. Merge through normal required CI and code-owner review, then manually
   dispatch `nightly-parser.yml` on `main` with `policy_only=true`. After that
   passes, dispatch with `policy_only=false`. Check stage durations, source
   policies, private diagnostics, transferred bytes, and the final snapshot.
   A missing/changed source policy fails closed. Production hosting is not
   automatically released by this workflow.
4. After a successful rehearsal and combined cost review, set
   `NIGHTLY_PARSER_ENABLED=true`. The policy-first run starts at 01:17 UTC.
   GitHub may delay/drop scheduled runs and disables public schedules after
   60 days without repository activity. Use GitHub failure notifications and
   inspect `latest.json`'s `completed_at` for freshness. Clear the variable
   to stop future scheduled collection; an in-flight run must be handled
   separately. [Scheduled workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

## Recovery safeguards and activation prerequisites

The reliability changes do not activate schedules, apply IAM, migrate existing
checkpoints, or make source denials permissible. Keep collection disabled until
the execution host, authentication, source access, migration and cost review pass.

- Bill-count baselines are high-water marks; repeated small decreases cannot
  lower the next run's floor. Compressed private history inventories additionally
  preserve record identities and protected facts for bills, state/federal votes,
  finance records and council meetings/votes. Reports distinguish additions from
  missing or changed records, including finance totals by month.
- Existing manifests without history stop before collection. Adopt a separately
  reviewed database with `nightly adopt-history --database PATH
  --database-sha256 SHA256 --expected-generation GENERATION --reason REASON`
  while holding that execution's lock. Use the exact original database hash and
  current manifest generation. This advances only the history contract; it does
  not rewrite old checkpoints or lower bill floors. Cloud CLI actions require
  the normal run, attempt and revision environment. Never use the candidate that
  failed validation as an unreviewed replacement baseline.
  Supply a closed, self-contained SQLite export; nonempty WAL or journal files
  are rejected. Adoption inventories a private copy with the approved hash,
  verifies the source remained unchanged, and journals retention holds before
  advancing the manifest so interrupted adoption can be reconciled safely.
- A legitimate source correction needs `importer/history-correction.json` with
  `version: 1`, exact `before` and `after` inventory fingerprints, a reason and an
  HTTPS source reference. Keep review details private. The approval applies to
  that exact change only; later changes still fail. A bill-count decrease also
  requires separate review of its high-water baseline.
- CFIS scans check the reported count both before and after every complete scan,
  including the first attempt. A changing count requires a bounded refetch;
  a repeated pagination cursor stops instead of looping indefinitely. These
  checks establish listing consistency, not permission to remove historical
  identities or change donor references. Equal counts can still hide amendments,
  so the historical gate remains mandatory. Retaining accepted finance after a
  conflict must remain an explicit operator decision with the original as-of
  date; no automatic correction approval or standing fallback is enabled.
- The coordinator resumes only a compatible, unexpired plan using its original
  run ID, revision, base generation and frozen finance date. Local source
  fingerprints include the actual working files. Code edits intentionally make
  old continuations incompatible; preserve the original source and archives.
- Long collectors have immutable per-command receipts. Outputs are verified
  before reuse. Each cloud unit checkpoints after renewed authentication; a
  killed unit may repeat its own unfinished work, but earlier saved units survive.
  Failed hosts are suppressed for the remainder of the same execution. Independent
  community/federal work can save receipts while finance is blocked. Such receipts
  cannot satisfy stage completion, historical validation or publication.
- Lock takeover requires the exact former GitHub workflow attempt to be terminal,
  in the same repository and workflow, with the recorded revision. An elapsed
  deadline alone never permits takeover. Legacy/local locks still require proof
  and explicit operator recovery. Missing provider evidence leaves the lock intact.
- Owned temporary holds protect current and previous accepted recovery state.
  Held retention journals allow later cleanup of objects protected just before a
  publication crash. Cleanup checks ownership and generations and leaves operator
  holds alone. Lifecycle rules still expire superseded objects.
- Election-cycle validation runs before collection. `CYCLE` (or `PIPELINE_CYCLE`
  in Actions) must match the frozen collection date and reviewed WEC pins. Review
  the next cycle before collecting its files; do not guess new download URLs.
  The coordinator and collector jobs use the same configured cycle, including
  resumed plans. Local runs reject missing history and invalid cycles before
  requesting source policies. The pinned scraper's session catalog also needs
  review before a new legislative session; keep existing checkpoint revisions intact.

Local collection restores scoped policy reports: a denial still blocks that source,
while unrelated collectors can save progress. The six Legistar hosts are under an
operator hold, including policy probes. With the approved historical descriptor,
the community stage verifies the sealed five-council archive before collecting only
Green Bay. It keeps the original council coverage dates and records Green Bay's
check separately. Changed archive fingerprints fail verification. Retained sources
remain visible as gaps in the health report; they do not become fresh by rebuilding.

During 2027, unconfigured 2028 WEC files do not prevent use of reviewed 2026
candidate and referendum inputs. Upcoming elections are calculated for 2028, while
candidate records remain labeled 2026. Future ballot details stay unknown until a
matching reviewed overlay exists. Prior candidate-cycle rows use the incumbent's
verified historical term, including members who have since left office. The 2026
race pages and ballot feed select that period explicitly; current member/API
readers select the upcoming period. Off-year retention does not refresh the WEC check
date. Reviewed 2028 pins retire that fallback; 2028 collection cannot use stale 2026
pins. Frozen 2026 resumes continue to use 2026 even after new pins are introduced.

The local coordinator and scraper check the pinned legislative catalog before
collection. A missing active primary session, inconsistent active-session mapping
or stale event-calendar period stops the run
with a review instruction. This also applies to finance-only runs, which collect
legislative inputs first. Offline rebuilds remain available. The current pin lacks
reviewed 2027 metadata, so new-session collection remains blocked pending that review.
The [enrolled 2025 session calendar](https://docs.legis.wisconsin.gov/2025/related/enrolled/sjr1)
keeps the outgoing biennium through the January 4, 2027 transition. Runs frozen
January 1–3 therefore still require the reviewed 2025 catalog. From January 4,
the 2027 catalog is required; this boundary does not authorize guessed session
names, calendar URLs, or term mappings. Other unreviewed transitions remain gated.
Contacts and subject indexes receive the same frozen date, including on resume.
Contacts require one exact official roster URL for that legislative period and
cache by full URL, so a reused member number cannot serve an older session's page.
Archive replacement preserves bills and votes from sessions absent from fresh
output, checks filename collisions, and requires the jurisdiction catalog to cover
all retained sessions before replacing files. Existing checkpoint revisions and the
upstream pin are unchanged by these local fixes. Retained council bundles, including
saved resume outputs, are verified before the coordinator probes source policies.

Roster refreshes now stage complete directories and enforce their existing minimum
counts before replacement. The ordinary legislature stage fetches current,
retired and executive people together; a partial refresh or loss of a previously
present person ID leaves the prior people snapshot intact. Obsolete current-member
and committee files are removed only after a complete replacement is ready.
Previously accepted committee mappings for former legislators are retained when
their historical legislative terms remain present. A missing identity, conflicting
curation or a second owner still blocks replacement. Leaving office must not
silently filter that person's receipts out of later finance audits.

Run the read-only watchdog from a host independent of the scheduler being watched:

```bash
uv run --locked python -m nightly.health --manifest /private/state/parser-state/latest.json \
  --database /private/accepted.sqlite --output /private/health.json
```

Omit `--manifest` to read the private cloud manifest using the existing identity.
Exit status 1 means attention is needed, including a missing run, a success older
than 30 hours (daily cadence plus six hours of runtime grace), or missing/stale
source evidence. Source checks retain their separate 48-hour limit. Reports include
`run_age_hours`, `run_deadline`, and both limits for alert consumers. A running job
does not reset the last accepted-success deadline. Observed record dates are reported
separately from successful check dates; a new import timestamp does not make old
council coverage fresh. Connect this output to an approved notification destination
and test a deliberately missed run before calling the system unattended. No new
notification service or schedule is installed by these changes.

Missing or malformed manifests, authentication failures and unreadable databases
produce a fresh failing health report. Reports are replaced atomically and include
each council's original coverage check date and pending-meeting count. A pure
finance archive merge preserves the preceding source-check timestamp. Consumers
must check both the command's exit status and the report's `checked_at`: an output
write failure cannot update the report. This watchdog is not an adoption command,
and a recovered database outside the active manifest does not make the runner ready.

### Durable local alert queue

From `pipeline/`, the consumer runs the same checker with a 60-second deadline and
a unique temporary report. It checks the exit code, report time, required evidence,
and the existing 30-hour run / 48-hour source limits before resolving any incident:

```bash
uv run --locked python -m nightly.watchdog check \
  --manifest /private/state/parser-state/latest.json --database /private/accepted.sqlite \
  --queue /private/alerts/primary.sqlite --monitor nightly
uv run --locked python -m nightly.watchdog status --queue /private/alerts/primary.sqlite
```

Use a separate queue file in a directory restricted to the execution account. Never
use the accepted database, a checkpoint, or a manifest as the queue. Existing files
must have the alert queue's application/schema identifiers; corrupt or foreign
files are refused and preserved, including any pending recovery journal. Queue
identity is checked before SQLite opens the file for recovery or writing.
`status` and `deliver` cannot create missing queues.
Keep the queue on a local filesystem with reliable SQLite locking, not a network
share. Back it up using SQLite's backup API or while all writers are stopped.

Incident openings and resolutions are committed with their queue entries. Repeated
observations do not create duplicate alerts. Older concurrent observations cannot
replace newer results. Missing, stale, malformed or inconsistent reports retain
known pipeline incidents and open `checker_unavailable`; they never clear failures.
The health report includes explicit `conditions` and `evidence_complete` fields.
An unavailable manifest or incomplete evidence can add incidents but cannot resolve
any known incident. Integrity conditions remain independent of freshness conditions;
only a complete report can establish recovery. Older report formats without these
fields are treated as unavailable evidence.
Run freshness, source freshness and retained coverage use separate condition codes,
so retained historical councils cannot suppress a new missed-run alert. Consult the
private health report for detailed source and coverage information.

Delivery is explicit and requires an approved acknowledgement receiver:

```bash
uv run --locked python -m nightly.watchdog deliver --queue /private/alerts/primary.sqlite \
  --endpoint https://approved-receiver.example/alerts
```

This example is a placeholder, not a configured destination. The optional bearer
token comes from `BADGER_ALERT_TOKEN` (or the environment variable named by
`--token-env`); never put a token in the command or URL. Each JSON message contains
only `event_id`, `monitor`, `condition`, `transition` and `observed_at`. It contains
no issue text, source rows, donor records, paths, or credentials. The receiver must
durably accept and deduplicate the `Idempotency-Key` / `event_id`, then return a 2xx
response with `{"event_id":"<the same event ID>"}`. A generic webhook that only
returns 200 without this acknowledgement does not meet the contract. HTTPS is
required except for literal-loopback HTTP in local drills. Redirects are rejected.

Each attempt has a total 10-second deadline enforced by both caller and transport
worker, including if only the caller dies, a 4 KiB acknowledgement limit and a
30-second claim lease. Failed attempts retry after 1, 2, 4, 8, 16, 32, then at most
60 minutes. Each invocation attempts at most 20 events. Pending events have no
retry-count expiry and are never deleted automatically. An expired claim retries
the same event ID, including after a crash between receipt and local acknowledgement.
Delivery is **at least once**; receiver deduplication prevents repeated notifications.
Opening and resolution events remain ordered within each monitor and condition.

The independent observer uses its own local queue and reads the primary queue
without writing it:

```bash
uv run --locked python -m nightly.watchdog heartbeat \
  --watchdog-db /private/alerts/primary.sqlite \
  --queue /private/alerts/observer.sqlite --monitor nightly
```

A missing, unreadable, future or older-than-two-hours consumer heartbeat opens
`watchdog_unavailable`. A delivery pending for over 15 minutes opens
`delivery_stalled`, even while health checks are still running. Losing access to
the primary queue retains previously observed delivery incidents. Deliver the
observer queue independently with the same receiver contract. For another host,
inspect a consistent SQLite backup with its original timestamps; copying a stale
backup must not refresh the heartbeat.

`check` / `heartbeat` exit 0 only for fresh healthy observations, 1 for attention or
superseded evidence, and 2 for a local command/queue failure. `status` returns 1
for active incidents, pending delivery or an unobserved queue. `deliver` returns 1
while any event remains pending; it does not certify pipeline health. Monitor the
exit code as well as the queue. Queue write failures cannot alert through that same
queue; the independent observer and execution-host monitoring must detect them.

No schedule, service or notification destination is installed by these commands.
Before unattended operation, configure an approved receiver and independent
invocations: for example health/observer checks every 15 minutes and delivery every
minute. A second process on the same PC cannot detect a total PC outage; an
independent host/monitor must cover that failure, the observer itself, and its
delivery path. Verify that path with a deliberately missed heartbeat before enabling
the nightly schedule.

The local Docker launcher now registers every state-mutating worker before starting
it. Registrations bind a random worker token to the immutable container ID, Docker
engine, named volume and state mount. Lock ownership includes the registration
digest. Before starting a replacement worker, the host checks that exact identity.
It refuses running, paused, restarting, foreign, legacy or unverifiable owners;
elapsed lock age is never sufficient evidence. A stopped worker's logs are saved
under `.private/nightly-worker-logs/`, then its container is removed without force.
An authoritative empty container listing on the same engine proves it cannot run
again. Already-removed registered containers use the same absence proof, including
after interruption between removal and lock recovery.

Recovery journals the old owner and registration in `local-workers/recoveries/`
before conditionally removing its lock under a process-safe filesystem guard.
Concurrent recovery cannot remove a replacement lock. Failed queries or journal
writes preserve the lock. No Docker socket is mounted inside the worker, and no
checkpoint, retry reservation, archive or `latest.json` is deleted or rewritten.
Direct Linux/WSL runs without a registered Docker worker retain manual recovery.

Successful workers are removed after their lock is released. Interrupted workers
and staged source are retained when status is uncertain; the next local invocation
performs the checks above automatically. Old staged directories may need reviewed
cleanup after recovery. Code changes still create a new local source revision:
resume only with the original source snapshot, or begin a new offline build from
the verified adopted inputs under a new run ID. Automatic lock recovery does not
make incompatible checkpoints reusable or install a scheduler/notification channel.

Budget review must include two retained source states and snapshots, the compressed
history inventory, temporary command checkpoints, retries and seven days of private
release candidates/filtered bulk assets. Enforced source and transfer limits remain;
do not raise them to pass a failed run without measuring usage. No infrastructure
changes should be applied until the combined existing monthly budget is rechecked.
Restore checks the full projected transfer against the durable budget before
starting, then reserves each archive immediately before its download. Interrupted
transfers and retries stay charged; archives not yet attempted do not consume the
budget. An exhausted budget still requires review and is never reset automatically.

### Reconcile the reviewed December recovery inputs

`pipeline/reconcile_inputs.py` prepares a separate private input package from the
original finance/collection receipts and the exact reviewed September/recovered
SQLite files. Its `prepare` action requires `--store`, `--run-id`, `--reference`,
`--history`, `--output` and the original scraper `--pin`. Run it offline with
original files mounted read-only. It does not change active state or checkpoints.

The package carries normal monthly CFIS files with the approved missing receipts
restored once, the original archives, a recovered-record inventory and the approved
historical council database. Green Bay's normalized retained-meeting input states
its original source hash and check date; it is not a new provider response. The
council importer validates member identities and relationships. A fresh payload
that changes or drops a retained record requires review rather than silent repair.
Original coverage dates and pending counts remain unchanged.

The `build` action requires `--inputs`, its independently recorded
`--manifest-sha256`, a fresh `--output` directory and `--pin`. Mount only the sealed
inputs and source code, disable networking, and keep the recovered reference
database outside the build container. This runs all import/enrichment steps from
an empty database and verifies recovered history without a post-import repair.
Independently compare complete rows and coverage against the recovered reference,
as well as checking integrity, foreign keys and exact session bill counts.

This package is local recovery material, not an activated nightly state. The
ordinary-run historical-source policy, source access and explicit baseline
adoption still require their separate readiness checks. Never relabel old
checkpoints with the current build revision or publish this private package.

### Adopt reconciled inputs locally and replay the normal build

Local adoption is a separate, explicit operation. First preserve and checksum a
complete copy of the existing volume, including the exact current manifest and
every checkpoint. Keep that rollback copy outside the public repository. Record
the current manifest generation and the independently verified package digest.

Run `python -m nightly.adoption prepare` with `--package`, `--manifest-sha256`,
`--finance-receipt` and a fresh `--output` directory. This verifies the original
finance receipt against the reconciled package and embeds the approved historical
council source in the normal `local` bundle. Other source archives and the history
inventory remain byte-identical. The historical input also binds the existing
council files and profiles: changed inputs require review rather than silently
being ignored in favor of old data. Green Bay still uses its current inputs and
explicit retained meeting records. Historical calendars are excluded.

Rehearse adoption and a full offline build on a copy of state before changing the
actual volume. Independently compare complete database rows, original coverage,
foreign keys, integrity and per-session bill counts against the reviewed baseline.
Then run `python -m nightly.adoption adopt` with `--store`, the prepared `--package`
and its new `--manifest-sha256`, `--expected-generation`, a new numeric `--run-id`,
the scraper `--pin` and a review `--reason`. This command accepts only LocalStore,
holds the existing parser lock, verifies immutable objects, saves the exact old
manifest and prepared input manifest under `parser-state/adoptions/`, and advances local `latest.json` using
its expected generation. An interrupted attempt can reuse only identical objects.
It does not alter old collection receipts or revisions, publish or prune.

Replacing an existing history baseline additionally requires `--history-approval`
pointing to the exact reviewed correction used to verify the candidate database.
The approval must match both inventory fingerprints and include the review reason
and HTTPS source. Supply the history inventory from that verified build in the new
package; preserve the original package. Adoption saves an immutable review receipt
bound to both history archives, the input manifest and the rollback generation.
Missing or mismatched evidence blocks adoption and replay. Subsequent normal builds
use the reviewed baseline with the ordinary history gate, without a correction
override in the source tree.

Use `pipeline/run-docker.ps1 -Mode build-state -RunId NEW_NUMERIC_ID -Volume REVIEWED_VOLUME` to verify the
adopted state. Docker networking is disabled. The command executes the ordinary
Runner restore/import/enrichment/checkpoint path, starting directly from the
adopted source manifest without fabricated collector receipts. It retains the
original completed finance evidence and frozen date, uses the saved WEC files,
and blocks cache misses from contacting source hosts. Source-check timestamps
are unchanged. History, bill-count, transfer and integrity gates still apply.
Its private replay checkpoints cannot be published as a collected nightly.
Replay retries validate source references and frozen finance evidence against the
immutable adopted manifest, including completed checkpoints. Starting an ordinary
collection retires the active adoption markers; a later collected run cannot be
mistaken for the previously verified input package.

The database and validation report are written to a new private build directory.
The active input manifest and old checkpoints remain unchanged by this replay;
neither a production database nor a hosted snapshot is replaced. Keep the saved
previous manifest and full rollback inventory until activation and rollback have
been reviewed. Input adoption does not resolve source access, new-session review,
host recovery or independent alerting, and does not enable a schedule or deploy.

### Local continuation and rollover

Pass `-Volume REVIEWED_VOLUME` when operating on an adopted volume that differs
from the runner's backward-compatible default, `badger-politics-nightly`.
An explicitly selected volume must already exist; a typo stops before any build
or volume creation. Use the same volume for collection, resume and offline builds.
Keep the accepted volume name in private operating instructions.

An ordinary `-Mode run` reuses the newest compatible unfinished collection plan
from that volume. Compatibility requires the same source revision and input
generation, and a plan younger than six days. Its frozen date survives a January
restart. Offline builds and collection-only recovery plans are excluded. Changed
source, expired plans and superseded inputs remain preserved, but are not silently
resumed. Explicit `-Mode resume -RunId ID` retains the existing resume checks.

Federal collection derives House calendar years and Senate periods from the
frozen plan date. The date-only plan first selects a new Senate period on January
4, after the January 3 constitutional boundary. New menus must exist and validate;
an unavailable source is never certified as an empty successful Senate collection.
House collection uses the official legacy index and every declared range page;
it never probes beyond the published range to infer completeness. Cached identities and new responses are checked
before atomic file replacement; import and history checks remain mandatory.
Menus must include the complete contiguous sequence and cannot shrink from a
valid accepted menu. Roll calls require member positions and reconciled tallies;
House records without positions require explicit official vacatur evidence.
An outgoing House archive may contain January 1-3 votes in the next calendar year,
but its congressional period must still match the requested archive.

Old archives may contain provider error XML that the historical House importer
skipped as empty records. The importer now rejects such files. The collector
requires valid replacements for listed votes; a repeated upstream error remains
a source failure. Errors for numbers excluded by the complete official listing
are preserved in private `house-rejected/`, alongside saved listing evidence and
per-year receipts in `house-index/`. Listing pages and checksum-bound receipts
are retained in immutable generations; the current receipt advances atomically
only after its evidence and quarantined-file hashes are complete. Offline imports
also verify vacatur identities against their archive filenames.
Unexplained or valid cached records outside
the listing block collection. Preserve original input archives and reconcile a
copy before adopting the corrected bundle. An offline rebuild verifies preserved
data; it does not establish future source availability.

The 2027 Wisconsin session catalog, term mapping and event calendar must be
reviewed together before January 4 collection can pass the pinned preflight.
An off-year WEC build retains the reviewed 2026 election inputs and marks future
ballot status unknown. FEC's 2028 file and the current congressional roster must
also pass their normal source and identity gates. Offline simulations prove data
preservation, not future publication or source availability. These changes do not
enable schedules, host startup, notifications or deployment.

## Review and application

Run `tofu fmt -check -recursive`, `tofu init -backend=false`, and
`tofu validate` from `infra/` (Terraform equivalents also work). Save any
live plan under ignored `.private/`, outside Git:

```bash
tofu plan -out=../.private/nightly-parser.tfplan
```

Expect adoption of the existing bucket, a lifecycle update, the additional
WIF mapping, and the new parser identity/IAM grants. Investigate any
replacement, unrelated grant change, or API enablement before proceeding.
Apply requires a separately approved plan; applying the infrastructure
alone does not install the workflow, seed data, or schedule the parser.

The infrastructure apply completed on 2026-09-07: **1 bucket imported,
9 resources added, 2 updated, 0 destroyed**. The source seed and live
rehearsal are separate from that application.

At the initial infrastructure application, the GitHub environment `nightly-parser`
allowed `main`, `GCP_PARSER_SA` pointed to the applied identity, and
`NIGHTLY_PARSER_ENABLED` was `false`. Workflow files must reach `main` through
the normal review process before manual dispatch is available there.

Implementation validation on 2026-09-07: the full pipeline suite passed
(218 tests), including stage resume, stale-state rejection, lock ownership,
interrupted publication, safe extraction, and WAL backup. Ruff, workflow
guards, Terraform formatting, and Terraform validation passed. The pinned
scraper dependencies were installed for Linux and the CLI help command
started under Python 3.11 in WSL without fetching records. Live source
timing and cloud identity enforcement still require the rehearsal above.

Finance-split validation on 2026-09-07: **244 tests passed, 1 Linux-only
test skipped on Windows**; all 58 targeted finance/checkpoint tests also
passed on Linux. Ruff and workflow guards passed. Tests compare split and
unsplit collection against identical mocked source pages, including page
and month boundaries, amendments, deleted stale rows, historical receipts,
registry changes, interrupted months, resume, and missing-month rejection.
An additional offline full-seed rehearsal packed/restored all 21 monthly
bundles and preserved every archive file. Imports before and after merging
had identical ordered full-row hashes for 1,042,336 committee transactions,
1,132 committees, 233,677 candidate receipts, and 315 verified committee
mappings. Both isolated SQLite files passed `quick_check`. Raw inputs,
databases, and audit reports remain private. This verifies preservation on
frozen inputs; the new workflow still needs a live rehearsal on `main`.
