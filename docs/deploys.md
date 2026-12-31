# Deploys

## Current mode: local Docker, GitHub Actions disabled

GitHub Actions is disabled at the repository level. Keep it disabled before
and after pushing verified changes; do not dispatch workflows or enable
schedules. Local CI runs with `pipeline/run-docker.ps1 -Mode ci` without an
Actions runner registration. A Git push does not authorize deployment.

An explicitly authorized local Hosting release uses the repository's pinned
Firebase CLI, the complete `BUILD_SESSIONS=all` build, and every applicable
gate below. Preserve a private source/artifact checksum manifest and receipts.
Verify dev, promote identical artifacts to prod, and repeat live verification.
Never upload private databases, raw archives, credentials, or raw donor records.
Do not overwrite cloud snapshots or publish GitHub Releases under this local
exception. Preserve rollback versions and the approved storage budget.

The cloud workflow descriptions below document the inactive architecture;
they are not instructions to enable or run GitHub Actions.

## Why it works this way

A Firebase Hosting release replaces the *entire* site. There is no partial
upload and no merge: whatever is in `site/dist` at deploy time becomes the
whole of badgerpolitics.org. That makes two ordinary mistakes destructive.

1. **A partial build.** `npm run build` defaults to two sessions, because a
   full build is slow to iterate on. Production needs `BUILD_SESSIONS=all`.
   Deploying a default build removes roughly 38,000 pages, and nothing in
   the build output says which kind you got.
2. **Deploying uncommitted work.** Deploying from a working copy publishes
   whatever happened to be on disk, which may include half-finished edits
   and will not match any commit you can point at afterwards.

Cloud CI builds from a checkout of the commit. Local releases must seal and
verify their source and artifact checksums before upload; preserve unrelated
working changes. In both paths, `scripts/preflight.mjs` refuses to release a
build that does not match the database that produced it.

## Inactive cloud triggers

| Trigger | Workflow | What happens |
| --- | --- | --- |
| Pull request | `ci.yml` | Ruff, pytest, schema applies, site typecheck, workflow guards, `tofu validate`. No secrets, no deploy. |
| Push to `main` touching `site/**` | `deploy.yml` | Full gate chain, then release to **dev**. |
| Manual (`workflow_dispatch`) | `deploy.yml` | Same chain, released to the target you pick. Defaults to **prod** — this is how production is promoted. |
| Successful nightly / manual parser on `main` | `nightly-parser.yml` → `deploy.yml` | Collection → import → checks → private snapshot, followed by the full dev release gates. Failed, cancelled, and policy-only runs do not release. The nightly schedule requires `NIGHTLY_PARSER_ENABLED=true`. See [parser runbook](nightly-parser-hosting.md). |

In the cloud design, production is never released automatically. Pushes and successful parsers rehearse on dev; you
promote when dev looks right. This is a public record, so nothing reaches
constituents as a side effect of committing.

## The gates, in order

These gates apply to releases; the inactive `deploy.yml` also implements them. Each one has to pass.

1. **Database integrity** — `PRAGMA quick_check` plus a floor on the bill
   count. A truncated download still produces a file; only a query proves
   the file is a database.
2. **Preflight** (`site/scripts/preflight.mjs`) — asserts the built tree
   against the database it was built from: every session present, one page
   per bill, per legislator and per roll call, a search index at least as
   large as the bill count, the landing pages present, and the independence
   disclaimer on the homepage, plus the About page's coverage table and the
   recorded integrity-check results. It derives its expectations from the
   data, so it never needs updating when the counts change. The check results
   come from `meta.integrity_checks`, which `importer.checks` writes on every
   run, so a release database must have had the checks run against it before
   the build or preflight fails.
3. **Site verification** — `links`, `responsive`, `a11y`, `verify`. `links`
   also fails a page whose share image (`og:image`) was not rendered: the
   build lists per-page cards in `/og/cards.json` and
   `scripts/share-cards.mjs` renders them in Chrome before Pagefind runs.
4. **Post-release smoke test** — hits the released target's public URL,
   asserts 200s on pages, a feed and an API file, and checks that HTML is
   still served with `must-revalidate`. A page cached for an hour once hid
   a broken deploy for exactly that long.
   The live API metadata must also match the snapshot used for the build,
   and the API must send `Access-Control-Allow-Origin: *` (the API, feeds,
   and calendars are readable from any origin). `scripts/csp.mjs` then
   checks the served Content-Security-Policy, including that `/embed/`
   cards, and nothing else, may be framed by other sites.

The gates are also where three latent defects surfaced the first time this
ran: `npm ci --ignore-scripts` leaves `better-sqlite3` unloadable, the
browser harnesses could not start on Linux, and the JSON API, Atom feeds
and calendars were never generated outside `run.sh` — so a site-only build
would have released with all 20,580 of those links broken.

Validate layout changes in Linux Chrome before merging. The deployment runner's
system font can be wider than Windows fonts, so a Windows-only responsive pass
does not establish that the release check will pass.

## Bulk downloads

