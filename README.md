<div align="center">

[![CI](https://github.com/innotelinc/monarch/actions/workflows/ci.yml/badge.svg)](https://github.com/innotelinc/monarch/actions/workflows/ci.yml)
[![Conformity](https://github.com/innotelinc/monarch/actions/workflows/conform.yml/badge.svg)](https://github.com/innotelinc/monarch/actions/workflows/conform.yml)
[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-brightgreen.svg)](LICENSE)


# 👑 Monarch — Media Platform

**Your own Netflix-grade streaming platform — AI recommendations, live TV, and the full *arr automation stack, self-hosted.**

Monarch rebrands the classic *arr stack as one premium media platform: **Jellyfin**
streaming with user profiles, **AI-powered recommendations and smart search**, library
**health analytics**, **Cerulean Authentik-first** authentication with LDAP login gating, the whole
**Sonarr/Radarr/Lidarr/Prowlarr** automation family wired automatically, **live TV** with a
native M3U tuner and XMLTV guide, and one-command installs — including a bootable
**live/install ISO** and an **offline bundle** for air-gapped deployment.

[![Release](https://github.com/innotelinc/monarch/actions/workflows/release.yml/badge.svg)](https://github.com/innotelinc/monarch/actions/workflows/release.yml)
[![Fresh install check](https://github.com/innotelinc/monarch/actions/workflows/fresh-install.yml/badge.svg)](https://github.com/innotelinc/monarch/actions/workflows/fresh-install.yml)
[![Latest release](https://img.shields.io/github/v/release/innotelinc/monarch?color=8b5cf6)](https://innotelinc.github.io/monarch/releases)
[![Theme: Unity](https://img.shields.io/badge/theme-Unity-6366f1)](https://github.com/innotelinc/innotel-platform-stack/blob/main/standards/unity/README.md)

*One script, and your library gets a brain — with wings.*

</div>

---

## Why Monarch

| Problem | Monarch answer |
| --- | --- |
| Fragmented self-hosted media setups | One platform: Jellyfin streaming + AI recs + health analytics + *arr automation, all auto-wired |
| Identity sprawl | Cerulean Authentik-first SSO; disable a user and their media access dies |
| No release discipline | Tagged releases cut GHCR images + deployment bundle + source bundle + live ISO |
| Air-gapped deploys are painful | Offline compose bundle + bootable live/install ISO included in every release |
| Manual per-service config | `monarch-init` wires Jellyfin, *arr, LDAP, LDAP outpost, and reverse proxy on first boot |

> **About Monarch** — a premium, self-hosted media platform that turns a plain server into a
> streaming service with AI recommendations, live TV, per-user profiles, and fully automated
> media acquisition. Jellyfin is the streaming core; Cerulean Authentik owns the users; the *arr stack
> finds, downloads, and subtitles the content. **Landing page:** [innotelinc.github.io/monarch](https://innotelinc.github.io/monarch)

**Non-negotiables:** 100% self-hosted · Docker Compose stack · Cerulean Authentik-first
authentication (no separate user stores) · every service wired automatically on first boot ·
release artifacts on every tagged release.

---

## ✨ Features

| | | |
|---|---|---|
| 📺 **Streaming** | Jellyfin (movies, TV, music, live TV) with user profiles, watch history & SyncPlay watch parties | 
| 🤖 **AI recommendations** | `monarch-recs`: content-based picks + smart search over your library — fully local, no external AI required | 
| 🩺 **Library health** | `monarch-health`: missing/duplicate/orphan detection, per-library stats, disk usage, recently-added & most-played | 
| 🔐 **Cerulean Authentik SSO** | Users & passwords live in Cerulean Authentik; Jellyfin logins resolve via the LDAP outpost — disable a user and their login dies instantly | 
| 🎯 **Media automation** | Sonarr / Radarr / Lidarr / Whisparr / Prowlarr / Transmission / Bazarr, all configured and cross-wired by `monarch-init` | 
| 📡 **Live TV** | Native M3U tuner + XMLTV guide on a **Comcast Springfield dial** — numbered channels, category groups, and programmes renumbered onto the same numbers; a channel monitor fails over dead feeds; bring your own upstream playlist via `LIVETV_M3U_URL` |
| 🌐 **Proxy & SSL** | Nginx Proxy Manager auto-configured via API with a wildcard Let's Encrypt cert (DNS challenge) | 
| 🛡️ **Self-healing** | `monarch-drift-check` verifies the running stack hourly (systemd timer) and auto-repairs drift by re-running init | 
| 💾 **Delivery** | One-command installer, offline bundle, bootable live/install ISO — install with or without internet | 
| 💳 **Subscriptions** | [subscribe.innotel.us](https://subscribe.innotel.us) — the portal landing page and subscribing page — is Magnate's: Stripe checkout → Cerulean Authentik `paid_users` group → access granted, and `scripts/magnate-entitlements.py` turns the plan into Jellyfin playback policy | 

## 🚀 Quick start (recommended)

```bash
git clone https://innotelinc.github.io/monarch
cd monarch
cp .env.sample .env    # edit MONARCH_USERNAME / MONARCH_PASSWORD etc.
./setup.sh
```

`setup.sh` is idempotent and does five things:

1. Creates `.env` from `.env.sample` when missing (never overwrites).
2. Installs the stack via `scripts/install-monarch.sh` (Docker, `/data` layout,
   `monarch.service` systemd unit, `docker compose up -d`). Set `MONARCH_TARGET`
   (e.g. `/opt/monarch`) to install elsewhere.
3. Seeds the **Homarr landing board** (via `scripts/seed-homarr-board.py`) so the apex
   domain shows the Monarch main interface with the full platform tile set — the media
   stack plus **Cerulean**, **Capstone**, Magnate, AthenIQ, Zeus, Signara, Onyx,
   Rizzaura, Atlas and Oasis (customized boards are left untouched).
4. Auto-configures **Nginx Proxy Manager** via its API — proxy hosts for the apex and
   every subdomain, plus a **wildcard Let's Encrypt certificate** via DNS challenge.
5. Ensures the **Magnate Stripe webhook** endpoint exists when `STRIPE_SECRET_KEY` is set.

Re-run `./setup.sh` any time you change `.env` or `scripts/npm-hosts.conf` — proxy hosts are
reconciled in place and the certificate is reused.

**DNS prerequisite (one-time):** point a wildcard + apex record at this host's public IP
(`*.monarch.innotel.us` and `monarch.innotel.us`), or set `CERULEAN_API_URL` plus a
`ceru_...` service key (`CERULEAN_SERVICE_KEY`, scope `dns:write`) so the NPM script writes
records itself through **Cerulean's service bridge** — new subdomains get an A record, and a
name that already resolves is left as is. The old `ARR_USERNAME`/`ARR_PASSWORD` variables are
`MONARCH_USERNAME`/`MONARCH_PASSWORD` now — regenerate an existing `.env` from `.env.sample`.

Everything after boot is **wired for you**: one-shot `monarch-seed` and `monarch-init`
containers complete the Jellyfin first-run wizard, install the LDAP-Auth plugin, add media
libraries, configure every *arr app with the Transmission client, register Prowlarr apps,
connect Bazarr, and initialize Jellyseerr — all idempotent, all with your shared credentials.

```bash
sudo docker logs monarch-init                       # what the automation did
sudo cat /docker/appdata/init/status.json           # per-service result + issues
sudo ./scripts/drift-status.py                      # is the live stack drifted right now? (0 clean, 1 drift, 2 cannot judge)
```

## 🗺️ What you get

Main entry points (full table in [docs/operations.md](docs/operations.md)):

| Subdomain | Service | What it is |
|---|---|---|
| `subscribe.innotel.us` | Magnate | **Portal landing page and subscribing page** — pick a plan, Stripe Checkout, manage your account. Lives outside this domain because billing is Magnate's, not Monarch's. |
| `monarch.<domain>` (apex) | Monarch landing page | Product page; the Homarr dashboard is `home.innotel.us` |
| `media.<domain>` | Jellyfin | Streaming — movies, TV, music, live TV |
| `auth.<domain>` | Authentik | SSO, user management, `paid_users` access group |
| `req.<domain>` | Jellyseerr | Request portal (connected to Radarr/Sonarr; Jellyfin + Authentik OIDC sign-in) |
| `cleanuparr.<domain>` | Cleanuparr | Queue/download cleanup and blocklists (Cerulean SSO) |
| localhost:7982 | Recyclarr | TRaSH Guides sync for Sonarr/Radarr (internal API) |
| `tv.<domain>` | IPTV guide | XMLTV EPG for Jellyfin Live TV |
| `admin.<domain>` | NPM admin | Reverse proxy + wildcard SSL |
| localhost:8002 / 8003 | monarch-recs / monarch-health | AI recommendations + health analytics (internal APIs) |

Credentials are shared: `MONARCH_USERNAME` / `MONARCH_PASSWORD` from `.env` are applied to
every service that requires a login (Jellyfin, Jellyseerr, all *arr apps, Transmission, the
Authentik bootstrap admin…). Subscriber access flows through **Magnate** billing:
checkout → `paid_users` group → LDAP bind succeeds → Jellyfin login works; cancel → user
inactive → login blocked.

Every public name is fronted by a Cerulean (Authentik) gateway, and two of those apps keep
a second store of credentials of their own — so gating the name is not the whole job. Each
is checked by a script, because neither is configuration in this repo and either can be
re-enabled by an app-side action (a settings import, Jellyfin's first-run wizard, an admin
in its UI):

| App | What it would otherwise keep | Command |
|---|---|---|
| Jellyseerr | `localLogin` — an email-and-password store Seerr owns | `scripts/seerr-login-methods.py --check` / `--apply` |
| Jellyseerr | OIDC provider/settings for the Authentik login button | `scripts/seerr-oidc.py --check` / `--apply` |
| Jellyseerr | whose account is the **Owner** (`user.id === 1` — the badge, and the right to grant admin) | `scripts/seerr-owner.py --check` / `--apply` |
| Jellyfin | accounts in Jellyfin's own database rather than the LDAP outpost | `scripts/jellyfin-login-methods.py --check` / `--apply` |

With both clean, the *only* credential that opens Seerr is the Cerulean-backed Jellyfin
account, and the only local Jellyfin accounts are the ones this deployment declares:
the break-glass `admin` that `jellyfin-admin-password.py` keeps in step with `.env`,
plus any TV/native-client account named in `JELLYFIN_LOCAL_ACCOUNTS` — a client that can
complete neither the browser flow nor an LDAP bind signs in against Jellyfin's own store,
which looks exactly like a stray and is therefore declared rather than guessed at.
`drift-check` runs both as checks (it reports them as drift, and as a skip when they
cannot be read — never as a pass).

## 🖥️ Platforms

The Docker stack runs on **linux/amd64** and **linux/arm64** hosts — every
third-party image is multi-arch, and the first-party images
(`monarch-recs`, `monarch-health`, `monarch-clipbucket`) are published as
amd64 + arm64 manifests by the release workflow. Two services need no
manual steps but are worth knowing about:

- **NextPVR** publishes a *separate* image per CPU architecture
  (`nextpvr_amd64` / `nextpvr_arm64`); `scripts/install-monarch.sh` pins
  the right one into `.env` (`NEXTPVR_IMAGE`) from `uname -m` automatically.
  Both variants are mirrored to GHCR like the rest (below).
- **ClipBucket** has no arm64 upstream image, so Monarch builds its own
  bundled runtime (nginx + PHP-FPM + MariaDB, `clipbucket/`) and the
  application source is git-cloned on first boot.

**Docker Hub images are mirrored to GHCR.** Watchtower, Requestrr, Nginx Proxy
Manager and both NextPVR variants are pulled from `ghcr.io/innotelinc/monarch/*`
(built by `.github/workflows/publish-image-mirrors.yml`) rather than from the Hub:
an anonymous Docker Hub pull shares a small per-address budget with every image
digest check, and pulling these from the Hub was making the Network's update
tooling fail with `429 Too Many Requests`. The images are unchanged — they are
mirrors. Set `WATCHTOWER_IMAGE`, `REQUESTRR_IMAGE`, `NPM_IMAGE` or
`NEXTPVR_IMAGE` to move back to upstream.

The **live/install ISO** (`monarch-live-amd64.iso`) is amd64-only — on an
arm64 host, install via the normal `./setup.sh` path instead.

## 📚 Documentation

| Document | Covers |
|---|---|
| [docs/operations.md](docs/operations.md) | Shared credentials, first-boot wiring, services & ports, subdomains/NPM, Authentik & LDAP, AI recommendations, health analytics, drift check, live TV, troubleshooting |
| [docs/deployment.md](docs/deployment.md) | Installer & live USB, fresh-install check, offline bundle, building a release, manual setup |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each release — hand-written from v1.22 on, summarised from the release tags before that |

## 📦 Releases & offline install

Every `v*` tag triggers the [release workflow](.github/workflows/release.yml): first-party
images (`monarch-recs`, `monarch-health`, `monarch-clipbucket`, amd64 + arm64) publish to GHCR, and the GitHub Release attaches
the deployment payload, source bundle, checksums, the split **docker image bundle**, and a
bootable **live/install ISO** (`monarch-live-amd64.iso`, BIOS + UEFI).

```bash
sudo dd if=dist/live-usb/monarch-live-amd64.iso of=/dev/sdX bs=4M status=progress   # write the ISO
./scripts/fetch-offline-bundle.sh                                                    # or grab a release's offline bundle
```

For a fully **offline** install, copy the offline bundle to a FAT32 partition of the USB
stick — the installer stages it automatically. Full walkthroughs in
[docs/deployment.md](docs/deployment.md).

## 🧱 Repo layout

```
docker-compose.yml          # the whole stack
init/                       # monarch-init + monarch-seed (first-boot wiring, single source of truth)
scripts/                    # setup.sh, install-monarch.sh, npm-proxy-hosts.py, check-proxy-ports.py,
                            # drift-check.sh, fresh-install-check.sh, stripe-webhooks.sh,
                            # seed-homarr-board.py, arr-allowed-hosts.py,
                            # prowlarr-indexers.py, arr-sync.py,
                            # ISO/offline builders
homarr/                     # Homarr board seed, legacy v0 format (board.default.json);
                            # v1 boards are seeded into sqlite by scripts/seed-homarr-board.py
.github/workflows/          # release, fresh-install check, full-stack drift CI
docs/                       # operations + deployment references
```

## 🔒 Security

`.env` is gitignored — credentials never get committed. The stack pins Cloudflare DNS for
its containers, and `monarch-drift-check` watches disk usage, crash-looping containers, and
stale images. No third-party author attribution is included anywhere in this project.

---


---

## License

Monarch is licensed under the GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later). See [LICENSE](LICENSE) for the full text.

*Monarch — Media Platform. Self-hosted streaming with wings.*

## 🏛️ Platform stack

Monarch is the ecosystem's **MediaOps** platform — streaming, media libraries, recommendations, and live TV in the
[**Innotel Platform Stack**](https://github.com/innotelinc/innotel-platform-stack) — the
canonical single-responsibility architecture where Authentik owns identity, Cerulean Vault owns
secrets, Cerulean owns trust, ONYX owns storage, Magnate owns revenue, NPM Edge owns the edge, and every other
platform is a business function that consumes them. See
[docs/stack.md](docs/stack.md) for this platform's owns/consumes boundaries and its
Cerulean Vault secret setup, and [docs/mission-alignment.md](docs/mission-alignment.md) for the
capability-by-capability scorecard against the mission — what ships, what is delegated, and
the gaps in priority order.
