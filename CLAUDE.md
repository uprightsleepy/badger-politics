# Badger Politics

Free, static Wisconsin politics site (v1: legislature module). badgerpolitics.org.
Local Docker pipeline: openstates-scrapers (wi) → SQLite → private checkpoints.
GitHub Actions and schedules remain disabled. Follow AGENTS.md for commit/push
defaults and docs/deploys.md for explicitly authorized, gated Hosting releases.

## Commands
- Local CI: `.\pipeline\run-docker.ps1 -Mode ci`
- Pipeline recovery: use the appropriate checkpointed mode in docs/nightly-parser-hosting.md.
- Import only: `uv run python -m importer.import_openstates _data/wi data/wi.sqlite`
- Checks: `uv run python -m importer.checks data/wi.sqlite`
- Site dev: `cd site && npm run dev`   Build: `npm run build`
- Tests: `uv run pytest pipeline/tests`
- Infra: `cd infra && tofu plan` (never apply without asking)
- Hosting: explicit authorization, pinned Firebase CLI, all sessions and gates; verify dev before identical prod artifacts (docs/deploys.md).

## Deploy targets
- `badgerpolitics-dev` -> https://badgerpolitics-dev.web.app
- `badgerpolitics-prod` -> https://badgerpolitics-prod.web.app, badgerpolitics.org (www 301s to apex; .com 301s via Porkbun forwarding)
- Snapshots: `gs://badgerpolitics-prod-snapshots/snapshots/` (private, 30-day lifecycle)
- Do not dispatch workflows, enable schedules, overwrite snapshots, or publish bulk downloads under a local Hosting authorization.

## Hard rules
- SQLite is the only database. Never introduce Cloud SQL/Firestore/Postgres.
- Integrity checks gate deploys. Never weaken a check to make a run pass;
  fix the scraper/importer or fail the run.
- Rows with source='legiscan' must never be exposed via bulk export.
- Do not modify vendored/pinned openstates-scrapers code in-tree; write
  patches in pipeline/patches/ and document upstream PR intent.
- Keep the serving path 100% static. No servers, no functions, no LLM calls.
- Cost ceiling is ~$2/mo: reject any change that adds a paid GCP resource.
- Every page footer must include the independence disclaimer (see site/src/components/Footer).
- Analytics = GoatCounter only. Never add Google Analytics, tracking cookies, or any consent-banner-requiring script.
- Personalization is localStorage-only. No accounts, no server-side user data; addresses are never stored.
  A submitted address goes only to the Census geocoder. The one exception: when PUBLIC_PLACES_KEY is set,
  as-you-type suggestions (site/src/scripts/addressSuggest.ts) send the typed text to Google Places, and
  every address field and the About page must say so (conditional on PLACES_KEY). No other address traffic.
- The static JSON API and all exports are provenance-filtered: source='legiscan' rows never appear in them.
  Site pages may show those rows, credited to LegiScan with links to the record and its CC BY 4.0
  license (site/src/lib/legiscan.ts).
- Interact with openstates-scrapers ONLY as a subprocess CLI (os-update). Never `import` their modules into our Apache-2.0 code (GPL boundary).
- Vote attribution: match against a session-scoped roster; any ambiguous surname is a hard failure, never a best guess.
- Dependencies are hash-pinned (uv.lock / package-lock.json); `npm ci --ignore-scripts`
  everywhere, then `npm rebuild better-sqlite3 --build-from-source` by name (the
  flag leaves that native module with no binary; rebuilding one named package
  still blocks every other package's install scripts, and compiling avoids its
  unchecksummed prebuilt download). No deploy ever runs from a PR.
- LTSB GeoJSON is the authoritative district source; Census is geocoding only.

## Gotchas
- docs.legis subject-index page is infinite-scrolled; scraper handles it — don't "fix".
- Assembly roll calls: Y/N/NV table cells; scraper raises if name counts ≠ header counts. That's intentional.
- WI election cycle: Assembly all seats every 2 yrs; Senate odd districts in midterms, even in presidential years.
