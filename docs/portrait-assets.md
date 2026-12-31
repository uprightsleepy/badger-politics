# Cached senator portraits

Current Wisconsin state senators' portraits are served from small WebP files
under `site/public/portraits/`. Their filenames are the SHA-256 of the served
bytes, so `/portraits/**` can use immutable caching. The build requires no
network access, new service, or new dependency for these images.

`site/src/data/portraits.json` maps the previously attributed image URL to the
local derivative and records its exact official source URL, original JPEG
checksum, dimensions, and name. The four formerly third-party images were
matched by unique full name to the official [2025 Senate roster](https://docs.legis.wisconsin.gov/2025/legislators/senate);
their entries also record that attribution basis. Database records and public
source exports remain unchanged. These official identification images retain
their original ownership; the repository's code license does not relicense them.

The shared lookup uses exact URLs, never names, slugs, or a nearby seat. Missing
or changed URLs retain the existing source or missing-image behavior. When a
roster introduces a new image, review its attribution and source policy before
adding a derivative. Do not silently reuse a predecessor's image.

The December 30, 2026 review covered `docs.legis.wisconsin.gov` member JPG paths,
its [robots policy](https://docs.legis.wisconsin.gov/robots.txt), and the linked
Legislature [help](https://legis.wisconsin.gov/about) and
[FAQ](https://legis.wisconsin.gov/about/faq). No applicable restriction on these
portrait paths was found. Collection used an identifying User-Agent, at least
one second between requests, bounded transport retries, no off-host redirects,
and immediate stops for access denials or rate limits. Other image hosts were
not copied. Preserve this narrow review scope for future refreshes.

To refresh an asset, preserve the original privately, record its checksum and
exact official attribution, and use the installed Sharp image processor to
create a WebP at quality 82, fitting within 240 × 320 without enlargement.
Use the resulting file's full SHA-256 as its filename. Keep the source mapping
and file together; never replace bytes at an existing immutable URL.

`scripts/tests/portraits.test.mjs` verifies source provenance, filenames, file
checksums, dimensions and cache configuration. After a complete site build,
`node scripts/portraits.mjs` checks the senator profiles and shared displays
with external images blocked, including operation without JavaScript.