The inactive cloud production workflow also publishes the bulk CSVs and the filtered SQLite
database (`pipeline/dataproducts/bulk.py`) as a GitHub Release, because the
Hosting origin must never serve large files. The credentialed `deploy` job
packages them (`python -m dataproducts.bulk`) after the live checks pass and
hands them over as a one-day artifact; the separate `publish-downloads` job,
the only job anywhere allowed `contents: write` (`check_workflows.py`
enforces it), verifies `SHA256SUMS`, creates a `data-<UTC timestamp>` release
marked latest, and deletes all but the three newest data releases. It holds no
cloud credentials and checks out no code. Dev releases publish no bulk files.
Local Hosting releases also leave GitHub Releases unchanged, so
`releases/latest/download/<file>` may be older than badgerpolitics.org. Compare
the export's release date and README with the site's source coverage dates.

## Credentials

There is no service-account key anywhere. GitHub Actions federates into
`gha-site-deployer@badgerpolitics-prod.iam.gserviceaccount.com` through
Workload Identity, restricted in two places:

- the provider refuses to exchange a token whose `repository` claim is not
  `uprightsleepy/badger-politics`, so no other repo can reach the pool
- the service account is bound to two principals built from a mapped
  `deploy` attribute combining the workflow, ref, and environment claims:
  `uprightsleepy/badger-politics/.github/workflows/deploy.yml@refs/heads/main:refs/heads/main:<env>`
  for the `badgerpolitics-dev` and `badgerpolitics-prod` environments

A pull request runs with `refs/pull/N/merge`, and any other workflow on
`main` (including nightly parser stages, which run third-party scraper code)
has a different `workflow_ref` or environment. Those principals hold no
roles, so they cannot assume the identity even from inside this repository.
Collector subprocesses also run without the Actions OIDC request variables.
Note the restriction has to live in the principal, not in an IAM condition:
mapped attributes are not visible to IAM conditions during impersonation, so
a condition on `request.auth.claims['attribute.ref']` is silently always
false and denies every deploy. The service account holds
`firebasehosting.admin` on the prod and dev projects and *read-only* access
to objects under `snapshots/` (plus bucket-wide name listing, which GCS IAM
cannot prefix-filter; parser state and archives are not readable), so a
compromised run can publish a site but cannot alter or delete the database.

Two repository variables wire it up. They are not secrets — the conditions
above are what make the identity safe, not the obscurity of these values:

- `GCP_WIF_PROVIDER` — full provider resource name
- `GCP_DEPLOY_SA` — deployer service account email

Organisation logos use existing local assets, with monogram tiles for
missing logos. No logo API secret is required.

## Where the data comes from

The site release workflow does not scrape. A parser-triggered release reads that
execution's immutable `snapshots/parser-RUN-ATTEMPT.json` receipt, verifies its
revision, and downloads the exact snapshot generation and checksum. A code-only
dev release uses the accepted `parser-state/latest.json` snapshot. CI and checkout
use the triggering code revision. Raw snapshots must not enter Actions
caches because pull requests can access base-branch caches. New snapshots
use unique UTC timestamp/UUID names; older dated snapshots remain readable.

In the cloud design, **a deploy publishes the data as of the selected snapshot**,
not as of the moment you deploy. Site changes go out immediately; data
changes wait for the next snapshot.

## Rolling back

Hosting keeps previous versions. The CLI is the locked `firebase-tools` in
`site/` (install it with `npm ci --ignore-scripts` there first):

```bash
site/node_modules/.bin/firebase hosting:rollback --project badgerpolitics-prod
```

Prefer the guarded recovery command after inspecting the private deployment receipt:

```bash
cd pipeline
uv run --locked python -m nightly.release rollback --state /private/deployment.json
```

It refuses a newer live version, restores the recorded previous immutable version
with the pinned CLI and compares hosted file hashes. Hold exclusive deployment
control throughout recovery: Firebase release creation has no compare-and-swap
contract, so the precheck cannot fence a simultaneous manual deployment. Rollback
remains an explicit incident action, not an automatic response to one failed probe.
The workflow retains before/after receipts privately under
`release-candidates/RUN-ATTEMPT/`; failed or uncertain CLI completion requires review.
Keep all Hosting rollback versions.

## Inactive cloud promotion reference

Do not run the commands in this section while Actions is disabled. The local
Hosting exception above excludes the snapshot and bulk publication steps here.

`run.sh` can still release **dev** (it runs preflight, but not the browser,
link, or live checks). It refuses a working tree with uncommitted changes,
uploads the snapshot before releasing, and refuses `badgerpolitics-prod`
outright. Promote production through the workflow:

```bash
gh workflow run deploy.yml -f target=badgerpolitics-prod -f candidate=DEV_RUN-ATTEMPT
```

Dev builds and passes all local/live gates before its candidate receipt is sealed.
Production requires that exact candidate and code revision, clones the immutable
dev Hosting version, then repeats smoke/CSP/metadata checks and compares every
application file hash. It does not rebuild. The two Firebase-generated initialization
files are project-specific and excluded from the application comparison. Filtered
bulk downloads are retained with checksums in the same private candidate and handed
to the existing publication job only after production verification. Candidates expire
after seven days, and promotion requires that `main` still points at the
candidate's revision, so any later push needs a fresh dev run first; Hosting
rollback versions are unaffected. Candidate storage IAM
and lifecycle changes require a separate infrastructure review/application.
