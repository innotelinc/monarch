# Changelog

Notable changes to Monarch, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); releases are tagged
`v1.<n>` (see [Earlier releases](#earlier-releases)).

Monarch had no changelog before v1.22, so everything older is summarised from its
release tag - `git log <tag>` still has the full detail. From v1.22 on, entries
are written by hand and describe the behaviour change, not the commits.

## [Unreleased]

### Fixed

- **CNBC on channel 46 no longer stops after a minute or two.** The old
  `4.30.180.36:8420` feed began answering HTTP 403 (`cached_negative`) after
  about 20 seconds even for one direct FFmpeg client, and a local caching relay
  could not prevent it. `data/livetv-extra.m3u` now points CNBC at the Samsung
  TV Plus UK live feed, which works with Jellyfin's browser user agent (Jellyfin
  does not forward an M3U referrer); the dial carries the feed and the temporary
  `monarch-cnbc-relay.service` is removed. The feed's ad breaks and on-screen
  clock differ from the US cable channel in some hours.

- **ClipBucket's system-info page no longer reports a PHP/database time
  mismatch or an unreadable nginx configuration.** The entrypoint now writes
  the container's `TZ` to PHP's FPM and CLI configuration, gives
  `containeruser` ownership of `/var/log/nginx`, and hands over
  `/run/nginx.pid` once nginx writes it. PHP and MariaDB therefore report the
  same local time, and `nginx -T` as the web user succeeds and includes
  `client_max_body_size 2M`.

- **`jellyfin-tls.py --renew` reads Let's Encrypt certificates from the edge's
  download endpoint.** A certificate NPM manages through Let's Encrypt
  (`provider: letsencrypt`, the current `media.innotel.us` certificate #240)
  carries no certificate or key in its API row, so `--renew` stopped with "keeps
  no key" and `monarch-jellyfin-tls.service` failed on its weekly run. NPM's
  `/api/nginx/certificates/<id>/download` endpoint serves the material as a ZIP
  (cert, chain, fullchain and private key); the script now falls back to it when
  the row has no key, while custom (`provider: other`) rows still read inline.
  The test that asserted the old refusal now covers both the ZIP path and a ZIP
  that really has no key.

### Added

- **Seerr offers Cerulean Authentik SSO beside Jellyfin sign-in.** The
  `jellyseerr` service now runs the `seerr-team/seerr:preview-new-oidc` build.
  `scripts/seerr-oidc.py --apply` creates/updates a dedicated `monarch-seerr`
  Authentik application bound to `cerulean-platform`, adds its redirect URIs,
  and writes `oidcLogin` + provider config into Seerr's `settings.json` (then
  restarts the container). Jellyfin sign-in stays enabled.
- **Recyclarr and Cleanuparr are part of the Monarch stack.** Recyclarr syncs
  TRaSH Guides profiles to Sonarr/Radarr from configs monarch-init writes; the
  nightly schedule then keeps them current. Cleanuparr is wired to Sonarr,
  Radarr and Transmission and publishes `cleanuparr.<domain>` through a
  Cerulean SSO gateway (`cleanuparr-sso`, host port 14015) with local login
  bypassed only for trusted/private addresses.

- **The proxy check asks the right question, and the deployment's currency is on
  the board.** `npm-proxy-hosts.py --check` now sends `GET /` with the row's
  public name in the Host header and reports the status it got back: every gated
  row on this host answers `302` to Cerulean Authentik, which the ok line prints
  as evidence, and a `502`/`504` is drift — the case a completed handshake could
  not see, because something *did* accept. `drift-check.sh` writes its deployment
  verdict to `deployment-status` beside `splash-status`; `monarch-health` serves
  `GET /deployment/health` (200 only while the checkout is `origin/main` with a
  clean tree) and adds a section to `/status`; and the board carries a
  **Deployment** tile whose dot reads the same verdict from inside the compose
  network, so a stale checkout is a red tile rather than a shell prompt. A
  *missing* verdict is attention, not health — that is precisely the state the
  host was in while it sat 35 commits behind with every other dot green.
- **Two silences that made a broken deployment look healthy are checks now.**
  `npm-proxy-hosts.py --check` compared configuration and never asked whether
  anything answered: `admin.monarch.innotel.us` matched its row field for field
  while forwarding to a gateway that had moved, and the name served 000. It now
  probes each row's upstream (TCP, `NPM_CHECK_TIMEOUT` default 3s) and reports a
  dead one as drift; a `docker:` row is skipped rather than failed, because that
  name only resolves on the NPM host, and `--no-reach` keeps an offline run
  offline. Separately, nothing could see that the *deployment itself* was stale:
  the media host's checkout sat 35 commits behind `origin/main` with those same
  changes in its tree as local edits, so every fix in this changelog was in the
  repository and not in the thing running at 06:00 — and the checks passed
  because the old checks were the ones running. `scripts/check-deployment-current.sh`
  asks the remote for its branch tip with `git ls-remote` (read-only: it writes no
  ref, so it cannot repair the condition it reports) and distinguishes behind,
  ahead, diverged and locally-edited, with the commit count when the object is
  present. `drift-check.sh` runs it, never heals it — pulling is a decision about
  which version runs — and `MONARCH_DEPLOY_CHECK=0` skips it for tests.
- **The guard's state is on the board, and dead board tiles are a finding.**
  `monarch-health` now mounts Jellyfin's branding store, its data directory and
  the drift check's state directory read-only and serves `GET /splash/health`:
  200 only while the fallback image carries the installed draw *and* the last
  drift-check verdict says the guard is installed, enabled and active, 503 with the
  reasons otherwise. The Homarr **Splash (live)** tile's status dot reads it over
  the compose network, so a broken guard is a red tile instead of a poster wall
  for whoever clicks the image; `drift-check.sh` writes that verdict
  (`splash-status`) after its two splash checks, and a missing verdict counts as
  unknown rather than healthy. Separately, `scripts/check-board-tiles.py` asks
  every tile on the board for an answer — 2xx/3xx, and 401/403 because a gated page
  is a working link — and names the ones that do not, which is what nothing in the
  estate did while the board was carrying `*.monarch.local` links.
- **The platform's status is a page, not only a dot.** `monarch-health` serves
  `/status`: the splash a client falls back to (with the last guard verdict) and
  the live-TV feeds the monitor marked down, grouped by cause and then by channel.
  It renders the same two facts as `/splash/health` and `/livetv/health`, which
  answer 503 when their section needs attention — what the dashboard's dots read.
  It is published at **`https://health.monarch.innotel.us/status`** — public and
  read-only by design, on the existing `*.monarch.innotel.us` wildcard — with the
  record added as `CNAME innotel.us` like every sibling, because the zone has no
  wildcard and a proxy host for a name that does not resolve is the dead tile this
  repo removes. That exposed a real defect: for a new row
  `npm-proxy-hosts.py` wrote an **A record of `NPM_FORWARD_HOST`**, the media
  host's LAN address, so publishing a public name would have meant
  `192.168.1.56` in a public zone. It writes a CNAME to the zone apex when the
  target is private now. `check-board-tiles.py` now also probes
  each app's `ping_url`, so a dot whose endpoint is down is a finding (a
  docker-internal name that cannot resolve from a shell is a note, because Homarr
  probes it from its own network). Triage of the live dial on 2026-10-30: 221 of
  1556 rows down — 33 × 404, 24 unresolvable, 24 non-HLS, 6 × 403, 4 × 502, plus
  singles — of which the lineup's own rule dropped 1 salvageable duplicate; the
  rest is upstream rot, not a defect here.
- **A dead live-TV feed is a red tile, and three dead tiles came off the board.**
  `monarch-health` also serves `GET /livetv/health`, read from the 30-minute
  monitor's own `livetv-monitor.json`: 200 only while no feed is marked down (a
  feed must fail twice in a row to count) and the last run is recent, so a timer
  that stopped is caught instead of looking like a healthy guide. The **IPTV (EPG)**
  tile's dot reads it. Capstone, Subscribe (Zeus) and Zeus PBX named hostnames the
  voice estate's edge does not serve (SNI unrecognised, measured 2026-10-30), so
  they moved to `DEAD`: the seed removed the tiles and their app rows, because a
  tile that can only fail is worse than none. `check-board-tiles.py` keeps a
  `KNOWN_DOWN` map for the window in between — a href re-added before its edge
  catches up is named with the reason rather than failing, and `--strict` makes it
  a finding again.
- **The splash has a 2560×1440 desktop render, the check judges the draw it finds,
  and the board shows the live image.** `--scale 4/3` renders and installs the
  same design at 2560×1440 (`monarch-splash-1440.png`, an exact 4/3 of the 1080p
  grid) for the web login on a desktop display, where 4K is four times the bytes
  the viewport can use and 1080p is soft on a HiDPI panel: measured on the media
  host, `/Branding/Splashscreen` serves 344,514 bytes at 4K and 205,078 at 1440,
  byte-identical to the installed asset either way. `--check` now reads the
  variant as well as the size out of the name `branding.xml` carries: a host
  deliberately running the cream draw was reported as "the branded splash is not
  installed" and now passes with the draw named, while
  `MONARCH_SPLASH_VARIANT=light` on `drift-check.sh` turns that into an assertion.
  The Homarr board gains a **Splash (live)** tile straight at
  `/Branding/Splashscreen`, so whether clients are being handed the crest or the
  post-scan collage — the visible half of both the splash and the guard — is
  readable without a shell on the media host.
- **The splash-collage guard is now checked, and the splash ships at two sizes.**
  Installing the 4K draw was never enough on its own: `SplashscreenPostScanTask`
  rewrites `{DataPath}/splashscreen.png` after every library scan, so the
  fallback image quietly reverted to a poster wall unless `monarch-splash-guard.path`
  was installed, enabled and active — three states that all look like success from
  outside. `scripts/check-splash-guard.sh` judges them (plus a guard watching a
  data directory that moved), `drift-check.sh` runs it beside the splash check,
  and a host with a generated collage and no working guard is now a finding
  instead of a silence. `jellyfin-splash.py --scale 1` renders and installs the
  same design at 1920×1080 under its own name for clients that cap splash size,
  with `--check` reading which name `branding.xml` carries so the deliberate
  small install is not reported as drift. `--apply --variant light` no longer
  installs the dark asset, and the collage guard restores from the *installed*
  splash rather than always the repo's 4K file, so both sizes stay consistent.
