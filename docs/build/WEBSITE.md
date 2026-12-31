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
skipped, the tag must be `MAJOR.MINOR.PATCH` with nothing after it, the release must carry
`Alpha-OSK-Setup-{version}.exe`, that file's upload must have finished, and it must be served
from a GitHub host.

Two of those rules need spelling out, because each has sent someone looking in the wrong place:

- **`vX.Y.Z` is how a release is published, not what the two programs insist on.** Both strip
  any leading `v` or `V`, so `2.0.2` and `V2.0.2` are accepted too. What they refuse is anything
  after the numbers: `v2.0.2-rc1` is skipped, never read as 2.0.2. Keep publishing `vX.Y.Z`
  (the release checklist and the installer's own version resource assume it), but do not retag
  a release over a missing `v` when it fails to appear: that was not the cause.
- **A listed file is not always a finished one.** A failed upload leaves an asset under the
  right name with `state: "starter"` and a size of 0; one in progress is `open`. Both programs
  skip an installer in either state, or an empty one, as if it were missing
  (`updater.py::_upload_finished`, `isFinishedUpload` in the script), so the next newest release
  that can be downloaded is offered. They refuse on what the record says and not on a field it
  leaves out.

**One request failing is not both failing, and the two look different.** If the list request
fails or does not answer within 8 seconds, the buttons offer `latest`, which is what they did
before the list was read: a real installer and a real size, for 2.0.1, although a newer release
exists. If both fail, the buttons keep their static text ("Latest release", no version) and link
to the releases page. So a card showing 2.0.1 after a later release is a list request that
failed for that visitor (a rate limit, most often), not a release that was published wrongly.

**The rules live in two programs, so they are pinned by one file.**
`tests/data/release_selection_cases.json` is a list of API answers and the version each must
produce. `tests/test_updater.py::TestTheSiteAndTheUpdaterChooseTheSameRelease` runs it against
`check_for_update`, and the same file, byte for byte, is `tests/release-selection-cases.json` in
the website repo, where `tests/release-lookup.test.js` runs it against the script
(`node --test`). A change to what either program accepts starts as a change to that file, copied
to both repos in the same sitting.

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

