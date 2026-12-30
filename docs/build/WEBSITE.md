# The website (alphaosk.com)

This doc holds the full write-up behind the CLAUDE.md section of the same name.

## The website (alphaosk.com)

Source in `owenpkent/alpha-osk-website`, cloned alongside this repo as `alpha-osk-website`. One
static page, no build step, no dependencies, deployed from the repo root on Netlify. It is the
same shape as the author's other site repos (`reflex-website`, `okstudio-website`): plain HTML
plus one stylesheet and one script, with `netlify.toml` carrying the security headers, cache
rules and the apex redirect.

**A release never edits it, and that is the point.** `scripts/alphaosk.js` reads the newest
release from the releases API on page load and writes it into the download buttons, so there is
no version string in that repo to go stale. If that fails (rate limit, offline, a blocked origin)
the buttons keep the static text the markup already carried, which is why none of them say a
version number on their own. Two consequences: the CSP in `netlify.toml` must keep
`https://api.github.com` in `connect-src`, and a release that does not appear on the site is a
releases-API question, never a site deploy question.

**"Newest" is not the release marked `latest`.** `latest` is parked on 2.0.1 for the sake of older
installs (see *When the certificate is renewed* in `AUTO_UPDATE.md`), so the script makes two
requests under `api.github.com/repos/owenpkent/alpha-osk-releases`, `releases/latest` and
`releases?per_page=10`, and offers the highest version found in either, as the updater does. It
vets a release by the rules of `updater.py::check_for_update`: drafts and pre-releases are
skipped, the tag must be exactly `vMAJOR.MINOR.PATCH`, the release must carry
`Alpha-OSK-Setup-{version}.exe`, and that file must be served from a GitHub host. If the list
request fails or does not answer within 8 seconds, the buttons offer `latest`, which is what
they did before the list was read. The rules live in two places, so a change to what
`check_for_update` accepts is also a change to that script and to its test
(`tests/release-lookup.test.js` in that repo, run with `node --test`).

**Its content is derived from this repo, so this repo is the authority.** The copy comes from
`README.md` and `docs/PRIVACY.md`. When the two disagree the site is stale, and the claims most
likely to go stale are named in that repo's own README: the platform table (macOS is listed as
not yet released), the note that the telemetry endpoint is not deployed, and the test count.
Changing any of those three here means changing them there in the same sitting.

**The screenshots and icons are generated, not hand-made.** `images/screenshots/` is copied from
this repo's `assets/screenshots/`, which `scripts/capture_screenshots.py` produces against a
sandboxed config directory and a demo vocabulary, so nothing on the public site is anybody's real
typing. The favicons and the Open Graph card come from this repo's logo through that repo's
`tools/gen_assets.py` (PySide6, no new dependency), so the site's icon and the application's icon
cannot drift apart.