- **Live TV now repairs itself when a feed dies or a source changes.** A new
  `monarch-livetv-monitor.timer` runs `scripts/livetv-monitor.py` every 30
  minutes: it probes every stream in the Comcast dial in parallel, records the
  result in SQLite at `/var/lib/monarch/livetv-monitor.sqlite` (plus a small
  `livetv-monitor.json` for monitoring), and fingerprints the upstream playlist,
  `data/livetv-extra.m3u` and the lineup file. A feed has to fail **twice in a
  row** before it is called dead, and the first run is only a baseline, so one
  timeout cannot renumber the dial. When a feed is dead and another stream on
  the same guide channel is alive, the monitor rebuilds the dial with
  `livetv_lineup.py --health-db`; the dead row is dropped, the live one takes the
  primary number, and the paired SD/HD row is filled by the existing simulcast
  rule. A dropped feed stays on a watchlist and is probed again, so a recovered
  feed is re-added (and promoted back if the live sibling later dies); a channel
  whose every feed is down is left in place, and a changed source playlist or
  lineup triggers a rebuild even when every current stream is fine. `--deep` follows the first variant and segment
  for a stronger check; the default reads the manifest so a full pass fits the
  timer. The dial service also runs `refresh-livetv-guide.py` as an
  `ExecStartPost`, and the monitor runs it after a rebuild, so the XMLTV cache is
  cleared and Jellyfin re-reads the tuner and guide without a manual Refresh
  Guide click. That script now leaves the cache alone while a Refresh Guide task
  is already running and waits for that task instead, so the timer and the
  monitor cannot race over the same file. No extra container is needed: like the
  guide and dial jobs, this is a host systemd oneshot, because it reads `/opt/epg`
  and needs the host's Jellyfin URL and appdata path.
- **One screen for "is the stack drifted right now?".** The verdict, the heal
  clock and streak, and what the last standing-down alert carried are three files
  under `MONARCH_STATE_DIR`, and answering the question meant knowing all three -
  `drift-check.sh --status` prints the first verbatim, which is right for a script
  and wrong for a person. `scripts/drift-status.py` reads them together: one
  screen, or `--json` for a dashboard, exiting like a read-only check (`0` clean,
  `1` drift, `2` cannot judge). "Cannot judge" is its own answer rather than a
  quiet clean - no run has recorded a verdict against that state directory, or the
  newest one is older than `--stale-after` (default 13h: two ticks of the six-hour
  timer plus its jitter), because a verdict that old is a memory of the stack
  rather than a reading of it, and a stopped timer is itself the finding. It names
  the way out when the heal has stood down, and
  `scripts/tests/test_drift_status.py` pins the reading rules and the exit codes.
  (Homarr has no dynamic tile to hang this on - a tile is a link plus a ping - so
  the board still shows service up/down; `--json` is the half a tile would need.)

- **The drift verdict is in the file an operator already reads.** `drift-check`
  records its verdict in `drift-last` and nothing else looked at it unless you knew
  to ask, so `monarch-init` now folds that file into the `status.json` it writes
  under `drift` - `sudo cat /docker/appdata/init/status.json`, the file that already
  says what init did, also says whether the live stack is drifted (`verdict`, `at`,
  `issues`, `heal`, `heal_streak`, the findings) - and its SUMMARY log gains a
  `drift` line. init only *reads* the check's file: "init says everything is
  configured" and "the live stack is healthy" are different claims, and only the
  check probes the services. Parsing a verdict is forgiving by design (an
  unrecognised line, or a host whose timer has not run yet, is not fatal), which
  `scripts/tests/test_init_status_drift.py` pins.

- **A gateway key that stopped being accepted is now drift, not a mystery.**
  Nothing watched OmniRoute's own idea of its credentials: the gateway on the
  proxy host kept answering `:20128`, refused the work with a 401, and the symptom
  landed somewhere else entirely as *every model in the chain failed*. Set
  `DRIFT_GATEWAY_URL` in `.env` and `drift-check` reports each connection the
  gateway refused — **the authentication classes only** (401 or 403, in either
  shape the gateway reports a status, or by `lastErrorType`). A 429, a 402, a 404
  or a 503 is a quota, a balance or an upstream, all of which are true of a
  free-tier gateway most of the day, and a check that fired on those would be
  ignored within a week. A connection somebody switched **off** is not reported
  either: switching one off is the documented fix for a provider that is out of
  credit, and a fix that raises the alarm is worse than no check at all.
  `DRIFT_GATEWAY_TOKEN` exists for a gateway that also gates `/api/*` and is not
  needed here — the endpoint answers the same fields unauthenticated, checked both
  ways — so no credential is put on this host for it. Unlike the Dead-container
  case, **nothing in the heal touches a refused key**: re-keying is a person's
  work, so the finding repeats until somebody does it or switches the connection
  off. The classification is `scripts/gateway-provider-keys.py` (exit `0` clean,
  `1` refused, `2` unreadable — the `verify-ldap.py` convention) and it is covered
  by `scripts/tests/test_gateway_provider_keys.py`.

