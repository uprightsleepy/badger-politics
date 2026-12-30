# Dependency security maintenance

Use the committed `site/package-lock.json` with `npm ci --ignore-scripts`.
Rebuild `better-sqlite3` from source as documented in the CI workflow. The site
requires Node **22.23.4 or newer**; the local Docker runner supplies a compatible
Node 22 runtime. An older host Node installation can inspect the lockfile but
must be upgraded before running the updated site tools directly.

The reviewed Firebase CLI is **16.0.1**, pinned exactly in `site/package.json`
and checked by `pipeline/nightly/release.py`. Update both together and rerun the
release protocol tests. The CLI's Hosting deploy and immutable-version clone
interfaces remain in use. No Functions, emulators or new Firebase services are
enabled by this dependency update. See the [Firebase 16 release notes](https://github.com/firebase/firebase-tools/releases/tag/v16.0.0)
for its Node requirement and security dependency updates.

## Scoped overrides

Some parent packages still constrain their dependencies to vulnerable major
versions. The overrides in `site/package.json` are limited to those parents:

| Parent | Replacement | Reason and compatibility boundary |
| --- | --- | --- |
| `svgo` | `css-select` 7.0.0 and `css-what` 8.1.0 | Removes the vulnerable selector/DOM chain. SVGO uses the supported selector functions and its own adapter. Node 22 supports the replacements' ESM interface. |
| `archiver-utils` | `glob` 14.0.9 | Fixes cancellation and pattern-processing advisories while retaining the `glob.sync` interface used by file expansion. |
| `exegesis` | `glob` 14.0.9 | The controller loader uses the same supported synchronous glob interface. |

These are real package replacements, not audit exclusions. No advisory is
suppressed. `site/scripts/tests/dependency-compatibility.test.mjs` exercises SVG
styling, malformed SVG rejection, archive exclusions and recursive controller
loading through the actual parent packages. The release tests also reject old
and unreviewed Firebase versions before executing any command.

Revisit each override when its parent accepts patched versions natively. Remove
it only after the fresh audit and compatibility checks pass. The relevant
upstream changes are documented in [css-select 7](https://github.com/fb55/css-select/releases/tag/v7.0.0),
[css-what 8](https://github.com/fb55/css-what/releases/tag/v8.0.0), and
[glob 14](https://github.com/isaacs/node-glob/blob/v14.0.9/changelog.md).

## Verification

Run `npm audit --package-lock-only --ignore-scripts` from `site/`, followed by
`pipeline/run-docker.ps1 -Mode ci` from the repository root. Include development
dependencies: the build, verification and deployment tools are part of the
pipeline's security boundary. Do not force dependency downgrades merely to
satisfy an audit recommendation.

An audit establishes coverage against the registry's currently known advisories;
it does not prove the absence of undisclosed vulnerabilities. These checks do not
deploy, activate schedules, migrate checkpoints or modify the accepted database.