- **ClipBucket's catalogue now follows the library by itself — additions and
  deletions.** `clipbucket-library.py` owns the import but it is a command
  somebody has to remember, and it only ever asks one direction: *is every item
  on disk in the catalogue?* A row whose source is **gone** is never examined, so
  `--check` reported `in sync` while tube.innotel.us still listed a film Jellyfin
  had deleted — and on 2026-09-28 two films (`Runner`, `The Mongoose`) had been
  sitting in `/data/media` invisible for days for want of someone typing the
  command. `scripts/clipbucket-sync.py` closes both halves, and
  `systemd/monarch-clipbucket-sync.{service,timer}` runs it every two minutes
  (installed and enabled by `install-monarch.sh` alongside the other oneshots).
  It **deletes** a vanished item — its catalogue rows (plus the
  `cb_video_image`/`cb_video_thumb` thumbnails the import writes, and its
  `cb_collection_items` series membership), its thumbnail directory, and the media
  copy it made. That last part is why deletion rather than hiding is the default:
  the import **hardlinks** the source into the file volume, so removing the row
  and leaving the file would keep a deleted film's bytes on disk for as long as
  the volume lived. `--hide` is the reversible variant (`active='no'`, the switch
  the app's own browse query reads) for a library that is only temporarily
  absent.

  The row deletions are exhaustive and run inside one transaction, which is a
  correction rather than a flourish: the first version deleted `cb_video`, its
  images and its thumbs, and looked right, but `cb_videos_categories` also has a
  RESTRICT foreign key onto `cb_video.videoid`, so MySQL aborted the statement
  *after* `cb_video_image` had already gone — the item ended up half-deleted, its
  row still listed and its images gone. Every table keyed to `cb_video` is now
  covered, and a constraint the list does not know about rolls the deletion back
  to an item still whole, which is a state the next run can judge.

  Three guards keep it from doing damage or doing work: it refuses outright when
  the library is entirely empty (an unmounted `/data/media` looks exactly like
  "every film was deleted", and deleting is the one repair a re-run cannot undo);
  the expensive half
  (a full library walk plus one ffprobe per item) runs **only** when a fingerprint
  of every file's path, size and mtime actually changed, and a source written
  within `CLIPBUCKET_SYNC_SETTLE` seconds (180) is held back from the fingerprint
  so a half-copied film is never imported while an `*arr` app is still writing it.
  First run on this host found and hid one such stale row
  (`ghost-in-the-cell-2026-24a89923`) that no existing check could see.

- **The renewal is scheduled, and the restart is part of it.**
  `systemd/monarch-jellyfin-tls.{service,timer}` runs `jellyfin-tls.py --renew
  --restart` weekly (Mondays 04:17, randomised) and is installed and enabled by
  `install-monarch.sh` alongside the drift-check and Live TV timers, so a
  certificate that went stale is repaired without anyone having to notice.
  Jellyfin reads `network.xml` and the certificate only at startup, which is why
  `--restart` exists at all and why the timer carries it. `--renew` is a no-op —
  it installs nothing and restarts nothing — when the edge holds the material the
  listener is already serving, and only a positive "the listener is serving this"
  skips: an unreachable listener leaves the question open and the install happens.
  A restart docker refuses exits 1 rather than reporting a successful install
  that changed nothing, because `--check` compares the listener against the
  `.pem` on disk and an un-restarted app is exactly that mismatch.

- **The certificate Jellyfin serves renews itself from the edge.** Cerulean
  renews `media.innotel.us` on its timer and pushes the result to NPM and
  nowhere else, so a renewal left the listener serving the material from the day
  it was installed: the drift check reported it, but the repair was a manual
  fetch, copy and `--apply`. `scripts/jellyfin-tls.py --renew` closes that. It
  reads the certificate covering the name back from the edge — an exact match
  before a covering wildcard, newest expiry first — using the `NPM_BASE_URL` /
  `NPM_ADMIN_EMAIL` / `NPM_ADMIN_PASSWORD` this stack already drives the remote
  NPM with, writes it beside the bundle as the `.pem` the check compares against,
  and installs it. It reads the repo's `.env` itself, and reports instead of
  installing nothing when the edge holds no certificate for the name.

- **ClipBucket's library check now asks the site, not just the filesystem.**
  `scripts/clipbucket-library.py --serve-check` fetches every catalogue item's
  watch page, takes the `<source>` URLs the page emits, and requires a file
  behind each one that the web server will actually return bytes from. The
  existing `--check` judges this repo's *model* of the app — the name
  `get_video_files()` builds from a row — and every check in that model can pass
  while the site plays nothing, which is exactly how the first import's
  `<name>-<hash>.mp4` rows looked complete and had no playable source at all.
  Byte-serving is the half `ls` cannot see: a file the container user cannot
  read is listed fine and answered 403. `drift-check` runs it after the
  catalogue check, and it needs no `ffmpeg` on the host, so a media host is
  judged on what it serves rather than refused for lacking an encoder.

### Changed

- **The login and TV splash is a new 4K design, and it is the same artwork Jellyfin
  generates over.** `scripts/jellyfin-splash.py` now lays the splash out as a
  primitive list and draws it twice: Pillow writes `assets/monarch-splash.png` at
  3840×2160 (and the cream `-light` variant), an SVG backend writes
  `assets/monarch-splash.svg` from the same list, so the design of record and
  the installed pixels cannot disagree. The art is *Celestial Cinema* — seeded
  star field, film-strip perforations, a twelve-blade aperture iris around a
  golden play mark, a 72-tick bezel and 48-ray crown, two orbit paths, mirrored
  equaliser wings — replacing the flat 1080p monogram. It is still a flat
  drawing (hundreds of KB, not the collage's four megabytes), and it is installed
  to both `SplashscreenLocation` and the `splashscreen.png` file
  `SplashscreenPostScanTask` regenerates, so the web login screen and the TV
  clients (which ask the same endpoint) get it. The collage file does get rebuilt
  by the next scan (measured, not assumed), so `monarch-splash-guard.path` watches
  it and `scripts/restore-splash-collage.sh` puts the design back when — and only
  when — the bytes differ.

- **The deployment is the *arr stack again; `core` is what is parked.** The merge
  was taken back on 2026-10-30: the twenty services that were behind
  `profiles: ["retired"]` are in the default set again (Sonarr, Radarr, Lidarr,
  Whisparr, Bazarr, Jellyseerr, Requestrr, Sabnzbd, Homarr, ClipBucket, the
  landing page and their ten SSO gateways), and `core` and `core-sso` carry the
  profile instead, so `docker compose up -d` starts the old stack and Gizmo only
  comes up when asked. Nothing was destroyed and nothing needed restoring: every
  app had its appdata, its database and its gateway the whole time, and each one
  answered on its loopback port after `up -d` without a migration.

  The edge went back with them. `media.innotel.us` is Jellyfin's door again and
  `tv.innotel.us` is Sonarr's (Jellyfin had taken that name in the merge);
  `xxx`/`tube` are Whisparr/ClipBucket; the apex is the landing page; `app`,
  `req`, `bazarr`, `sabnzbd` and `requestrr` are proxies to their gateways again;
  and `radarr`/`sonarr`/`lidarr`/`whisparr`.monarch are 301s to the apex names,
  as they were. `scripts/npm-hosts.conf` and `scripts/check-proxy-ports.py` agree
  with the live NPM (`--check`: 12 proxy hosts match), and `verify-sso.py` passes
  end to end — every gated name is Authentik-only, both published names serve
  their app's own sign-in page, and no app port answers on the LAN.

  One edge lesson is recorded in docs/unified.md's rollback section because it
  looked like a broken config: five names answered with their old 301 to `media`
  while the NPM database already said they were proxy hosts — a host re-pointed
  during the merge keeps its *generated* nginx config until it is saved again,
  and an idempotent PUT of the same values is what makes the new config live.
  `drift-check`'s infra block lists the containers this deployment now runs
  (and no longer expects `monarch-core`); its per-app *arr checks are still the
  ones the merge removed, so the apps are covered there by presence/restart/image
  and by `verify-sso.py`.

- **A standing-down alert repeats only when it has something new to say.** The
  first one already said the heal had reconciled the stack N times in a row and
  this survived every one, so the same page a day later is a page nobody can act
  on differently. The findings each standing-down alert carried are kept in
  `MONARCH_STATE_DIR/drift-standdown-alert`, and when
  `DRIFT_STANDDOWN_ALERT_REPEAT_SEC` comes round the check compares them with
  what it finds now. A difference is what the repeat leads with (`what changed
  since:` then `new since then: …` / `no longer reported since then: …` - drift
  that shrank is a repair working on part of the stack, which is not the same as
  nothing happening), and no difference means no alert, with `no alert - the
  standing-down alert went out … ago and these are the findings it already
  carried` on stderr so a quiet timer is still distinguishable from a timer that
  found nothing. Nothing is silenced: the operator is paged again as soon as the
  situation they were paged about is not the situation any more, and
  `--reset-streak` re-arms the first alert regardless. A record that cannot be
  read is "not known", never "unchanged", so it alerts.

- **Jellyfin is pinned to the 12.2 build.** The image was pinned to 12.0.0 by
  digest; it now points at the verified 12.2 index digest
  (`sha256:048001357ab34f032f757c72aff22d7256f7ee96e63005ba451cc3265fc99797`),
  the build hotio's `release-12.2` tag resolves to (its own label reports
  `org.opencontainers.image.version=12.2`). The digest is the multi-arch index,
  so amd64 and arm64 hosts move together; set `JELLYFIN_IMAGE` to move off it
  deliberately instead of by surprise.

- **A heal that keeps failing stops trying.** Five attempts in a row (tunable:
  `DRIFT_HEAL_MAX_STREAK`) that do not clear the drift is not a plan, so the check
  now stands the heal down instead of reconciling the stack every tick forever:
  nothing is healed (`heal standing down - 5 attempt(s) in a row have not cleared
  this`), the alert says the repair it will not make again and names the one a
  person runs after looking (`sudo /opt/monarch/scripts/drift-check.sh
  --reset-streak`), and it repeats at most once per
  `DRIFT_STANDDOWN_ALERT_REPEAT_SEC` (default 86400s) so a stack already known to be
  in that state stops paging. The runs in between print why they stayed silent
  (`no alert - the heal stood down … ago and already said so`) on stderr, so a quiet
  timer is distinguishable from a timer that found nothing. `--reset-streak` keeps
  the heal clock - the rate limiter still needs it - and zeroes the count and the
  stand-down clock, which is the whole escape hatch. The verdict also gained
  `heal=` (`none`, `healed`, `recheck`, `suppressed`, `stood_down`), because "the
  stack is drifted" and "nothing was tried about it" are different answers.

- **The drift check keeps a scoreboard, and can be asked for it.** A timer's run
  was only readable in the journal, and its state was one number (when it last
  tried to heal), so both "is the stack drifted right now?" and "has anything been
  trying to fix this?" needed a shell on the host and a time window. Every
  completed run now records its verdict in `/docker/appdata/init/drift-last`
  (`verdict`, `at`, `host`, `manifest`, `issues`, `heal_streak` and one `finding=`
  line per finding) and `scripts/drift-check.sh --status` prints it, exiting like
  the check itself does (`0` clean, `1` drift, `2` nothing recorded yet).
  `/docker/appdata/init/drift-heal-last` now holds `<epoch> <count>` — the heal
  clock it always was, plus how many attempts in a row have **not** cleared the
  drift, incremented on an attempt and reset by a clean run — and the alert says
  it (`this has survived 3 heal attempt(s) in a row`, or `this is heal attempt 4
  in a row that has not cleared it` after a re-check). A file from before this
  reads as a streak of zero. The directory all of it lives in is
  `MONARCH_STATE_DIR` (default `/docker/appdata/init`, unset on a host) so the
  whole check can run against state that is not a host's own — which is what the
  new tests and the `drift-alerts` CI job do, and what "staged" now keys off: a
  run whose manifest is not the one under that directory neither alerts nor
  records a verdict. `scripts/tests/test_drift_check_alerts.py` covers both alert
  wordings, the streak and the recorded verdict offline (every probed port points
  at a closed one, so there is drift to find on any machine and no stack, boot or
  bot is involved); the CI job covers the same ground end to end.

- **qBittorrent is gone; Transmission is the downloader.** qBittorrent 5.2.x
  leaked memory (~10 GB/day, upstream qBittorrent/qBittorrent#24618) and
  OOM-restart-looped against the monarch cgroup until the container had to be
  replaced. The `qbittorrent` and `qbittorrent-sso` services are removed and
  `transmission` (behind `transmission-sso`) is the only torrent client. The
  per-app folders are unchanged: Servarr sends its category to Transmission as a
  subfolder of the download dir, which `monarch-seed` pins to `/data/torrents`,
  so `movies`/`tv`/`music`/`xxx` still land under `/data/torrents/<type>` and are
  the same path in every container. `monarch-init`'s `configure_qbittorrent` is
  now `configure_transmission` (RPC session, download dir, no local login),
  `scripts/arr-download-categories.py` reconciles each *arr's Transmission client
  instead of qBittorrent's category objects, and `scripts/drift-check.sh` asserts
  the download dir and the absent local login. The WebUI keeps **no login at all**
  (Transmission has no per-subnet bypass): it is published on loopback only and
  `transmission-sso` is the sole door, so Cerulean stays the only credential. The
  NPM host and the registered redirect URI move from `qbittorrent.<domain>` to
  `transmission.<domain>`; re-register the redirect in Authentik if the provider
  was provisioned before this change.

- **Seerr is on 3.5.0.** The `jellyseerr` container was recreated onto
  `ghcr.io/seerr-team/seerr:latest` at v3.5.0 (commit `e2f24cb`), up from
  v3.4.1 (`69f73a6`). 3.5.0 carries one breaking change — `GET
  /settings/{plex,jellyfin}/library` no longer accepts `sync`/`enable`, which
  moved to `POST …/library/sync` and `PUT …/library/{id}` — and nothing in this
  repo or `monarch-init` calls either, so no code changed with it. The Owner
  row-id rule `scripts/seerr-owner.py` depends on is unchanged in the image
  (`dist/routes/user/index.js` still refuses `id !== 1`), and `seerr-owner.py
  --check`, `seerr-login-methods.py --check`, `/api/v1/status`
  (`updateAvailable: false`) and `req.monarch.innotel.us` were all re-verified
  after the recreate.

### Fixed

- **A tile that was merely between answers was called dead.** The board probe
  asked each URL once with an 8 s timeout, and the run that flagged a healthy
  tile passed on the rerun - a false page, which is how a check stops being read.
  `check-board-tiles.py` now asks again (once by default; `--retries`,
  `--retry-delay`) when the failure could still be a blip: nothing answered, or
  the upstream answered 5xx, which is what a gateway mid-restart looks like. A
  tile that answers on the retry is reported as **flaky**, named on every run, so
  it is not silently smoothed away; a tile that fails both looks is still a FAIL
  and now says how often it was asked. A 4xx is a definitive answer and is never
  retried, so a real 404 still costs exactly one request, and `--retries 0` is the
  old single-look behaviour.
- **A TV was told to connect to an address only the docker bridge could
  reach.** `GET /System/Info/Public` carries a `LocalAddress`, and the native
  clients (Android TV, Roku, iOS) keep it and re-dial it — so a Fire TV that had
  been playing fine came back reporting **"unable to connect to server
  media.innotel.us"** about a server that was healthy, answering that very name
  over 443, and accepting `dhunter` on the first try. The field was
  auto-detected, which inside the container means
  `https://172.18.0.15:8920`: its own bridge address on an HTTPS port nothing
  publishes. `monarch-init` now sets `EnablePublishedServerUriByRequest` with a
  `0.0.0.0/0=https://media.innotel.us` catch-all, so a client that arrived over
  the public name is handed the public name back (verified through the edge:
  `"LocalAddress":"https://media.innotel.us"`). The same step prunes
  `KnownProxies`: an address in the compose pool belongs to whichever container
  holds it today, so every recreated gateway had added one and nothing removed
  it — seventeen entries on this host, sixteen of them naming containers that no
  longer existed. Names, CIDRs and addresses outside the pool are left alone;
  that prune is what keeps the list readable rather than a history of past
  gateways.
- **A tile probe that got a 4xx leaked its socket.** `check-board-tiles.py` caught
  `urllib.error.HTTPError` and read `.code` without closing it — but an
  `HTTPError` *is* the response, not only an exception, so one socket stayed open
  per gated or 4xx tile until the garbage collector ran. One suite run reported
  81 `ResourceWarning`s from it, and noise at that volume is what buries the next
  real one. The error is closed now, with a test that fails a probe whose error
  was never closed. The fixture had the same defect from the other side:
  `tearDown` called `shutdown()` (which stops the serve loop but leaves the
  listening socket bound) and never `server_close()`. Both are gone — the module
  runs clean under `python3 -W error::ResourceWarning -m unittest`.
- **`admin.monarch.innotel.us` names the gateway instead of addressing it.** The
  row forwarded to `127.0.0.1:4180`, on the belief that the oauth2-proxy gateway
  shares the NPM container's network namespace. Measured on the NPM host
  2026-10-30, it does not: `127.0.0.1:4180` inside `cerulean-npm` answers **000**,
  and the live row had been patched by hand to `172.31.42.10` — the gateway's
  address on its own `proxy_npm-gate` bridge — which answers **302** until Docker
  hands that address to something else, with no drift any check can see. The
  forward column now takes `docker:<name>` for a container on the NPM host's own
  network, because a bare name is indistinguishable from the compose services
  every other row uses and would be forwarded to `NPM_FORWARD_HOST` instead;
  `admin` names `cerulean-npm-sso`, which Docker's DNS resolves from inside nginx
  (**302**, measured) and which survives recreation. `--check` compares against
  that name, so the row cannot quietly drift back. Pinned by
  `scripts/tests/test_npm_forward_resolve.py`, including an assertion on the
  shipped row rather than a fixture. Repointing it also exposed a trap in the
  writer: `upsert_proxy_host`'s fallback field names were the pre-2.12
  `websockets_support`/`caching`, which this NPM rejects as additional
  properties, so a caller that did not pass the schema-derived names could not
  write a host at all.
- **The check that judges Jellyfin's local accounts now runs on the host.** The
  deployment's checkout was 35 commits behind `origin/main` with the same work
  uncommitted in its tree, so every fix on this branch — the login-methods check,
  the board-tile probe, the splash guard — was in the repository and not in the
  thing that runs at 06:00. Fast-forwarded to `origin/main` after verifying the
  uncommitted edits were byte-identical to what the branch carries (and taking a
  stash first, since `.env` is ignored and therefore untouched). `drift-check`
  on the host now judges all of it; the drift that exposed is the row above.
- **drift-check now judges Jellyfin's local accounts instead of skipping.** The
  check ran `jellyfin-login-methods.py --check` with whatever `.env` carries, and
  `.env` carries the *container* URL (`http://jellyfin:8096`), which does not
  resolve from the host: every run answered "Temporary failure in name
  resolution", exited 2, and was reported as a note — so the one posture that
  decides whether a user disabled in Authentik can still sign in with a password
  was never being judged. Measured on monarch 2026-10-30: given the published
  port, the checker answers in full — `admin` plus the two logins the deployment
  declares (`dhunter`, `cola`), with every other account LDAP- or OIDC-owned. (The
  first run there called `cola` a stray and exited 1. That was not a bypass: the
  deployed copy read `JELLYFIN_LOCAL_ACCOUNTS` from the environment only, so it
  never saw the `.env` that declares her — see the stale-deployment entry below.)
  The check passes `--url "${JELLYFIN_CHECK_URL:-http://127.0.0.1:8097}"` now, so
  that posture is judged rather than skipped.
- **The login screen's stylesheet no longer carries Gizmo's art.** Reverting to
  the *arr stack left `CustomCss` holding the fenced
  `/* gizmo-light-splash */` block from the Gizmo era, so a light-mode login
  painted Gizmo's splash over Monarch's (197,824 bytes of styling for a page that
  needs 6,158). `scripts/jellyfin-background.py --apply` rebuilds the stylesheet
  from `assets/monarch-background.svg`, which drops the fence, and the running
  server was reloaded with it: `/Branding/Css` now serves 6,158 bytes with no
  Gizmo reference, `LoginDisclaimer` and `SplashscreenLocation` untouched, and
  `--check --url` passes. The docstring claimed Jellyfin watches its config
  directory — measured, it does not: the file changed and `/Branding/Css` kept
  serving the old stylesheet until the same config was posted back through
  `POST /System/Configuration/branding` (the DTO carries `CustomCss`,
  `LoginDisclaimer` and `SplashscreenEnabled`, and left the recorded splash path
  alone), so the docs now say that instead of assuming a reload. `docs/unified.md`
  also stops describing a Gizmo splash and a `@media` light rule that are no
  longer installed.
- **drift-check watches the *arr apps, Jellyseerr and Bazarr again.** The merge
  removed those probes with the services, and the rollback brought the containers
  back without them — the check only proved they were running. `init` writes the
  `arr_apps`, `prowlarr.apps`, `jellyseerr` and `bazarr` invariants again, and
  every run now asserts what the apps are configured to be: each *arr answers its
  API with auth `external` (the SSO gate is the only login), carries the media
  root folder init created and the Transmission download client; Prowlarr has all
  four registered; Jellyseerr is initialized with Jellyfin sign-in on; Bazarr has
  no local login. A stopped or misconfigured app is reported as drift instead of
  reading as healthy because its container exists.

- **Live TV is a page, not a 502.** Opening it killed `core` and the browser got an
  upstream error instead of a guide. The dial's XMLTV is 77 MB on disk, and the
  viewer read it into a string and then into a full ElementTree, which took the
  service past its 512 MB limit; the kernel killed uvicorn mid-request, so
  oauth2-proxy reported 502. The guide is now streamed to a temporary file and
  parsed with `iterparse`, keeping only the programmes in the window being shown
  and clearing each element afterwards: measured on the live dial, a cold
  `/api/live/channels` peaked at 89 MB of a 512 MB limit (it previously took the
  process down) and an already-parsed one answers in 4 ms. A truncated download
  is a shorter guide rather than an outage, because the partial document is what
  was readable.

- **The Library's TV tab was empty and its rows were one flat list.** Two separate
  bugs on the same page. `kind=episode` was mapped to `series` in the API, a kind
  nothing has ever been stored as, so the tab asked for its own items and was
  told there are none; it filters on the stored kind now, and the tab shows the
  88 episodes it has. The listing itself was ordered only by when a file arrived,
  which says nothing about a record collection: `library.place` reads the layout
  the importer writes back out of the path - `music/<Artist>/<Album>/`,
  `tv/<Show>/Season NN/` - and the view draws an artist with their albums and
  songs, and a show with one poster and its episodes in season/episode order
  instead of repeating the series art on every card. A track row also dropped the
  artist, album and number the file name repeats, since the headings already say
  them. Cards without artwork keep their initials.

- **Films have posters.** The library directories hold no artwork; Jellyfin is
  the only thing here that has any, and nothing asked it. `core` now keeps a
  ten-minute index of what Jellyfin knows by file path (one request for the whole
  grid) and `/api/art/<id>` proxies the image for the item, its album or its
  series, so the key never reaches the browser and a poster is still one origin.
  23 of the 30 films, 88 of the 88 episodes and 130 of the 140 tracks resolve a
  picture on the live library; the rest render their initials rather than a hole.
  The seven films that resolve nothing are the `xxx/` library, which Jellyfin does
  not index, and Jellyfin's scan also had to be told about the newer imports -
  `POST /api/jellyfin/refresh` took its film count from 15 to 23.

- **Gizmo's API no longer tells a signed-in browser it is not signed in.** Every
  `/api/*` call answered `401 no authenticated session` while the page itself
  loaded, so the UI said *not signed in — reload and sign in again* to a user who
  was signed in. The session was fine; the two sides of the identity contract
  named different headers. The gateway is configured with
  `OAUTH2_PROXY_PASS_USER_HEADERS`, which puts `X-Forwarded-Email` on the request
  it hands upstream, while `X-Auth-Request-Email` — the name `core` was asking
  for — is what `--set-xauthrequest` sets on the *response* to the browser, for
  nginx `auth_request` deployments, and never reaches a reverse-proxied upstream.
  `core` now reads `X-Forwarded-Email` (`CORE_AUTH_HEADER`, and the code default),
  and the same header is named in `deploy/monarch-core.compose.yml`, where the
  gateway had been passing `--set-xauthrequest` and nothing else. Nothing compared
  the two before, so `scripts/tests/test_core_gateway_header.py` now joins them:
  for each compose file, the header core reads has to be one the gateway actually
  puts on the upstream request, and the code default has to be that name. Verified
  through a real authorization-code flow: `/api/stats` and `/api/library` answer
  200 to a signed-in session, which the same probe caught at 401 before the fix.

- **The scheduler's import pass between searches ran again.** `_run` handed
  `import_completed` a connection where it expects a downloader, and the function
  opens its own session, so every pass between search ticks raised `TypeError`,
  which the loop logged and swallowed: a finished torrent was only ever linked on
  the next search tick. The call now passes the client like `tick()` does, and
  `test_acquisition.py` drives the loop's other branch with a fake importer so the
  shape cannot go back.

- **A 5xx from Telegram no longer drops the alert.** The send was one `curl`: a
  gateway timeout or a `502` from `api.telegram.org` returned non-zero, the
  caller's `|| true` swallowed it, and the one message that said the stack was
  broken was the thing lost. The alert path now reads the HTTP status and tries
  once more when it is a `5xx` or no answer at all (`000`), after
  `DRIFT_TELEGRAM_RETRY_SEC` (default 2s); a `4xx` is an answer and a `429`
  already means “you are asking too often”, so neither is repeated, and a send
  that still fails says so on stderr rather than leaving a quiet timer looking
  like a timer that found nothing. Three cases — transient, refused, still down —
  are pinned in `test_drift_check_alerts.py` with a `curl` shim first on `PATH`,
  so the retry is exercised without a bot and without a request leaving the host.

- **Jellyfin Live TV now actually uses the Comcast dial, and channel 42 is back.**
  The dial existed in `/opt/epg`, but `monarch-init` still added the raw
  iptv-org tuner and `guide.xml`, so Jellyfin imported both and showed every
  channel twice. Worse, the dial gave a network's SD and HD rows the same
  `tvg-id` (`CNN.us@SD` on 42 *and* 842); Jellyfin keeps one channel per id
  (jellyfin/jellyfin#6527), kept the later row, and channel 42 was absent —
  “CNN is missing” was a dedupe, not a dead stream. Every dial row now gets a
  unique id (`CNN.us@SD.42`, `CNN.us@SD.842`) and unique playback URL (a
  second row for the same feed gets `?monarch=<number>`, which the origin
  ignores), and the guide duplicates its own programmes under each id, so
  42/842 and 35/835 both list and both show “what's on”. `monarch-init` builds
  the playlist on a host whose `/opt/epg` is empty, points Jellyfin at the
  Comcast files, and removes the
  raw tuner/provider on an existing install. Both USA Network streams iptv-org
  published stopped answering in October 2026, so `data/livetv-extra.m3u` is
  read first and supplies the working Latin American feed on 35/835; the
  upstream entries become sub-feeds beside it. `--m3u` may be repeated to merge
  another source, and the dial now preserves `http-user-agent`/`http-referrer`
  attributes that a source may need in order to answer at all.
  `refresh-livetv-guide.py` also clears Jellyfin's downloaded XMLTV cache before
  it starts the task: Jellyfin reuses that file, so the documented regenerate →
  refresh step was re-parsing the previous guide.
- **A Cerulean identity can sign in again: the LDAP outpost was talking to
  Authentik on the wrong host.** The bind flow is two requests (the
  identification challenge, then the DN and password), and Authentik ties them
  together with an `authentik_session` cookie scoped to `.innotel.us`. The
  outpost's `AUTHENTIK_HOST` was the LAN address, and a cookie for that domain is
  never sent to `192.168.1.71`, so the flow restarted between the two requests and
  looped until the outpost logged `exceeded stage recursion depth`; every bind
  returned LDAP `49`, which reads exactly like a drifted bind password. Jellyfin
  turned that into HTTP `500` on the login form for the right password and the
  wrong one alike. `authentik-ldap` now reaches Authentik as
  `auth.cerulean.innotel.us`, pinned to the LAN address with an `extra_hosts`
  entry, and the three keys that decide it are in `.env` and both sample files.
  `verify-ldap.py` reads the cookie domain from the server before it binds and
  reports the mismatch as its own exit `4` instead of a credential, and
  `scripts/ldap-outpost-host.py` is the check and the repair (`--fix` rewrites
  `.env` from a backup, recreates the outpost, and re-runs the bind).
  `drift-check --heal` runs that repair for an exit `4` or a `49` whose outpost log
  carries the recursion line, so the failure that used to need a person clears on
  the next tick.
- **The LDAP outpost tracks the Authentik server at `2026.8.4`.** Cerulean's
  shared Authentik moved to `2026.8.4`, and `authentik-ldap` is a client of that
  server, so it has to sit on the same version line: `ghcr.io/goauthentik/ldap`
  moves from `2026.8.3` to `2026.8.4` in both files that carry it
  (`docker-compose.yml` and the `ips` platform manifest). The server had been
  reporting `outpost_outdated: true` while the two disagreed.
- **Nothing listening on Jellyfin is its own situation, and it is waited for.**
  The `503` grace covers a server that is already listening and still starting; a
  *recreate* is not that. Watchtower pulled a new Jellyfin image and recreated the
  container on monarch at `22:16:54` on 2026-10-07, the port refused connections
  for about nine minutes, and the check that landed at `22:19:31` read `000`,
  waited its 60s, still read `000`, and reported the libraries unreadable - a page
  about an image update. A run that reads `000` now asks Docker when the `jellyfin`
  container was started: younger than `DRIFT_JELLYFIN_BOOT_SEC` (default 900s,
  inside the unit's `TimeoutStartSec=1800s`) is a boot in progress, so the run
  waits the rest of it out and says so; older than that, or a host where Docker
  cannot answer at all (the tests, a CI runner), is judged exactly as before. The
  finding says which of the two it was - `it is still starting Ns after the
  container came up`, or `the container has been up Ns without answering, so this
  is a stopped or wedged server rather than a boot in progress`. And the refused
  connection used to leave the redirect into the body reader pointing at a file
  curl never created, so bash printed `drift-check.sh: line 664:
  /tmp/drift-libs.…: No such file or directory` underneath a finding that already
  said what was wrong; the body file is created empty now.

- **`ffprobe` gets no `-nostdin`: the flag itself was the breakage.** The previous
  entry added `-nostdin` to `clipbucket-library.py`'s `probe()` as a second belt
  beside `stdin=DEVNULL`, and on this deployment it is a landmine: ffprobe
  6.1.1-3ubuntu5 reads it as an option that *wants a value* and takes the next
  argument, so `ffprobe -nostdin -v error …` fails with `Failed to set value '-v'
  for option 'nostdin': Option not found` and exits 1 for **every** file (measured
  on monarch 2026-10-07 against a 12.7 GB film that probes fine without the flag).
  `monarch-clipbucket-sync.service` had been failing twice a minute since the flag
  was deployed - 115 failed runs, the whole catalogue stuck behind the first file
  - while the box where the suite runs has no ffprobe at all, so nothing local
  could see it. `stdin=DEVNULL` is the fix that actually closes the consumer and
  the only one that is portable; the flag is gone, and the test that asserted its
  presence now runs the real ffprobe where it exists and asserts the flag is not
  there where it does not.

- **`docker compose run` no longer forwards the caller's stdin.** The heal's
  fresh-stack branch (`docker compose … run --rm monarch-init`) and
  `fresh-install-check.sh`'s init run attach the caller's stdin and stream it into
  the container - measured on monarch 2026-10-07 with 5000 lines on stdin: all
  23893 bytes consumed, and `-T` does not stop it (23893 either way), while
  `docker run` without `-i` and `docker compose up -d` consume none. monarch-init
  reads no stdin today, but the caller of a heal is often a script on stdin
  (`ssh host 'bash -s' <<EOF` is how this deployment is driven), and then every
  line after that call is gone - the same silent truncation as `docker exec -i`.
  Both calls now redirect stdin, and `scripts/mesh.sh`'s `ssh_do` passes `-n` for
  the same reason (`ssh host cat` consumed a 1092-byte stdin file in full;
  `ssh -n host cat` consumed none).

- **The search for the remaining stdin consumer is closed, and the rule is a
  test.** A PATH shim that logs the position of the caller's own stdin around
  every child ran the whole check on the live host on 2026-10-07 - 18068 children
  spawned by `drift-check.sh`, one fd 0 that moved: the check's own
  `python3 -c … < /tmp/drift-libs.$$` reading the 53-byte body it had just
  redirected (`docker exec -i` was the consumer the 2026-10-06 hunt found, and it
  is fixed). Nothing else in the run touches the caller's stream.
  `scripts/tests/test_stdin_hygiene.py` keeps it that way: every spawn of a tool
  that reads stdin (`ffprobe`, `ffmpeg`, `ssh`, `mysql`, `nsupdate`, `docker` with
  `-i` or a `compose run`) has to pass `stdin=` or `input=`, a shell `docker`
  invocation that attaches stdin has to redirect it, and `ssh` has to be `ssh -n`
  - with planted-violation tests of its own, so a green run cannot just mean the
  checker matches nothing.

- **`docker exec -i` no longer drains the caller's stdin.** This is the consumer
  the previous note was looking for: `clipbucket-install.py` invokes
  `docker exec -i` for every in-container read, and `-i` attaches the *host's*
  stdin and streams it into the container, so `read_app_file()` - the first thing
  the check does that touches ClipBucket - consumed whatever the caller had on
  stdin. Measured on monarch 2026-10-06 under a PATH shim that logs whichever
  child advances the script's own file offset: `docker exec -i clipbucket cat
  /srv/http/clipbucket/upload/includes/config.php`, and the caller's script ended
  there. A call with nothing to send now gets `stdin=DEVNULL`; the two that carry
  their own input (a file write, a mysql statement) still pass it. Pinned by
  tests in `test_clipbucket_install.py`.

- **The library check no longer eats its caller's stdin.** `ffmpeg` — and so
  `ffprobe` — reads its own stdin for interactive keys (`q` to quit), so a child
  that inherits the caller's stdin consumes it. That is invisible until the
  caller's stdin is something it needs, which is exactly the case for a host
  check started from a script on stdin (`ssh host 'bash -s' <<EOF`): the caller's
  script silently ends at that call, and it reads as a hang rather than as a
  short read. `scripts/clipbucket-library.py` now passes `-nostdin` and
  `stdin=DEVNULL` at the `ffprobe` spawn and `stdin=DEVNULL` for every other child
  (`run()` covers the docker, mysql and ffmpeg calls), so nothing in it reads a
  stream it does not own. Both spawn points are pinned by tests. (Measured on
  monarch 2026-10-06: the check run over ssh does lose those lines. The other
  consumer that run still had was `docker exec -i`, found and fixed the next day -
  and the shim run that closed the search for any others is in the entries above.
  The `-nostdin` half of this fix turned out to be a landmine and was removed: see
  **`ffprobe` gets no `-nostdin`**.)

- **The drift alert says which failure it is.** A repair that did not take and a
  run that only looked both arrived as the same nine words, `⚠️ Monarch drift check
  failed on <host>`, and they were told apart by remembering that the timer runs
  with `--heal`. The re-check the heal executes is now marked, so the surviving
  failure reads **AFTER A HEAL** and opens with *a heal reconciled the stack and
  re-ran monarch-init, and this re-check still finds drift — the repair did not
  take, so this one needs a person*, while a read-only run says *nothing was
  repaired* and names `--heal` as the repair. The send is replaceable too
  (`DRIFT_TELEGRAM_CMD`, the same seam as `MONARCH_LDAP_PROBE`), which is how the
  new `drift-alerts` CI job asserts both rules — and the staged-run rule beside
  them — without a request leaving the runner. That job needs no stack (absent
  services are findings, which is what the alert reacts to), so it runs with the
  rest of CI.

- **A staged drift run can no longer page.** `MONARCH_INVARIANTS=<path>` is how
  CI and an operator rehearse the check against a manifest other than this host's
  own, and its findings are the thing being looked at rather than an alarm — but
  the run still notified, so the runs that verified this check's own failure paths
  pushed a fabricated library name and a port nothing listens on to an operator's
  phone. A run whose manifest is not this host's now reports every `DRIFT-FAIL`
  line and exits non-zero exactly as before, and withholds only the Telegram
  alert (saying so in its output). Blanketing `TELEGRAM_*` in the shell is not the
  answer: `drift-check` re-sources `.env` itself, so the values come back. The
  guard is pinned in CI beside the other drift-check posture assertions, and
  `.github/workflows/ci.yml` gained a step that keeps both plugin config writers
  on `apply_plugin_config()` — a bare byte comparison reads as changed on every
  run, which is how `monarch-init` came to restart Jellyfin every run.

- **A heal no longer reports the Jellyfin it just restarted as drifted.**
  `drift-check --heal` reconciled the stack, re-ran `monarch-init`, and re-verified
  immediately — but init restarts Jellyfin through its own `POST /System/Restart`,
  which is asynchronous: the old process answers for a few seconds and the new one
  then boots for ~40s, its setup server listening first and replying `503` the
  whole time. The re-check was therefore the first reader of a Jellyfin that had
  not finished starting, and it reported two findings about a credential nothing
  was wrong with: `jellyfin: libraries missing: 'Movies' 'TV Shows' 'Music'
  'Other' (have: '')` and `jellyfin: an app's stored API key no longer
  authenticates`, both gone by the next tick. Two changes, at the two layers that
  were each telling half the truth. The heal **waits for the stack it restarted**
  before judging it — it polls one authenticated call (`GET /Users`, which only
  the wired server can answer, so the boot-time setup server cannot satisfy it)
  until it returns 200, up to `DRIFT_READY_TIMEOUT_SEC` (default 300s), and says
  so if that elapses (`DRIFT_READY_WAIT=0` skips it). And the probes **stop
  conflating "did not answer" with "the answer is wrong"**: the library check
  reads the status code and reports a non-200 as *the server is not serving, so
  its libraries could not be read* rather than as missing libraries, and
  `jellyfin-admin-password.py --check-apps` now fails only on a verdict —
  `401`/`403` is a rejected key, while `0` or a 5xx is reported as unverified,
  because a key cannot be rejected by a server that never read it (the module
  already treated an unreadable key that way; a server that would not answer was
  the case it missed). The `--check-apps` verdicts are pinned by
  `scripts/tests/test_jellyfin_admin_password.py`.

- **`monarch-init` no longer calls a restart it cannot see "done".** The wait
  that followed `POST /System/Restart` accepted any non-zero status as up, so it
  was satisfied by the *outgoing* process — the call answers while the server it
  is replacing is still serving — and init finished wiring a Jellyfin that went
  down moments later and spent ~40s booting. That is the half of the 2026-10-05
  00:04 heal the drift-check gate above was papering over. A restart is now two
  observations: `wait_for_jellyfin_restart()` waits for the old process to stop
  answering (bounded by a grace, so a `/System/Restart` that turns out to be a
  no-op does not hang) and then for a server that can answer an *authenticated*
  call (`GET /Users`) to start. The public `/System/Info/Public` is not enough to
  ask with — this build's setup host binds the port first and answers it — and a
  stale key answers `401` there, which is the wired server answering, so the wait
  never judges a credential it has not been asked about yet. Pinned by
  `scripts/tests/test_init_jellyfin_restart_wait.py`.

- **`monarch-init` restarted Jellyfin on every single run, for nothing.** It
  writes the LDAP-Auth plugin config and restarts Jellyfin only when a value it
  manages has moved — the plugin reads that config at startup, so a rotated bind
  token has to be noticed — but it decided that by comparing the file whole. That
  file is shared: the plugin owns `<LdapUsers>`, the Jellyfin accounts it has
  linked to LDAP identities, and rewrites the file in its own shape (including an
  `encoding="utf-8"` XML declaration) as soon as it has linked one. The comparison
  was therefore true on **every** run and init restarted Jellyfin — ~40s of
  downtime, and the 503 window this changelog's other Jellyfin entries are about —
  whether or not anything had changed. Measured on monarch 2026-10-06: every
  managed value byte-identical, and the run restarted Jellyfin anyway. It now
  compares the values it manages (`plugin_config_changed()`) rather than the bytes,
  and carries the plugin's `<LdapUsers>` across when it does rewrite — so those
  links are no longer dropped, and the file converges instead of alternating.
  Both configs are now rendered, compared, and *then* written: the write itself was
  unconditional, so a no-op run still handed the plugin a file in init's shape for
  it to rewrite. The same read-render-compare-apply shape covers the OIDC config
too, and its
  comparison is deep — the client secret lives at
  `/Providers/OidcProviderConfig/ClientSecret`, so a shallow map would have
  stopped noticing a rotation while still looking correct. `apply_plugin_config()`
  is what both call: it writes **only** when the managed values moved, so a no-op
  run no longer hands a plugin a file of init's shape to rewrite, or restarts
  Jellyfin for the write. Pinned by
  `scripts/tests/test_init_plugin_config_idempotence.py`.

- **A six-hourly run that lands inside a Jellyfin restart no longer pages.**
  Something other than the heal can restart Jellyfin — its own dashboard, a
  plugin install — and this build answers `503` from its setup host for the whole
  ~40s boot. The library probe now waits `DRIFT_JELLYFIN_GRACE_SEC` (default 60s,
  one boot; `0` judges the first read) for the server to come back before calling
  it drift, and a run that still cannot read the libraries says the server is not
  serving rather than that the libraries are gone.

- **ClipBucket can no longer start with a blank MariaDB password.** The password
  left the compose file on 2026-09-19 and became `CLIPBUCKET_DB_PASSWORD`, but an
  `.env` written before that day has no such variable — so the runtime was handed
  `MYSQL_PASSWORD=""`. `clipbucket/entrypoint.sh` uses that value only when there
  is no database yet, so it bit on a fresh volume (a new host, or a dropped one) by
  creating the `clipbucket` user with an empty password. That works, which is
  exactly why nothing reported it: `docker compose config` warned and no run
  failed. The compose now refuses the stack instead of guessing
  (`${CLIPBUCKET_DB_PASSWORD:?set … in .env}`, the shape NPM and Capstone already
  use), and `.env.example` plus `docs/operations.md` record what the value has to
  be on a host whose `clipbucket_db` volume already exists — the value it was
  initialized with, because a different one fails at the installer.

- **ClipBucket's install is a command, not a browser wizard.** The app ships a
  nine-step installer behind `upload/cb_install/`, and a deployment has no browser
  in it — so a host whose volume never got the wizard sat serving the installer,
  which looks the same as an installed site with no content. `scripts/
  clipbucket-install.py` replays the wizard's own steps (the 17 SQL files in
  `ajax.php`'s order, the version row, `includes/config.php` from its template,
  the admin account, the site settings, the lock), `--check` reports the state for
  `drift-check`, and `--apply` is idempotent. Two of those steps are load-bearing
  and were found by breaking on them: without the **version row** every
  *logged-in* page returns HTTP 500 from inside `User->get()` (anonymous pages are
  fine, which is why it reads like a session bug), and without removing
  `files/temp/install.me` the browser installer stays reachable over the finished
  site.

- **"ClipBucket is migrated" now says which half.** The migration record claimed
  the import brought "80 database tables, 2 users, 0 video rows". Measured on
  2026-09-22, the `clipbucket/` directory in the `monarch_clipbucket_db` volume
  holds one entry (`db.opt`) — no tables — while the files volume holds the freshly
  cloned application source, so the container serves its **installer**. The record
  now states the measured state and both recovery paths, and the route table beside
  it carries the `.56` targets and today's caller-visible statuses rather than the
  pre-move `.46` ones. Content is a separate question and this release does not
  answer it: `.72` — the documented rollback source — answers on no port as of
  2026-09-22, so the videos are either in a dump taken before that or not at all.

- **The LDAP outpost image tracks the Authentik server version, and drifting
  apart is now a drift finding.** `authentik-ldap` is a *client* of the Cerulean
  Authentik and has to sit on the server's version line; the compose comment has
  said "bump both together" since the outpost was added, but a comment is not a
  check. On 2026-09-19 the deployment ran `ldap:2026.8.2` against a `2026.8.3`
  server — the server reported `outpost_outdated: true` and nothing noticed. The
  image is now `2026.8.3` in both files that carry it (`docker-compose.yml` and
  the `ips` platform manifest), and `drift-check` compares the running
  container's tag against the server's advertised `version_current`, failing
  with the repair named. The server's own `outpost_outdated` flag is used only
  as corroboration, never as the trigger: this is the estate's *shared*
  Authentik, so that flag goes true when any outpost anywhere lags.
  `docs/operations.md` gains the bump procedure.

- **A dead LDAP outpost is a drift finding, not a note.** `drift-check` treated
  "nothing answered" as a note so a slow bind would not be mistaken for a drifted
  credential — measured cost on 2026-09-18: the outpost ran 45 minutes with its
  API token rejected (`403 Forbidden (Token invalid/expired)`, `/ldap
  healthcheck` failing 541 times, port 3389 never opened), every Cerulean identity
  got HTTP 500 from Jellyfin's login form, and the run still reported *all
  live-stack invariants OK*. An outpost that is up, past its start period
  (`DRIFT_LDAP_GRACE_SEC`, 90s) and still not serving now fails the run and names
  the repair — `docker compose up -d --force-recreate authentik-ldap`, because
  init pins the token but a process already running against the old one keeps
  failing. `authentik-ldap` is also probed for restarts and stale images now.

### Added

- **Seerr's Owner can belong to the account people actually sign in as.**
  Seerr decides its Owner by row id (`user.id === 1` in
  `server/routes/user/index.ts`: only row 1 may grant admin, and only row 1 may
  modify row 1), so an install whose first account was the break-glass Jellyfin
  admin had an Owner nobody uses — and `main.localLogin: false` makes that
  account unreachable when the gateway is the only way in. `scripts/seerr-owner.py`
  hands it over by **swapping** the two accounts (identity, permissions, every
  foreign key onto `user.id`, and the live sessions), so the displaced admin keeps
  its row, its data and its admin bit.  The account is named once in the invariants manifest (`jellyseerr.owner`,
  `MONARCH_SEERR_OWNER`) and `drift-check` now fails
  when Seerr is owned by somebody else.

- **ClipBucket's catalogue is the media library, and `tube.innotel.us` now has
  something in it.** A finished install is an *empty* site — measured
  2026-09-22, `cb_video` held 0 rows against a `files/videos/` holding only the
  app's own `example.mp4` — so the site answered correctly and showed nothing,
  which is the same thing a broken import looks like. `scripts/clipbucket-library.py`
  imports `/data/media` (what Jellyfin serves: movies and TV) into ClipBucket's
  catalogue and is idempotent, read-only against the library, and reportable:

  ```bash
  python3 scripts/clipbucket-library.py --check   # 0 in sync, 1 behind, 2 cannot tell
  python3 scripts/clipbucket-library.py --apply
  ```

  Three things have to be true for a video to be visible and each fails
  invisibly on its own, so one tool owns all three: a `cb_video` row in the
  state the browse query requires (filed under **Movies** or **TV Shows**, the
  show name as a tag), a playable file under the name the app itself *builds*
  (`files/videos/imported/<file_name>-<quality>.mp4` with `video_files` set —
  found by breaking on it: a bare `<file_name>.mp4` is read by
  `update_video_files()` as a resolution, so the player then requests a second
  file that was never written), and the five `num_thumbs` thumbnails at the five
  `VideoThumbs` resolutions with their `cb_video_image`/`cb_video_thumb` rows,
  since a row without them renders a broken card. An item's identity is its
  **path**, so a re-run converges rather than duplicating and a title edit in the
  admin area is not undone.

  Nothing is re-encoded, ever. Measured across the library (2 H.264/AAC MP4, 8
  H.264 in MKV, 5 HEVC): an already-web-playable MP4 is **hardlinked** (the
  media root and the docker volume share a filesystem, so it costs nothing), an
  MKV is remuxed with `-c:v copy` and audio to stereo AAC, and HEVC is remuxed
  the same way — playable where the client decodes HEVC and not in Firefox. Both
  `--check` and `--apply` name how many items carry HEVC, so it is a recorded
  number rather than a surprise. The copy's video codec is checked against the
  source's, which is what makes "a stream copy" an invariant: a copy an earlier
  version transcoded reads as drift and is rebuilt in seconds.
  `drift-check` runs the check (only once the install is finished, since every
  finding after that is a consequence of it), and the library IS the list: what
  should not be on the site belongs out of `/data/media`, not on a second
  exclusion list that would drift from it.

### Fixed

- **Prowlarr's app tests pass, and its indexers now reach all four \*arrs.**
  Every app connection test answered `ProwlarrUrl: Prowlarr URL is invalid,
  <app> cannot connect to Prowlarr`, and Sonarr, Radarr, Lidarr and Whisparr
  each showed an empty indexer list - while the Apps page showed all four
  registered. The cause is a Host-header guard, not a URL: an \*arr answers HTTP
  400 to any name it was not told about, and the allowlist named only the edge
  domain, so Prowlarr calling `http://sonarr:8989` (and Sonarr calling back at
  `http://prowlarr:9696`) was refused *before authentication ran*. The list is
  now `init/arr-allowlist.txt`, read by BOTH `monarch-init` (which writes it into
  all five apps) and `scripts/arr-allowed-hosts.py`, which applies it from the
  host and **restarts what it changed** - the setting is only read at startup,
  which is why "applied" on its own had left the apps still refusing. Verified
  live: all four app tests return 200.
- **The two indexers Prowlarr had were both Cloudflare-blocked and neither
  carried the `cloudflare` tag**, so FlareSolverr was configured and unused and
  every search came back empty from an indexer the UI showed as enabled. Both
  are tagged now (Prowlarr's own test passes through the proxy), and the stack
  has 72 indexers instead of 2 - Sonarr 22, Radarr 12, Lidarr 13, Whisparr 6
  after a sync, the counts differing by category as they should.
- **The Homarr dashboard was a pile of appended tiles with dead links in it.**
  Twelve tiles 000'd (no DNS record at all): the retired services
  (`profiles: ["legacy"]`) still carried `*.monarch.local` links, Requestrr's
  console pointed at a private LAN address, and Onyx, Oasis, Rizzaura and
  Transmission were tiles for names that were never created in NPM. `scripts/
  seed-homarr-board.py` is now a design rather than an appender: named sections
  (`Now`, `Playback`, `Media activity`, `Libraries`, `Indexers & downloads`,
  `Business`, `Platform`, `Infrastructure`), every tile placed at a designed x/y,
  anything the design does not name removed - including the app row, so a dead
  entry cannot linger in the picker - and every board in the database updated,
  not just the first. The live board went from 44 scattered tiles to 40 in eight
  sections with no duplicates and no orphans.
- **Downloads landed in the library, and every \*arr warned about it.** Sonarr,
  Radarr, Lidarr and Whisparr each reported "Download client qBittorrent places
  downloads in the root folder /data/media/<type>", and `lidarr`'s category in
  qBittorrent did exactly that - an unfinished album was written straight into
  the music library for Jellyfin to scan. Two settings were wrong at once:
  Servarr spells the download client's category after the media type
  (`tvCategory`/`movieCategory`/`musicCategory`) and **has no plain `category`
  field**, so the client was created with `category` set, no field matched, the
  value was dropped, and every app kept whatever name it had been given by hand
  (`tv-sonarr`, `radarr`, `lidarr`, `tv-whisparr`). The categories those names
  referred to had been created by hand too - pointing at `/data/media/<type>` -
  while the four the manifest names (`tv`/`movies`/`music`/`xxx`, saving into
  `/data/torrents/<type>`) sat unused. `monarch-init` now reconciles both halves
  (correcting a path, creating a missing category, removing names the manifest
  does not carry, and PUTing the app's corrected client), the categories derive
  from `MONARCH_APPS` so the name an app is told and the name that exists cannot
  be two strings, and the manifest carries the name -> path map so
  `scripts/arr-download-categories.py` can apply and verify the same thing on a
  live host - `drift-check` compares the **paths**, which nothing did before.
- **qBittorrent asked for its own password after Cerulean.** Arriving through
  `qbittorrent-sso` worked and then presented the app's own login form, so the
  identity that opened the stack was asked to sign in again with a credential
  it does not have. The WebUI is published on loopback only and the gateway is
  its only route, so `monarch-init` now tells qBittorrent to trust the subnet the
  gateway calls from (`bypass_auth_subnet_whitelist`) - discovered from the
  interface that shares that subnet, not a literal - and Cerulean is the only
  credential. `drift-check` asserts the whitelist is still in place, because
  an emptied one is silent: the app simply starts asking again.
- **An \*arr holding no indexers while Prowlarr holds dozens: the missing step
  was the sync, and nothing checked it.** Filling Prowlarr's list does not put
  anything into an app - Prowlarr only offers an indexer to each app during an
  application sync - so Prowlarr can be full, all four app tests green, and
  Sonarr, Radarr, Lidarr and Whisparr each holding none of it. That is the state
  that reads as "Prowlarr is not registering its indexers". `scripts/arr-sync.py`
  now performs the sync and *counts what arrived*: an app has received when it
  holds an indexer whose base URL is Prowlarr's own proxy path
  (`<prowlarrUrl>/<id>/`). Fewer than Prowlarr has is the supported state -
  Prowlarr deliberately will not sync an indexer that returns no results in that
  app's categories - so only "none received", and a failing app test, are
  findings. `scripts/drift-check.sh` fails on both, which nothing did before.
- **The `cloudflare` tag is what makes FlareSolverr do anything, and 15 of the
  indexers already in Prowlarr did not have it.** They were present, enabled, and
  blocked - the state that makes a search look empty rather than unconfigured -
  while the stack's own FlareSolverr was running and configured as an indexer
  proxy. `scripts/prowlarr-indexers.py --repair` is now a first-class step: it
  tags only the indexers a second attempt through the proxy fixes, so repairing
  fifteen does not mean re-testing six hundred definitions, and it refuses to run
  at all when Prowlarr holds no indexer proxy, because then the tag would be
  written, the indexer would still be blocked, and the run would report a repair
  that changed nothing. Verified live: 17 indexers tagged, and every one of them
  answers Prowlarr's own test through the proxy.
- **`prowlarr-indexers.py` re-tested every indexer it already held, and skipped
  one it did not.** The dedup compared the definition's *display name*
  (`BTdirectory`) against Prowlarr's stored `definitionName`, which for a
  Cardigann definition is its id (`btdirectory`) - so all 74 held indexers were
  re-offered, Prowlarr answered each with `Should be unique`, and the report
  called present indexers failed candidates while a definition whose label
  collided with another slipped through as "already there". Uniqueness is on the
  definition id, and that is what is compared now.
- **`--privacy public,semiPrivate` never matched a `semiPrivate` definition.**
  The classes on the command line were compared to the definitions' lowercased
  `privacy` value without normalising case, so the invocation this script's own
  usage block and `docs/operations.md` both show ran the narrower set without
  saying so: 64 definitions were never attempted. Live, the same flag now
  reports `152 definition(s) marked public, semiprivate; 74 already in Prowlarr,
  78 to try` instead of `88 ... 14 to try`.
- **A Cerulean identity can sign in again - in Jellyfin, and therefore in Seerr
  and on the TV clients.** Three unrelated faults had stacked up, and all three
  read as "Jellyfin is broken" from a login form that answers HTTP 500 for a
  correct password exactly as it does for a wrong one:

  1. **Two copies of the LDAP plugin** were installed (`LDAP-Auth` v23 and
     `LDAP Authentication_24.0.0.0` v24). Jellyfin loads both, the plugin's own
     configuration type is cast across two load contexts, and every
     authentication threw `InvalidCastException`. The older folder is retired
     (`.superseded-2026-09-18`) and `drift-check` now counts them.
  2. **The outpost's token was refused** - `403 Forbidden (Token invalid/expired)`
     - so `authentik-ldap` never started its LDAP listener and Jellyfin's bind
     failed with `Connection refused`. Regenerated, and pinned in both places.
  3. **The store held placeholder text.** `cerulean/data/monarch` had
     `ak-ldap-outpost-2026    # outpost API token (monarch stack)` - quotes,
     comment and all - for both `AUTHENTIK_LDAP_TOKEN` and
     `AUTHENTIK_LDAP_BIND_TOKEN`, migrated there from a `.env` whose lines
     carried inline comments, so `.env`, Vault, the bind user's password and
     Jellyfin's `LDAP-Auth.xml` all agreed on a value no token had ever been
     minted from. Both secrets are regenerated and written to all four places,
     and Jellyfin's plugin config is rewritten from the same template
     `monarch-init` uses.

  `scripts/drift-check.sh` now runs `scripts/verify-ldap.py` (written for exactly
  this failure and never wired to anything) as part of its sign-in posture.
- **`verify-ldap.py` no longer blames the credential for a late reply.** The
  outpost logs `took-ms: 3316` for a bind against the Cerulean Authentik while
  the script waited 3 seconds, so a working bind token was reported as
  "has drifted from the bind user's password" and the printed fix sent an
  operator to rotate a secret that was fine. The wait is 15s now, a completely
  silent attempt is retried once, the wait ends when the awaited message arrives
  (not on an idle timer, so a fast outpost is read in milliseconds), and the two
  cases report differently: **no reply is `exit 1` (unreachable)**, a result code
  is `exit 2` (the credential). `drift-check` treats the first as a note and
  still fails on the second.

### Added

- **`scripts/prowlarr-indexers.py`** - adds every Prowlarr definition marked
  `public` that passes Prowlarr's own test (retrying a Cloudflare failure
  through FlareSolverr and tagging the indexer when that is what made it work),
  repairs the ones already in the list the same way, and adds nothing it has not
  just tested. `--check` tests the indexers already there; `--check --offline`
  is the cheap question the drift timer asks, because testing thirty trackers
  every six hours is a way to earn a ban. Definitions marked `private` are never
  attempted - they want an account that does not exist here.
- **`scripts/arr-allowed-hosts.py`** - applies `init/arr-allowlist.txt` to all
  five apps and restarts the ones it changed (`--no-restart` to batch that,
  `--check` for the drift timer, exit 2 on drift and 1 when the apps are not on
  this host). `monarch-init` reads the same file, so the container side and the
  host side cannot disagree about what a name is.

### Changed

- **`media.innotel.us`, `media.magnate.innotel.us`, `req.innotel.us` and
  `req.monarch.innotel.us` publish the app's own sign-in page instead of gating
  it.** Gating the page asked for a browser OIDC flow from clients that do not
  have one: a TV client opening the Jellyfin login page in a webview landed on
  Authentik instead of the form, and Quick Connect had no page to enter its code
  on. The API half was already passed through for that reason; the page now is
  too. **Cerulean Authentik is still the only credential store**, by the apps'
  own wiring - Jellyfin's login page offers its SSO button and native clients
  bind against the LDAP outpost, Seerr keeps no password of its own and signs in
  with the Jellyfin account. `scripts/verify-sso.py` asserts both directions:
  the gated names still redirect to the IdP, these four answer 200 with the app's
  own page and never redirect to it.
- **`scripts/jellyfin-oidc-sso.py`** checks the login page's SSO button end to
  end - the plugin's config (an enabled provider on the Cerulean issuer with this
  zone's client id) and the callback registered on the `monarch-media` provider -
  since both halves fail silently from the login page. Run by `drift-check`.
- **Jellyfin's plugins are pinned, and `monarch-init` installs them.**
  `init/jellyfin-plugins.json` records, per plugin, the release and the sha256 of
  both the zip and the assembly inside it, so "the plugin" means one build to a
  fresh install, a repair and the drift check alike. It covers the OIDC plugin
  (`Ezeqielle/jellyfin-plugin-oidc` v1.0.10 — the Cerulean Authentik button;
  Jellyfin's catalog does not carry it and its `meta.json` ships no `sourceUrl`,
  which is why it was hand-installed before, so a rebuilt host came back with a
  login form and no SSO) and the LDAP plugin (`jellyfin/jellyfin-plugin-ldapauth`
  v24 — the credential store behind that page, whose install path used to fetch
  "GitHub's latest release"). `scripts/jellyfin-plugin-pin.py
  --check|--status|--install` judges and repairs both, and **counts the folders
  carrying each assembly**: a second non-retired copy of an auth plugin is not
  cosmetic, it is the v23-beside-v24 case above. `init/init.py` also writes the
  OIDC plugin's config (provider, `MONARCH_SSO_*` client id/secret, and the
  `paid_users` / `jellyfin_admins` role mappings) and no longer falls back to an
  unpinned LDAP release.
- **Local Jellyfin accounts the deployment keeps are declared, not guessed.**
  Publishing Jellyfin's own sign-in page left native clients with a second
  password in Jellyfin's store, and that account is indistinguishable from a
  stray. `JELLYFIN_LOCAL_ACCOUNTS` (`.env`, comma-separated) names them beside
  `JELLYFIN_ADMIN_USER`: `jellyfin-login-methods.py` reports and disables every
  local account that is *not* declared, refuses to disable a declared one, and
  prints the count so the set cannot grow quietly. The names stay deployment
  state - they are not in this repo.
- **`MONARCH_SSO_REDIRECT_URIS` carries the two Jellyfin callback URIs**
  (`…/sso/OIDC/Callback/authentik`), because a provider refresh takes the list
  verbatim and a list without them drops the SSO button's callback.

## [v1.22] - 2026-09-13

### Added

- **Cerulean Authentik is the only login for the media apps.** The nine `*arr`
  apps, qBittorrent and SABnzbd sit behind the Authentik embedded outpost
  (`fa` in `scripts/npm-hosts.conf`, `nginx auth_request`); Bazarr moved from
  HTTP basic auth to the same gate. No app has a second local login left, which
  is what the mission's "no local authentication" boundary requires.
- **`subscribe.innotel.us` is the portal entry point.** The Homarr board's first
  tile, the landing page's primary call to action, `SUBSCRIBE_URL` in the env
  templates, and a CI step that fails if either entry point loses the link.
  Monarch hosts no pricing page and processes no payments - Magnate does.
- **`scripts/magnate-entitlements.py`** (+ `scripts/magnate-tiers.json`): maps
  Magnate's plan slugs (`basic`/`standard`/`premium`/`agents`/`magnate`) to
  Jellyfin policy - stream limit, bitrate ceiling, downloads - so tiers now
  change how a plan *plays*, not just whether it can sign in. `--check` runs in
  the drift check.
- **`scripts/jellyfin-admin-password.py`**: aligns Jellyfin's local admin
  password with `MONARCH_PASSWORD` through Jellyfin's own forgot-password flow,
  then mints/refreshes the durable admin API key. This closes the last
  credential that could silently drift from `.env`.
- **`scripts/check-proxy-ports.py`**: fails CI when a port in
  `npm-hosts.conf` does not match the compose publish (and vice versa), so a
  proxy host cannot point at a port nothing listens on.
- **`jellyfin-admin-password.py --check-apps`**, run by `drift-check`: reads the
  Jellyfin key that Jellyseerr and Homarr each hold and proves Jellyfin still
  accepts it. A rotation that stopped halfway leaves an app authenticating with
  a token Jellyfin has forgotten, and nothing else notices - the container is
  up, its own UI answers, and only its requests to Jellyfin fail.
- **`npm-proxy-hosts.py --prune`**: deletes the proxy hosts in this domain that
  `npm-hosts.conf` no longer lists. Scoped to `MONARCH_DOMAIN`, so the other
  products sharing the NPM are never touched.
- **DNS automation** now uses Cerulean's Technitium HTTP API
  (`TECHNITIUM_URL` + token) instead of the retired BIND/TSIG path, and leaves a
  name that already resolves alone (Monarch's hosts are CNAMEs to the apex).
- `infisical-setup.py --render` / `--check`: render the secret set into `.env`
  and verify it matches, so Infisical can be the source rather than a copy.

### Changed

- **Every Monarch proxy host now carries the wildcard certificate.** They were
  live with `certificate_id: 0`, so browsers failed the TLS handshake
  (`unrecognized name`) even though the hosts resolved. Existing certificate
  `*.monarch.innotel.us` is reused - no re-issuance.
- **Homarr is deployed.** The apex (`monarch.innotel.us`) and
  `app.monarch.innotel.us` forward to it, but no Homarr container existed on the
  host - the dashboard was dark while its proxy hosts were live.
- Edge ports can be written as `${VAR:-default}`, resolved from `.env`:
  `SABNZBD_PORT` now drives both the publish and the proxy host, so the two
  cannot drift apart.
- The SSO sign-in host can never be gated: a 401 there redirects to itself and
  would lock every gated host out. `npm-proxy-hosts.py` refuses it by
  construction and `--check` enforces it.
- `--check` treats a host that is live in this domain but missing from
  `npm-hosts.conf` as drift, not a footnote. That is how the retired host below
  stayed live unnoticed.

### Fixed

- `tv.monarch.innotel.us` forwarded to host port `3001` - the Zeus portal - so
  the IPTV guide's hostname served another product's UI. It now forwards to
  `3011`, which is where the guide is published (container `3000`).
- `admin.monarch.innotel.us` forwarded to container port `81` while the compose
  `npm` profile publishes `2081`, and was the last public admin surface without
  SSO. Now `2081` and gated (`NPM_FORWARD_AUTH_EXCLUDE=admin` is the way back in).
- Removed the retired `subscribe.monarch.innotel.us` proxy host, which forwarded
  to a port nothing listens on.
- The drift check was verifying three things wrongly and reporting a broken
  stack that was not broken: the `*arr` apps' auth method (init intentionally
  sets `external` so the Cerulean gate is the only login), the Jellyfin login
  header (`Authorization`, not `X-Emby-Authorization`) and the Bazarr auth
  invariant.
- `verify` step for the Jellyfin admin credential: a password change revokes
  every session token, so the exported token went stale silently and the checks
  that read it failed. The credential is now a durable API key.
- **The LDAP outpost was documented but never deployed.** `docker-compose.yml`
  carried the service comment, init provisioned provider/outpost/token into
  Authentik, and the Jellyfin plugin pointed at `authentik-ldap:3389` - but no
  container ever served it, so no LDAP login could ever succeed. The
  `authentik-ldap` service now exists (image version-matched to the Authentik
  server), and `monarch-init`'s LDAP chain completes end-to-end.
- **`monarch-init` no longer posts the admin password to Jellyseerr on every
  run.** The drift-check timer (`--heal`, every 6h) re-runs init, which logged
  into Seerr with `admin`/`MONARCH_PASSWORD` each cycle - write-only noise that
  turned into permanent 401s after any password rotation. Init now checks the
  public settings first and only logs in when initialization is actually
  needed.
- **Seerr's Jellyfin Sync 404'd every 5 minutes** on Jellyfin 12: `/Items/Latest`
  now requires `userId`, and Seerr's owner row was still bound to the
  pre-rotation admin user id (deleted with the ghost user). Rebound to the live
  admin; scans complete again. The stale ghost user row (duplicate `admin`,
  same dead id) was removed.
- **Whisparr answered 400 to every caller that was not `localhost`.** Its
  `AllowedHosts` allowlist named only the edge domain and `.46`, so in-network
  automation (monarch-init, Homarr) was locked out while drift-check blamed
  "unreachable". The allowlist now names every stack container that talks to
  it.
- `subscribe.monarch.innotel.us` is back in `npm-hosts.conf` - as the **shared
  subscribe portal** (public page on :3040, one page per service by Host
  header), so the 6-hourly drift heal no longer sees it as drift and re-runs
  init for nothing.

### Ops notes

- Run `python3 scripts/npm-proxy-hosts.py --check` to compare the live edge
  against `npm-hosts.conf`; `--prune` removes what the conf no longer lists.
- Run `python3 scripts/jellyfin-admin-password.py --check` after changing
  `MONARCH_PASSWORD`, and `--set` to re-align Jellyfin if it drifted.
- `monarch-init` now exports a **durable API key** instead of a session token, so
  the credential AI recommendations, health analytics and entitlements read is
  not revoked by the next password change. On an existing install:
  `python3 scripts/jellyfin-admin-password.py --set`.
- Rotated the Jellyfin API keys held by Jellyseerr and Homarr (their values had
  been printed while inspecting the credential chain, and `.env`'s
  `JELLYFIN_API_KEY` had been left empty): the new keys are in place and the old
  tokens answer 401. Homarr's copy is encrypted — see the rotation table in
  `docs/operations.md` before editing it by hand.
- `bash scripts/drift-check.sh` is the single pass/fail gate for the live stack.

## Earlier releases

Generated from the release tags. `git log <tag>` has the commits behind each.

| Version | Date | Headline |
| --- | --- | --- |
| `v1.21` | 2026-09-11 | Pin the Jellyfin image to the verified 12.0.0 build |
| `v1.20` | 2026-09-10 | Sync the attribution guard with the verifier; canonical CI workflow |
| `v1.17`-`v1.19` | 2026-09-08 | Multi-arch stack support for amd64 + arm64 |
| `v1.16` | 2026-09-08 | Landing page GitHub Pages link |
| `v1.15` | 2026-09-07 | Env template; conform the repo to the platform standard |
| `v1.14` | 2026-09-06 | Point the Homarr Signara tile at `app.signara.innotel.us` |
| `v1.13` | 2026-09-06 | Unified auth architecture - Cerulean Authentik |
| `v1.12` | 2026-09-04 | Remove the stale `subscribe.monarch` route from the operations table |
| `v1.11` | 2026-09-03 | Fix workflow badge URLs (`github.com`, not `github.io`) |
| `v1.10` | 2026-09-03 | Self-healing drift check driven by the monarch-init invariants manifest |
| `v1.9` | 2026-09-02 | Remote Nginx Proxy Manager, BIND/TSIG wildcard SSL, hardening |
| `v1.8` | 2026-09-02 | Point repo references at the new `innotelinc/monarch` location |
| `v1.7` | 2026-09-02 | Fix Authentik startup: Redis, healthcheck, directory permissions |
| `v1.5`-`v1.6` | 2026-09-01 | Drop the GHCR login now that Monarch images are public |
| `v1.4` | 2026-09-01 | Rebrand to Monarch Media Platform; AI recs, health analytics, one-command setup |
| `v1.3` | 2026-09-01 | Ship the subscription platform image in the offline bundle |
| `v1.0.0`-`v1.2` | 2026-08-30 | First release: build scripts executable, first-release versioning |
