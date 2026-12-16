#!/usr/bin/env python3
"""
monarch-init: one-shot automatic wiring of the whole Monarch media platform.

Runs once after `docker compose up -d` (container monarch-init, image
python:3.12-slim, stdlib only - no pip packages needed). It configures:

  * Jellyfin      - first-run wizard (creates the admin user with the shared
                    credentials), adds media libraries, logs in and exports
                    the admin token (usable as an API key) to
                    /docker/appdata/init/jellyfin-api-key.txt, wires the
                    LDAP-Auth plugin at the Authentik outpost, and installs
                    the pinned plugins (init/jellyfin-plugins.json) plus the
                    OIDC plugin's config, so its login page offers Cerulean
                    Authentik
  * Sonarr/Radarr/
    Lidarr/Whisparr - external auth (the Cerulean Authentik gate in front of
                    each app is the only login), root folder, Transmission
                    download client, hardlink settings
  * Prowlarr      - external auth, Transmission download client,
                    registers the four *arr apps (full sync), and adds a
                    FlareSolverr indexer proxy (tag indexers 'cloudflare'
                    to route them through it)
  * Transmission  - verifies the RPC keeps no local login and pins the
                    download dir to /data/torrents (the per-app folders are
                    Servarr category subfolders there: movies/tv/music/xxx)
  * Bazarr        - sets auth + connects Sonarr and Radarr (best effort)
  * Jellyseerr    - initializes against Jellyfin, connects Radarr/Sonarr and
                    enables Jellyfin sign-in (best effort)

Everything is idempotent - re-running is safe. Problems never kill the
stack: each step is wrapped, failures are collected and printed at the end
under "MANUAL ACTIONS NEEDED", and the script always exits 0 so the one-shot
container is not flagged as failed.

Secrets/state written under /docker/appdata/init/:
  * jellyfin-api-key.txt  - durable Jellyfin admin API key (use as
                            JELLYFIN_API_KEY in .env for the subscription
                            platform, AI recs and health analytics), falling
                            back to the session token if the key could not be
                            minted
  * status.json           - per-service result of the last run
  * invariants.json       - what monarch-init is supposed to maintain (the
                            drift check asserts against this)
"""

import base64
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from http.cookiejar import CookieJar

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

USER = os.environ.get("MONARCH_USERNAME", "admin")
PASS = os.environ.get("MONARCH_PASSWORD", "monarch8")
APPDATA = "/docker/appdata"
INIT_DIR = "/docker/appdata/init"

# The account that owns Seerr. Seerr's Owner is `user.id === 1` and nothing else
# (`server/routes/user/index.ts`: `canMakePermissionsChange` refuses to let
# anybody but row 1 grant admin, and the PUT /:id guard refuses to let anybody
# but row 1 modify row 1), so an install whose first account was the break-glass
# Jellyfin admin is owned by an account the operator never signs in as. The name
# goes into the invariants manifest, where scripts/seerr-owner.py reads it and
# scripts/drift-check.sh judges it, so all three mean the same account.
SEERR_OWNER = os.environ.get("MONARCH_SEERR_OWNER", "dhunter")

JELLYFIN_BASE = "http://jellyfin:8096"
# The oauth2-proxy in front of Jellyfin (docker-compose.yml, `jellyfin-sso`).
# Jellyfin honours X-Forwarded-Proto only when the caller is in its **Known
# proxies**, and with that list empty it turns forwarded headers off entirely
# (`ApiServiceCollectionExtensions.ConfigureForwardHeaders` sets
# `ForwardedHeaders.None`). What that breaks is the SSO **start URL**: the OIDC
# plugin builds it from the request scheme, so the login page advertised
# `http://media.../sso/OIDC/Start/authentik` on a name that only serves https. A
# desktop browser rides the 80 -> 443 redirect without noticing, which is why
# this hid; a phone app opening the same URL in a webview refuses the cleartext
# request, which is what "I cannot sign in from the app" was.
JELLYFIN_SSO_GATEWAY = os.environ.get("JELLYFIN_SSO_GATEWAY", "jellyfin-sso")
# The address Jellyfin publishes to every client, stated here instead of being
# auto-detected. `GET /System/Info/Public` carries a `LocalAddress` and a native
# client (Android TV, Roku, iOS) keeps it and re-dials it when it reconnects;
# auto-detected inside this container it is the container's own bridge address on
# a port nothing publishes - measured on this deployment (2026-10-30) as
# `https://172.18.0.15:8920`. A Fire TV that reconnected to it reported "unable to
# connect to server media.innotel.us" about a server that was healthy and
# answering that very name over 443, which is how this was found.
JELLYFIN_PUBLIC_URL = (os.environ.get("JELLYFIN_PUBLIC_URL", "https://media.innotel.us")
                       .strip().rstrip("/"))

# The compose network's pool. Jellyfin resolves every Known proxies entry at
# startup, and an address in this pool belongs to whichever container holds it
# *today* - so a recorded one is valid only while that gateway instance lives.
# Recreating the gateway hands it a new address and the old entry stays for ever:
# this deployment accumulated sixteen of them, one per recreation, and nothing
# read them back.
JELLYFIN_CONTAINER_SUBNET = ipaddress.ip_network(
    os.environ.get("JELLYFIN_CONTAINER_SUBNET", "172.18.0.0/16"))
JELLYSEERR_BASE = "http://jellyseerr:5055"
RECYCLARR_BASE = "http://recyclarr:7982"
RECYCLARR_API_KEY = os.environ.get("RECYCLARR_API_KEY", "").strip()
CLEANUPARR_BASE = "http://cleanuparr:11011"
TRANSMISSION_BASE = "http://transmission:9091"
PROWLARR_BASE = "http://prowlarr:9696"
BAZARR_BASE = "http://bazarr:6767"

MONARCH_APPS = [
    {"svc": "sonarr", "port": 8989, "api": "v3", "category": "tv",     "media": "tv"},
    {"svc": "radarr", "port": 7878, "api": "v3", "category": "movies", "media": "movies"},
    {"svc": "lidarr", "port": 8686, "api": "v1", "category": "music",  "media": "music"},
    {"svc": "whisparr", "port": 6969, "api": "v3", "category": "xxx",  "media": "xxx"},
]

PROWLARR_APP_IMPLS = {
    "sonarr": "Sonarr",
    "radarr": "Radarr",
    "lidarr": "Lidarr",
    "whisparr": "Whisparr",
}

JELLYFIN_LIBRARIES = [
    {"name": "Movies", "type": "movies", "path": "/data/media/movies"},
    {"name": "TV Shows", "type": "tvshows", "path": "/data/media/tv"},
    {"name": "Music", "type": "music", "path": "/data/media/music"},
    {"name": "Other", "type": "mixed", "path": "/data/media/xxx"},
]

# Per-app download folders, one per *arr: named by the category that app's
# download client sends, landing INSIDE the downloads tree. Both halves matter,
# and each one is a different failure when it is wrong:
#
#   * the NAME has to be the string the app sends (Transmission's `category`, or
#     `tvCategory`/`movieCategory`/`musicCategory` on the qBittorrent schemas).
#     Servarr sends it to Transmission as a subfolder of Transmission's
#     download dir, so the name is what decides the folder the download lands in;
#   * the PATH has to sit outside every library root. A folder under
#     /data/media/<type> is exactly what makes each app warn "places downloads in
#     the root folder /data/media/<type>", and it drops an unfinished album into
#     the music library for Jellyfin to scan.
#
# Derived from MONARCH_APPS so the name an app is told and the folder it lands
# in cannot be two different strings. Shared with configure_transmission(),
# scripts/arr-download-categories.py and the invariants manifest, so the drift
# check asserts the same map init applies. Transmission itself has no category
# objects to create — the folders are made on demand under download-dir.
TRANSMISSION_CATEGORIES = {app["category"]: f"/data/torrents/{app['media']}" for app in MONARCH_APPS}

# How a Servarr app spells "the category this download client files under".
# Transmission's schema has a plain `category`; the qBittorrent schemas use the
# media-type spellings, where a bare `category` matches nothing - a client built
# from that schema with `category` set was created with no category at all and
# the value was dropped silently while the client was reported as configured.
# Looking the field up by all four names keeps either client honest.
CATEGORY_FIELDS = ("tvCategory", "movieCategory", "musicCategory", "category")

# Every hostname the *arr apps answer to (init/arr-allowlist.txt, mounted at
# /init). An *arr refuses any Host it was not told about with a bare 400 - so
# without this, Prowlarr's own app test and indexer sync (which run over the
# compose network as `http://sonarr:8989` and back as `http://prowlarr:9696`)
# were every one of them refused, and no indexer ever reached a *arr. The file
# is shared with scripts/arr-allowed-hosts.py, which is the side that can
# restart an app - this setting is only read at startup.
ARR_ALLOWLIST_FILE = os.environ.get("MONARCH_ARR_ALLOWLIST", "/init/arr-allowlist.txt")

# Host-published ports (must match docker-compose.yml) - used for the
# invariants manifest the drift check probes on localhost.
PORTS = {
    "sonarr": 8989, "radarr": 7878, "lidarr": 8686, "whisparr": 6969,
    "prowlarr": 9696, "transmission": 9091, "jellyfin": 8097,
    "jellyseerr": 5055, "bazarr": 6767,
}

# Authentik connection (used to provision the LDAP outpost Jellyfin logins
# authenticate against, and the paid_users access gate).
AUTHENTIK_BASE_URL = os.environ.get("AUTHENTIK_BASE_URL", "http://authentik-server:9000").strip().rstrip("/")
AUTHENTIK_BOOTSTRAP_TOKEN = os.environ.get("AUTHENTIK_BOOTSTRAP_TOKEN", "").strip()

# Jellyfin LDAP-Auth plugin (authenticates logins against the Authentik LDAP
# outpost). The bind user/token/group/base DN must match what Magnate
# provisions in Authentik (same defaults in docker-compose.yml).
#
# The plugin is installed from Jellyfin's own catalog when it can be. That fetch
# used to fall back to "the latest GitHub release" and, when even that failed, to
# a hand-installed folder - which is how LDAP-Auth v23 ended up sitting beside v24
# and made every authentication throw InvalidCastException (HTTP 500 on the login
# form for a right password and a wrong one alike). The fallback is the pin now.
LDAP_PLUGIN_NAME = "LDAP-Auth"
LDAP_PLUGIN_NAMES = ("LDAP-Auth", "LDAP Authentication")   # the catalog's, and its meta.json's
LDAP_PLUGIN_CATALOG_REPO = "https://repo.jellyfin.org/files/plugin/manifest.json"
LDAP_SERVER = os.environ.get("AUTHENTIK_LDAP_SERVER", "authentik-ldap")
LDAP_PORT = os.environ.get("AUTHENTIK_LDAP_PORT", "3389")
LDAP_BIND_USER = os.environ.get("AUTHENTIK_LDAP_BIND_USER", "authentik-ldap")
LDAP_BIND_TOKEN = os.environ.get("AUTHENTIK_LDAP_BIND_TOKEN", "")
LDAP_BIND_GROUP = os.environ.get("AUTHENTIK_LDAP_BIND_GROUP", "paid_users")
LDAP_ADMIN_GROUP = os.environ.get("AUTHENTIK_LDAP_ADMIN_GROUP", "jellyfin_admins")
LDAP_BASE_DN = os.environ.get("AUTHENTIK_LDAP_BASE_DN", "dc=innotel,dc=us")
LDAP_OUTPOST_NAME = os.environ.get("AUTHENTIK_LDAP_OUTPOST", "jellyfin-ldap")
LDAP_APP_SLUG = os.environ.get("AUTHENTIK_LDAP_APP_SLUG", "jellyfin-ldap")
LDAP_OUTPOST_TOKEN = os.environ.get("AUTHENTIK_LDAP_TOKEN", "ak-ldap-outpost-2026")
# The address a *browser* is sent to, which is not the one this script talks to:
# `AUTHENTIK_BASE_URL` is the LAN address of the Cerulean Authentik, so a
# password-reset link built from it answers nothing for the person clicking it.
# `MONARCH_SSO_AUTHENTIK_BASE` is the published name the SSO gateways already
# send users to.
LDAP_PUBLIC_URL = (
    os.environ.get("MONARCH_SSO_AUTHENTIK_BASE")
    or os.environ.get("AUTHENTIK_PUBLIC_URL")
    or AUTHENTIK_BASE_URL
).strip().rstrip("/")
LDAP_SEARCH_ROLE = "jellyfin-ldap-search"
# The LDAP provider's bind flow is executed ANONYMOUSLY by the outpost (the
# outpost answers its identification/password stages with the bind DN+
# password). Authorization-designation flows are gated require_authenticated
# and can never be planned for that, so binds must use an authentication
# flow (authentik docs: LDAP binds run the default-authentication-flow or a
# dedicated LDAP auth flow with an identification + password stage).
LDAP_BIND_FLOW_SLUG = "default-authentication-flow"
LDAP_INVALIDATION_FLOW_SLUG = "default-provider-invalidation-flow"

# Jellyfin plugins, pinned. Both are load-bearing and neither records which
# build it is (the OIDC plugin's meta.json ships no sourceUrl; the LDAP plugin
# reports an empty versions list), so `init/jellyfin-plugins.json` records the
# release and BOTH hashes per plugin - the zip, and the assembly inside it. It is
# the same file `scripts/jellyfin-plugin-pin.py` and `drift-check.sh` read, so a
# fresh install, a repair and the drift check all mean the same build when they
# say "the plugin". The OIDC plugin is the *Cerulean Authentik* button on
# Jellyfin's own login page, which Jellyfin's catalog does not carry.
PLUGIN_PINS_FILE = os.environ.get("JELLYFIN_PLUGIN_PINS", "/init/jellyfin-plugins.json")
OIDC_PLUGIN_CONFIG = "Jellyfin.Plugin.OIDC.xml"
# The provider id is the plugin's (it builds `…/sso/OIDC/Callback/{id}` from it
# and the deployment registered exactly that path), the rest is this zone's -
# the same Authentik application the oauth2-proxy gateways already use.
OIDC_PROVIDER_ID = "authentik"
OIDC_DISPLAY_NAME = "Cerulean Authentik"
OIDC_BUTTON_COLOR = "#6366f1"
MONARCH_SSO_AUTHENTIK_BASE = (
    os.environ.get("MONARCH_SSO_AUTHENTIK_BASE")
    or os.environ.get("AUTHENTIK_PUBLIC_URL")
    or "https://auth.cerulean.innotel.us"
).strip().rstrip("/")
MONARCH_SSO_APP = os.environ.get("MONARCH_SSO_APP", "monarch-media")
MONARCH_SSO_CLIENT_ID = os.environ.get("MONARCH_SSO_CLIENT_ID", MONARCH_SSO_APP)
MONARCH_SSO_CLIENT_SECRET = os.environ.get("MONARCH_SSO_CLIENT_SECRET", "")
# The plugin derives its redirect_uri (`{base}/sso/OIDC/Callback/authentik`)
# from this, and the provider has a callback registered for EVERY public name
# Jellyfin answers on - so the two have to agree on one of them, not on "the"
# name. The default is what this deployment runs.
MONARCH_SSO_SERVER_BASE_URL = (
    os.environ.get("MONARCH_SSO_SERVER_BASE_URL") or "https://media.magnate.innotel.us"
).strip().rstrip("/")
# Group -> Jellyfin permissions. `paid_users` is the access gate the whole
# platform uses (the LDAP outpost's search filter is the same group), and
# `jellyfin_admins` is the only group that gets administrative rights.
OIDC_ROLE_MAPPINGS = [
    {
        "role": LDAP_BIND_GROUP,
        "is_admin": "false",
        "live_tv_management": "false",
        "media_playback": "true",
        # The household role keeps deletion: Jellyfin's Remove media button
        # shows for everyone and 403s without this, and the plugin re-applies
        # the mapping on every sign-in - so an API-side change alone is undone
        # at the next login.
        "content_deletion": "true",
        "priority": "10",
    },
    {
        "role": LDAP_ADMIN_GROUP,
        "is_admin": "true",
        "live_tv_management": "true",
        "media_playback": "true",
        "content_deletion": "true",
        "priority": "20",
    },
]

# ---------------------------------------------------------------------------
# Small HTTP helpers
# ---------------------------------------------------------------------------

_results = {}
_issues = []


def _log(msg: str) -> None:
    print(f"[monarch-init] {msg}", flush=True)


def _http(base, path, method="GET", body=None, headers=None, opener=None,
          timeout=30, raw_form=False):
    """Perform an HTTP request. Returns (status, body_text, body_json_or_None)."""
    url = base.rstrip("/") + path
    data = None
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    if body is not None:
        if raw_form:
            data = urllib.parse.urlencode(body).encode("utf-8")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    opener = opener or urllib.request.build_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
            try:
                j = json.loads(text) if text else None
            except ValueError:
                j = None
            return resp.status, text, j
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        try:
            j = json.loads(text) if text else None
        except ValueError:
            j = None
        return exc.code, text, j
    except Exception as exc:  # network level errors
        return 0, str(exc), None


def wait_for(base, path, desc, timeout=900, interval=8, method="GET", **kw):
    """Poll until the endpoint answers with HTTP 200 (other statuses count as up)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, _, _ = _http(base, path, method=method, **kw)
        if status != 0:
            _log(f"{desc} is up (HTTP {status}).")
            return True
        if status == 0:
            time.sleep(interval)
    _issues.append(f"{desc} never became reachable at {base}{path}")
    _log(f"WARNING: {desc} never became reachable at {base}{path}")
    return False


def arrived(problem):
    """Do not treat a failure as fatal; record it and keep going."""
    def deco(fn):
        def wrapper(*a, **k):
            try:
                return fn(*a, **k)
            except Exception as exc:  # noqa: BLE001 - best effort by design
                _issues.append(f"{problem}: {exc}")
                _log(f"WARNING: {problem}: {exc}")
                return False
        wrapper.__name__ = fn.__name__
        return wrapper
    return deco


def api_key_for(svc: str):
    """Read the API key from a *arr / Prowlarr config.xml on the appdata mount."""
    candidates = [
        os.path.join(APPDATA, svc, "config.xml"),
        os.path.join(APPDATA, svc, "config", "config.xml"),
    ]
    for path in candidates:
        if not os.path.exists(path):
            continue
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            xml = fh.read()
        m = re.search(r"<ApiKey>\s*([^<\s]+)\s*</ApiKey>", xml)
        if m:
            return m.group(1)
    return None


def ensure_owner(path: str, uid: int = 1000, gid: int = 1000) -> None:
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Authentik (LDAP outpost provisioning - Jellyfin login gate)
# ---------------------------------------------------------------------------

def ak_request(method, path, body=None, params=None):
    """Authentik API call; returns (status, text, json)."""
    if not AUTHENTIK_BASE_URL or not AUTHENTIK_BOOTSTRAP_TOKEN:
        return 0, "Authentik not configured", None
    headers = {"Authorization": f"Bearer {AUTHENTIK_BOOTSTRAP_TOKEN}"}
    qs = ("?" + urllib.parse.urlencode(params)) if params else ""
    return _http(AUTHENTIK_BASE_URL, f"/api/v3{path}{qs}",
                 method=method, body=body, headers=headers)


def ak_find_user(username=None):
    status, _, j = ak_request("GET", "/core/users/",
                              params={"username": username} if username else None)
    if status == 200 and isinstance(j, dict):
        results = j.get("results", [])
        return results[0] if results else None
    return None


def ak_group(name: str):
    status, _, j = ak_request("GET", "/core/groups/", params={"name": name})
    if status == 200 and isinstance(j, dict) and j.get("results"):
        return j["results"][0]
    status, _, j = ak_request("POST", "/core/groups/", body={"name": name})
    if status in (200, 201) and isinstance(j, dict):
        return j
    return {}


def ak_flow_pk(slug: str):
    # Newer Authentik versions serve flow instances under /flows/instances/
    # (the legacy /flows/ path returns the web UI shell, not JSON).
    for path in ("/flows/instances/", "/flows/"):
        status, _, j = ak_request("GET", path, params={"slug": slug})
        if status == 200 and isinstance(j, dict) and j.get("results"):
            return j["results"][0].get("pk")
    return None


def ak_ensure_bind_user(username: str) -> dict:
    """Ensure the LDAP bind user exists (create as a REGULAR user).

    Regular users are required here: authentik refuses to grant per-object
    permissions to internal service accounts over the API, and role->user
    membership has NO API route in Authentik 2025.6.x. The documented LDAP
    pattern (bind user + per-user "Search full LDAP directory" grant)
    therefore only works when the bind account is a normal user. Existing
    internal service accounts (older installs) are returned untouched and
    handled by the caller.
    """
    existing = ak_find_user(username=username)
    if existing:
        return existing
    status, _, _ = ak_request("POST", "/core/users/", body={
        "username": username,
        "name": "Jellyfin LDAP bind (monarch stack)",
        "path": "users",
    })
    if status not in (200, 201):
        raise RuntimeError(f"bind user creation failed ({status})")
    return ak_find_user(username=username) or {}


def ak_grant_ldap_search(bind_user: dict, provider_pk: str) -> tuple:
    """Grant directory-wide LDAP search to the bind user on the provider.

    Returns (ok, message). Regular users receive the per-object permission
    directly. Internal service accounts cannot hold per-object grants, so we
    (re)create the role-based permission bucket and tell the operator the one
    remaining step (membership) is a server-side operation.
    """
    pk = bind_user.get("user_pk") or bind_user.get("pk")
    if bind_user.get("type") != "internal_service_account":
        status, _, _ = ak_request(
            "POST", f"/rbac/permissions/assigned_by_users/{pk}/assign/",
            body={"model": "authentik_providers_ldap.ldapprovider",
                  "object_pk": str(provider_pk),
                  "permissions": ["authentik_providers_ldap.search_full_directory"]})
        if status in (200, 201, 204):
            return True, ""
        if status != 404:
            return False, f"per-user search grant failed (HTTP {status})"
        # Authentik 2026.8 removed the assigned_by_users route but exposes the
        # equivalent role membership API. Keep the permission object-scoped to
        # this LDAP provider; the role is not granted any global permissions.
        role = ak_ensure_role(LDAP_SEARCH_ROLE)
        role_pk = role.get("pk")
        if not role_pk or not ak_role_assign_permission(
                role_pk, "authentik_providers_ldap.search_full_directory",
                model="authentik_providers_ldap.ldapprovider", object_pk=provider_pk):
            return False, "LDAP search permission role could not be assigned"
        status, _, _ = ak_request(
            "POST", f"/rbac/roles/{role_pk}/add_user/",
            body={"pk": int(pk)})
        if status in (200, 201, 204):
            return True, ""
        return False, f"LDAP search role membership failed (HTTP {status})"
    role = ak_ensure_role(LDAP_SEARCH_ROLE)
    role_pk = role.get("pk")
    ak_role_assign_permission(
        role_pk, "authentik_providers_ldap.search_full_directory",
        model="authentik_providers_ldap.ldapprovider", object_pk=provider_pk)
    return False, (
        "bind user is an internal service account; add it to the "
        f"'{LDAP_SEARCH_ROLE}' role's group server-side (manage.py shell: "
        "User.objects.get(username=...).groups.add(Role.objects.get("
        f"name='{LDAP_SEARCH_ROLE}').group)) for search to apply")


def ak_token(identifier: str):
    status, _, j = ak_request("GET", "/core/tokens/", params={"identifier": identifier})
    if status == 200 and isinstance(j, dict) and j.get("results"):
        return j["results"][0]
    return None


def ak_ensure_token(identifier, user_pk, key_value, description="", intent="app_password"):
    """Ensure a token exists and pin its key to key_value (idempotent)."""
    if not ak_token(identifier):
        body = {"identifier": identifier, "intent": intent, "expiring": False,
                "description": description}
        if user_pk is not None:
            body["user"] = int(user_pk)
        status, _, _ = ak_request("POST", "/core/tokens/", body=body)
        if status not in (200, 201):
            raise RuntimeError(f"token creation failed ({status})")
    status, _, _ = ak_request("POST", f"/core/tokens/{identifier}/set_key/",
                              body={"key": key_value})
    if status not in (200, 204):
        raise RuntimeError(f"token set_key failed ({status})")


def ak_find_provider(name: str):
    # Some Authentik versions ignore the ?name= filter and return every
    # provider, so match client-side by exact name instead.
    status, _, j = ak_request("GET", "/providers/ldap/", params={"page_size": 200})
    if status == 200 and isinstance(j, dict):
        for provider in j.get("results", []):
            if provider.get("name") == name:
                return provider
    return None


def ak_ensure_ldap_provider() -> dict:
    existing = ak_find_provider(LDAP_OUTPOST_NAME)
    if existing:
        return existing
    body = {"name": LDAP_OUTPOST_NAME, "base_dn": LDAP_BASE_DN}
    auth_flow = ak_flow_pk(LDAP_BIND_FLOW_SLUG)
    inv_flow = ak_flow_pk(LDAP_INVALIDATION_FLOW_SLUG)
    if auth_flow:
        body["authorization_flow"] = auth_flow
    if inv_flow:
        body["invalidation_flow"] = inv_flow
    status, _, j = ak_request("POST", "/providers/ldap/", body=body)
    if status not in (200, 201):
        raise RuntimeError(f"LDAP provider creation failed ({status})")
    return j


def ak_find_application(slug: str):
    # Same as ak_find_provider: the ?slug= filter is ignored by some
    # Authentik versions, so match client-side by exact slug.
    status, _, j = ak_request("GET", "/core/applications/", params={"page_size": 200})
    if status == 200 and isinstance(j, dict):
        for app in j.get("results", []):
            if app.get("slug") == slug:
                return app
    return None


def ak_ensure_application(provider_pk: str) -> dict:
    existing = ak_find_application(LDAP_APP_SLUG)
    if existing:
        return existing
    status, _, j = ak_request("POST", "/core/applications/", body={
        "name": "Jellyfin LDAP", "slug": LDAP_APP_SLUG,
        "backchannel_providers": [str(provider_pk)]})
    if status not in (200, 201):
        raise RuntimeError(f"application creation failed ({status})")
    return j


def ak_find_outpost(name: str):
    # The ?name= filter is ignored by some Authentik versions (it returns
    # every outpost, including the embedded one), so match client-side by
    # exact name - otherwise the LDAP outpost would never be created.
    status, _, j = ak_request("GET", "/outposts/instances/", params={"page_size": 200})
    if status == 200 and isinstance(j, dict):
        for outpost in j.get("results", []):
            if outpost.get("name") == name:
                return outpost
    return None


def ak_ensure_outpost(provider_pk: str) -> dict:
    existing = ak_find_outpost(LDAP_OUTPOST_NAME)
    if existing:
        return existing
    status, _, j = ak_request("POST", "/outposts/instances/", body={
        "name": LDAP_OUTPOST_NAME, "type": "ldap",
        "providers": [str(provider_pk)],
        "config": {"authentik_host": AUTHENTIK_BASE_URL,
                    "authentik_host_insecure": True}})
    if status not in (200, 201):
        raise RuntimeError(f"LDAP outpost creation failed ({status})")
    return j


def ak_ensure_role(name: str) -> dict:
    status, _, j = ak_request("GET", "/rbac/roles/", params={"name": name})
    if status == 200 and isinstance(j, dict) and j.get("results"):
        return j["results"][0]
    status, _, j = ak_request("POST", "/rbac/roles/", body={"name": name})
    if status not in (200, 201):
        raise RuntimeError(f"role creation failed ({status})")
    return j


def ak_role_assign_permission(role_pk, permission, model=None, object_pk=None) -> bool:
    body = {"permissions": [permission]}
    if model and object_pk:
        body["model"] = model
        body["object_pk"] = str(object_pk)
    status, _, _ = ak_request(
        "POST", f"/rbac/permissions/assigned_by_roles/{role_pk}/assign/", body=body)
    return status in (200, 201, 204)


@arrived("authentik ldap provisioning")
def configure_authentik_ldap():
    """Idempotently provision the LDAP provider/outpost for Jellyfin logins.

    This used to live in billing-api; with Magnate now the source billing
    platform, monarch-init owns it so fresh installs stay self-wiring.
    """
    _log("--- Authentik LDAP outpost ---")
    if not AUTHENTIK_BASE_URL or not AUTHENTIK_BOOTSTRAP_TOKEN:
        _log("WARNING: Authentik not configured - skipping LDAP provisioning.")
        return False
    # Bounded, and it names the address it tried. wait_for() defaults to a 900s
    # window and _http() waits 30s per connect, so a base URL nothing answers
    # (this deployment carried http://<lan-ip>:9000, and Authentik's :9000 is
    # not published on the LAN - only the public https door is) spent the full
    # fifteen minutes retrying and starved every step scheduled after it.
    if not wait_for(AUTHENTIK_BASE_URL, "/-/health/ready/", "Authentik",
                    timeout=120):
        _log(f"WARNING: {AUTHENTIK_BASE_URL}/-/health/ready/ never answered - "
             "skipping LDAP provisioning. AUTHENTIK_BASE_URL has to be the "
             "public https door (e.g. https://auth.innotel.us); the core's "
             ":9000 port is not reachable from the compose network.")
        return False

    bind = ak_ensure_bind_user(LDAP_BIND_USER)
    bind_pk = bind.get("user_pk") or bind.get("pk")
    # The password LDAP clients (Jellyfin plugin, ldapsearch, ...) bind with.
    ak_request("POST", f"/core/users/{bind_pk}/set_password/",
               body={"password": LDAP_BIND_TOKEN})

    provider = ak_ensure_ldap_provider()
    provider_pk = provider.get("pk")
    ak_ensure_application(provider_pk)

    outpost = ak_ensure_outpost(provider_pk)
    outpost_pk = outpost.get("pk")
    # The outpost's own API token (auto-created with the outpost) is pinned
    # to the value the `authentik-ldap` container uses as AUTHENTIK_TOKEN.
    ak_ensure_token(f"ak-outpost-{outpost_pk}-api", None, LDAP_OUTPOST_TOKEN,
                    "LDAP outpost API token (monarch stack)", intent="api")

    granted, grant_msg = ak_grant_ldap_search(bind, provider_pk)
    if not granted:
        _log(f"WARNING: {grant_msg}")

    admin_group = ak_group(LDAP_ADMIN_GROUP)
    _log(f"LDAP provisioning OK: provider={provider_pk} outpost={outpost_pk} "
         f"bind={LDAP_BIND_USER} group={LDAP_BIND_GROUP} "
         f"admin_group={admin_group.get('name')}")
    _results["authentik-ldap"] = "configured"
    return True


# ---------------------------------------------------------------------------
# Jellyfin
# ---------------------------------------------------------------------------




def jellyfin_wizard_pending(timeout=600) -> bool:
    """Is the first-run wizard pending? Polls until the state is DEFINITIVE.

    During early boot Jellyfin answers HTTP before the /Startup endpoints are
    mounted and before system.xml has been fully written, so a single probe
    can misread "still starting up" as "wizard completed" (public info can
    lack the StartupWizardCompleted field entirely) - which made init skip the
    wizard on a genuinely fresh boot, fail to log in, and then hit a dead-end
    zombie state. Poll until we can tell for sure:
      * /Startup/Configuration answers 200      -> wizard IS pending
      * /System/Info/Public reports completed   -> wizard is DONE
    Anything else (connection refused, 4xx/5xx, missing field) means Jellyfin
    is not done starting up yet - keep waiting.
    """
    deadline = time.time() + timeout
    saw_pending = False
    while time.time() < deadline:
        # /Startup/Configuration answers 200 only while the wizard is pending
        # AND the setup endpoints are mounted - i.e. ready for our flow.
        status, _, _ = _http(JELLYFIN_BASE, "/Startup/Configuration")
        if status == 200:
            return True
        status, _, j = _http(JELLYFIN_BASE, "/System/Info/Public")
        if status == 200 and isinstance(j, dict):
            flag = j.get("StartupWizardCompleted")
            if flag is False:
                saw_pending = True  # wizard pending, endpoints still mounting
            elif flag is True:
                return False  # definitively completed - nothing to run
        time.sleep(5)
    # Timed out: only treat it as "done" if we never saw the wizard pending;
    # otherwise report pending so the caller attempts the setup flow again.
    return saw_pending


def jellyfin_user_count() -> int:
    """Number of users in Jellyfin's own DB (0 => broken first-run state)."""
    try:
        conn = sqlite3.connect(f"{APPDATA}/jellyfin/data/data/jellyfin.db")
        try:
            row = conn.execute("SELECT COUNT(*) FROM Users").fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()
    except Exception:
        return -1  # unknown - don't guess


def jellyfin_reset_wizard_flag() -> bool:
    """Flip IsStartupWizardCompleted back to false in system.xml.

    Jellyfin >= 10.11 only creates its default admin through the startup
    wizard, so a "completed" wizard with zero users is a dead end: the
    /Startup endpoints 401 and there is no other way in. Resetting the flag
    makes the wizard re-run on the next container start.
    """
    path = f"{APPDATA}/jellyfin/system.xml"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        _log(f"WARNING: could not read {path} to reset the wizard flag: {exc}")
        return False
    new_text = re.sub(
        r"<IsStartupWizardCompleted>\s*true\s*</IsStartupWizardCompleted>",
        "<IsStartupWizardCompleted>false</IsStartupWizardCompleted>",
        text,
        flags=re.IGNORECASE,
    )
    if new_text == text:
        return False
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new_text)
    except OSError as exc:
        _log(f"WARNING: could not write {path} to reset the wizard flag: {exc}")
        return False
    try:
        ensure_owner(path)
    except Exception:
        pass
    return True


@arrived("jellyfin setup")
def jellyfin_admin_permissions() -> dict[str, bool]:
    """The policy flags a member of the admin group holds.

    Read from OIDC_ROLE_MAPPINGS rather than restated, so the account this is
    applied to and the account that logs in through the provider cannot drift.
    """
    for mapping in OIDC_ROLE_MAPPINGS:
        if mapping.get("role") == LDAP_ADMIN_GROUP:
            return {
                "EnableContentDeletion": mapping.get("content_deletion") == "true",
                "EnableLiveTvManagement": mapping.get("live_tv_management") == "true",
            }
    return {}


def jellyfin_ensure_admin_permissions(token) -> bool:
    """Give the local admin the rights the group mapping only grants on login.

    The OIDC plugin applies the role mapping when a user *logs in through the
    provider*, so it never reaches `MONARCH_USERNAME` - a local account, and the
    one an operator uses to run the DVR. Without `EnableLiveTvManagement`
    Jellyfin offers no way to delete a recording, so the Recordings library only
    ever grows and the fix is a shell on the host.

    `POST /Users/{id}/Policy` replaces the whole policy rather than merging into
    it, so this reads the policy, folds the flags in, and writes it back - and
    leaves it alone when it already agrees.
    """
    wanted = jellyfin_admin_permissions()
    if not wanted:
        return False
    status, _, users = _http(JELLYFIN_BASE, "/Users", headers=jellyfin_headers(token))
    if status != 200 or not isinstance(users, list):
        _issues.append(f"Jellyfin: could not list users to check the admin policy (HTTP {status})")
        return False
    admin = next((user for user in users if user.get("Name") == USER), None)
    if admin is None:
        _issues.append(f"Jellyfin: no account named '{USER}' to grant the admin rights to")
        return False
    policy = dict(admin.get("Policy") or {})
    missing = {name: value for name, value in wanted.items() if policy.get(name) != value}
    if not missing:
        _log(f"Jellyfin: '{USER}' already holds the admin rights - policy left alone")
        return True
    policy.update(missing)
    status, _, _ = _http(JELLYFIN_BASE, f"/Users/{admin['Id']}/Policy", method="POST",
                         body=policy, headers=jellyfin_headers(token))
    if status in (200, 204):
        _log(f"Jellyfin: gave '{USER}' " + ", ".join(sorted(missing)))
        return True
    _issues.append(f"Jellyfin: could not set the admin policy on '{USER}' (HTTP {status})")
    return False


def jellyfin_gateway_entries() -> list[str]:
    """The SSO gateway as Jellyfin should know it: its name, then its address.

    Both spellings are deliberate. Jellyfin resolves every entry at *startup*
    and accepts an IP, a CIDR subnet or a hostname, so the name is what survives
    a recreated gateway (docker DNS resolves it again on the next restart) and
    the address is what keeps the gateway trusted when that restart happens
    while the name is unresolvable.
    """
    entries = [JELLYFIN_SSO_GATEWAY]
    try:
        infos = socket.getaddrinfo(JELLYFIN_SSO_GATEWAY, None, socket.AF_INET)
    except OSError as exc:
        _log(f"WARNING: {JELLYFIN_SSO_GATEWAY} does not resolve from here ({exc}) - "
             "recording the name only")
        return entries
    for info in infos:
        addr = info[4][0]
        if addr not in entries:
            entries.append(addr)
    return entries


def jellyfin_prune_proxies(known: list[str], entries: list[str]) -> tuple[list[str], list[str]]:
    """(keep, drop) for a Known proxies list that has outlived some gateways.

    Only addresses inside the container pool are ever dropped, and only when the
    gateway does not hold them now. A name, a CIDR or an address outside the pool
    is an operator's own entry - Jellyfin parses an entry as an IP, a subnet *or*
    a hostname - so it is kept exactly as written. That distinction is what makes
    the prune safe to run on every boot: the entry that has to go is the one that
    named a container which no longer exists, and nothing else looks like it.
    """
    keep: list[str] = []
    drop: list[str] = []
    current = set(entries)
    for entry in known:
        text = str(entry).strip()
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            keep.append(entry)
            continue
        if address in JELLYFIN_CONTAINER_SUBNET and text not in current:
            drop.append(text)
        else:
            keep.append(entry)
    return keep, drop


def jellyfin_ensure_known_proxies(token) -> bool:
    """Wire the two network settings a proxied Jellyfin gets wrong by default.

    **Known proxies.** Jellyfin honours `X-Forwarded-Proto` only from a caller in
    this list, and with the list empty it forwards nothing at all; the OIDC
    plugin builds its start URL from the request scheme, so the login page - and
    `/sso/OIDC/Providers`, which is how a native client discovers the provider -
    advertised an `http://` URL on a name that serves https only. The list is
    read at startup, so a change is reported rather than followed by a restart
    (the same call this repo makes for a plugin install), and
    `scripts/verify-sso.py` is what proves the result from the outside. The list
    also *accumulates*: every recreated gateway added an address and nothing ever
    removed one, so it is pruned to the gateway this run actually has.

    **The published address.** `GET /System/Info/Public` carries a `LocalAddress`
    that native clients keep and re-dial. Auto-detected in this container it is
    the bridge address on an unpublished port, so a client reconnects to nothing
    while the server is healthy on the name it was given - which is exactly the
    "unable to connect to server" a Fire TV reported. `JELLYFIN_PUBLIC_URL` is
    the catch-all entry, so a client that arrived over the public name is handed
    the public name back.
    """
    status, _, config = _http(JELLYFIN_BASE, "/System/Configuration/network",
                              headers=jellyfin_headers(token))
    if status != 200 or not isinstance(config, dict):
        _issues.append("Jellyfin: could not read the network configuration "
                       f"(HTTP {status}) - the SSO gateway is not a known proxy, so "
                       "the login page advertises an http:// sign-in URL")
        return False

    entries = jellyfin_gateway_entries()
    known = list(config.get("KnownProxies") or [])
    kept, dropped = jellyfin_prune_proxies(known, entries)
    missing = [entry for entry in entries if entry not in kept]
    config["KnownProxies"] = kept + missing

    published = f"0.0.0.0/0={JELLYFIN_PUBLIC_URL}"
    subnets = [str(entry) for entry in (config.get("PublishedServerUriBySubnet") or [])]
    republish = config.get("EnablePublishedServerUriByRequest") is not True
    if published not in subnets:
        # Appended, never replaced: another subnet mapping is a deliberate entry
        # and the catch-all is the only one this deployment adds.
        subnets = subnets + [published]
        republish = True
    config["EnablePublishedServerUriByRequest"] = True
    config["PublishedServerUriBySubnet"] = subnets

    if not (missing or dropped or republish):
        _log(f"Jellyfin: the SSO gateway is a known proxy and {JELLYFIN_PUBLIC_URL} "
             "is the address clients are published - nothing to write")
        return True

    status, _, _ = _http(JELLYFIN_BASE, "/System/Configuration/network",
                         method="POST", body=config, headers=jellyfin_headers(token))
    if status not in (200, 204):
        _issues.append("Jellyfin: could not record the SSO gateway as a known proxy, "
                       f"or the published address, (HTTP {status}) - the login page "
                       "keeps advertising an http:// sign-in URL that an app cannot "
                       "follow, and clients keep being handed an address they cannot "
                       "dial")
        return False

    if dropped:
        _log(f"Jellyfin: dropped {', '.join(dropped)} from Known proxies - "
             "container addresses from an earlier gateway, which nothing holds now")
    if missing:
        _log(f"Jellyfin: recorded {', '.join(missing)} as a known proxy")
    if republish:
        _log(f"Jellyfin: clients are published {JELLYFIN_PUBLIC_URL}")

    if missing:
        _issues.append(
            "Jellyfin: the SSO gateway was added to Known proxies - restart the jellyfin "
            "container, or the login page keeps advertising an http:// sign-in URL that "
            "an app's webview cannot follow (scripts/verify-sso.py asserts the https one)"
        )
    elif dropped:
        _issues.append(
            "Jellyfin: stale gateway addresses were dropped from Known proxies - restart "
            "the jellyfin container so it reads the list it now trusts"
        )
    return True


def configure_jellyfin():
    _log("--- Jellyfin ---")
    if not wait_for(JELLYFIN_BASE, "/System/Info/Public", "Jellyfin"):
        return False

    os.makedirs(INIT_DIR, exist_ok=True)
    try:
        ensure_owner(INIT_DIR)
    except Exception:
        pass

    if not jellyfin_wizard_pending():
        _log("Jellyfin wizard already completed - reusing existing admin.")
    else:
        _log("Completing the Jellyfin first-run wizard...")
        # Jellyfin >= 10.11: POST /Startup/User only renames/sets the password
        # on the FIRST existing user and 404s when none exists. The default
        # user is created by GET /Startup/User (via UserManager.Initialize).
        # Calling Complete without it yields a wizard marked done with zero
        # users and no way to log in - so create the user first and check
        # every step's status.
        st, _, j = _http(JELLYFIN_BASE, "/Startup/User", method="GET")
        if st != 200 or not (isinstance(j, dict) and j.get("Name")):
            _issues.append("Jellyfin: could not create the initial admin user "
                           f"(GET /Startup/User -> HTTP {st}) - wizard NOT completed.")
            _log("WARNING: Jellyfin initial user could not be created - wizard NOT completed.")
            return False
        _log(f"Jellyfin: initial user '{j['Name']}' created - renaming to '{USER}'.")
        st, _, _ = _http(JELLYFIN_BASE, "/Startup/Configuration", method="POST", body={})
        if st not in (200, 204):
            _log(f"WARNING: /Startup/Configuration -> HTTP {st} (continuing)")
        st, _, _ = _http(JELLYFIN_BASE, "/Startup/User", method="POST",
                         body={"Name": USER, "Password": PASS})
        if st not in (200, 204):
            _issues.append(f"Jellyfin: could not set admin credentials (POST /Startup/User -> HTTP {st})")
            _log("WARNING: Jellyfin admin credentials not applied - wizard NOT completed.")
            return False
        st, _, _ = _http(JELLYFIN_BASE, "/Startup/Complete", method="POST", body={})
        if st not in (200, 204):
            _issues.append(f"Jellyfin: wizard completion failed (POST /Startup/Complete -> HTTP {st})")
            _log("WARNING: Jellyfin wizard completion failed.")
            return False
        time.sleep(3)

    # Log in and keep the admin token as the de-facto API key. Right after
    # the wizard is completed Jellyfin restarts itself (setup mode -> normal),
    # so on a slow first boot AuthenticateByName can 401 for a few seconds -
    # wait for the server to settle, then retry the login a few times.
    auth_header = (
        'MediaBrowser Client="Monarch Init", Device="Linux", '
        'DeviceId="monarch-init-001", Version="1.0.0"'
    )
    token = None
    for attempt in range(6):
        if attempt:
            time.sleep(10)
        status, text, j = _http(
            JELLYFIN_BASE, "/Users/AuthenticateByName", method="POST",
            body={"Username": USER, "Pw": PASS},
            # The pinned v12 build reads the MediaBrowser header from
            # `Authorization`; `X-Emby-Authorization` is rejected with HTTP 400
            # ("Value cannot be null. (Parameter 'request.App')").
            headers={"Authorization": auth_header},
        )
        if status in (200, 201) and isinstance(j, dict) and j.get("AccessToken"):
            token = j["AccessToken"]
            break
        _log(f"Jellyfin login attempt {attempt + 1}/6 -> HTTP {status} (server may still be settling after the wizard)")
    if not token:
        # A wizard marked complete with zero users is a dead end: reset the
        # flag so the next Jellyfin start re-runs the first-run wizard (and
        # our flow above creates the admin). If the flag is ALREADY false the
        # wizard is genuinely pending - Jellyfin just needs a restart so the
        # pending wizard re-runs and creates the admin.
        if jellyfin_user_count() == 0:
            if jellyfin_reset_wizard_flag():
                _issues.append(
                    "Jellyfin had no users while the wizard was marked complete - "
                    "reset IsStartupWizardCompleted in system.xml. Restart the "
                    "jellyfin container, then re-run monarch-init to create the "
                    "admin user and export JELLYFIN_API_KEY."
                )
                _log("WARNING: Jellyfin zombie state (0 users, wizard complete) - "
                     "wizard flag reset; restart jellyfin and re-run monarch-init.")
            else:
                # The flag was already false: no reset needed, the wizard is
                # simply pending. A Jellyfin restart makes the pending wizard
                # create the admin user, after which re-running init logs in.
                _issues.append(
                    "Jellyfin has no users and the first-run wizard did not "
                    "create the admin (login was denied). Restart the jellyfin "
                    "container so the pending wizard runs, then re-run "
                    "monarch-init."
                )
                _log("WARNING: Jellyfin has 0 users but the wizard flag is already "
                     "false - restart jellyfin so the pending wizard runs, then "
                     "re-run monarch-init.")
        else:
            _issues.append("Could not log in to Jellyfin with the shared credentials "
                           "(run scripts/jellyfin-admin-password.py --set to re-align the "
                           "local admin password with MONARCH_PASSWORD, then re-run "
                           "monarch-init)")
            _log("WARNING: Jellyfin login failed - export the Jellyfin API key manually.")
        return False

    # The credential Monarch's services read. Export the DURABLE API key, not the
    # session token above: a password change revokes every session token the
    # admin holds (that is how this file went stale once, taking monarch-recs,
    # monarch-health and magnate-entitlements with it). scripts/jellyfin-admin-
    # password.py uses the same key name, so a first boot and a repair converge
    # on one key instead of stacking a new one per run.
    api_key = jellyfin_ensure_api_key(token)
    if api_key:
        token = api_key
    else:
        _log("WARNING: no durable Jellyfin API key - falling back to the session "
             "token, which the next password change will revoke.")
    key_file = os.path.join(INIT_DIR, "jellyfin-api-key.txt")
    with open(key_file, "w", encoding="utf-8") as fh:
        fh.write(token)
    ensure_owner(key_file)
    _log("Exported Jellyfin admin credential -> " + key_file)
    _log("Set JELLYFIN_API_KEY in .env to the contents of that file (used by the "
         "subscription platform). It is a durable API key; run "
         "scripts/jellyfin-admin-password.py --set to mint or refresh it on an "
         "existing install.")

    # Add the media libraries (read-only media mount is fine - metadata lives in
    # the Jellyfin config volume). Jellyfin >= 10.11 takes name, collectionType
    # and paths as query parameters; only LibraryOptions goes in the body.
    # Idempotency guard: skip libraries that already exist (name match).
    # Without this, every init run creates Movies2, TV Shows3, ... duplicates.
    status, _, existing = _http(
        JELLYFIN_BASE, "/Library/VirtualFolders", headers=jellyfin_headers(token))
    existing_names = (
        {v.get("Name") for v in existing}
        if status == 200 and isinstance(existing, list) else set()
    )
    for lib in JELLYFIN_LIBRARIES:
        if lib["name"] in existing_names:
            _log(f"Jellyfin library '{lib['name']}' already exists - skipping")
            continue
        qs = urllib.parse.urlencode({
            "name": lib["name"],
            "collectionType": lib["type"],
            "paths": lib["path"],
            "refreshLibrary": "false",
        })
        status, _, _ = _http(
            JELLYFIN_BASE, f"/Library/VirtualFolders?{qs}", method="POST",
            body={"LibraryOptions": {"EnableInternetProviders": True}},
            headers=jellyfin_headers(token),
        )
        if status in (200, 204):
            _log(f"Added Jellyfin library '{lib['name']}' -> {lib['path']}")
        else:
            _issues.append(f"Jellyfin library '{lib['name']}' could not be added (HTTP {status})")

    jellyfin_ensure_admin_permissions(token)
    jellyfin_ensure_known_proxies(token)

    _results["jellyfin"] = "configured"
    return True


# ---------------------------------------------------------------------------
# Jellyfin LDAP-Auth plugin (Authentik login gate)
# ---------------------------------------------------------------------------


def jellyfin_headers(token):
    """MediaBrowser Authorization header - the only spelling this build takes.

    The pinned v12 image answers 401 to `?api_key=` and `X-Emby-Token`; the
    MediaBrowser Authorization header is what works (scripts/magnate-entitlements.py
    uses the same one).
    """
    return {"Authorization": f"MediaBrowser Token={token}"}


def jellyfin_serving(token) -> bool:
    """Whether the WIRED Jellyfin is answering, not the boot-time setup server.

    This build starts in two phases: a setup host binds the port first (its log
    says `ServerSetupApp.SetupServer: Kestrel is listening`) and the real server
    follows ~25s later with `Core startup complete`. The setup host answers
    `/Users` with HTTP 503 - which is what `drift-check --check-apps` recorded
    while the server was booting - and it is the reason a plain "is anything
    listening" probe is not an answer to "is Jellyfin up".

    Two calls, because neither alone is enough: `/System/Info/Public` is public,
    so the setup host can satisfy it; `/Users` needs the server's user manager,
    so the setup host cannot. The token's own validity is deliberately not part
    of the test - a stale key answers 401, which is the wired server answering -
    so a host mid-restart is never judged by a credential it has not been asked
    about yet.
    """
    status, _, _ = _http(JELLYFIN_BASE, "/System/Info/Public")
    if status != 200:
        return False
    users, _, _ = _http(JELLYFIN_BASE, "/Users", headers=jellyfin_headers(token))
    return users in (200, 401, 403)


def wait_for_jellyfin_restart(desc, token, timeout=900, down_grace=25, interval=4):
    """Wait for Jellyfin to come back SERVING after `POST /System/Restart`.

    `wait_for` above is the wrong shape here, and the reason is in its own
    summary ("other statuses count as up"): `/System/Restart` answers while the
    process it is replacing is still serving, so a poll started immediately gets
    a healthy answer from the server that is about to disappear. init then
    finished wiring a Jellyfin that went down moments later and spent ~40s
    booting - which is how `drift-check --heal`, re-checking the instant init
    returned, came to report the libraries missing and the apps' API keys dead
    about a stack nothing was wrong with (measured on monarch, 2026-10-05
    00:04).

    A restart is therefore two observations, not one: the old process stops
    answering, and a server that can answer the *authenticated* endpoint starts.
    The first is bounded by `down_grace` - a restart that never visibly happens
    is not a reason to hang - and the second by `timeout`.
    """
    deadline = time.time() + timeout
    stop_grace = time.time() + down_grace

    went_down = False
    while time.time() < stop_grace:
        if not jellyfin_serving(token):
            # Confirmed twice, so a single hiccup is not read as the restart.
            time.sleep(interval)
            if not jellyfin_serving(token):
                went_down = True
                break
        time.sleep(interval)
    if not went_down:
        _log(f"NOTE: {desc}: the running process was still serving after "
             f"{down_grace}s - waiting for it to answer regardless")

    while time.time() < deadline:
        if jellyfin_serving(token):
            _log(f"{desc} is serving.")
            return True
        time.sleep(interval)
    _issues.append(f"{desc} never came back serving at {JELLYFIN_BASE}/Users")
    _log(f"WARNING: {desc} never came back serving at {JELLYFIN_BASE}/Users")
    return False


def jellyfin_ensure_api_key(token, name=None) -> str:
    """Return Jellyfin's durable API key called <name>, creating it if needed.

    API keys live in Jellyfin's own ApiKeys table and are not tied to the user's
    password, so - unlike the session token AuthenticateByName returns - they
    survive a password change. The name matches the one
    scripts/jellyfin-admin-password.py uses. Returns "" when the endpoints are
    unavailable, so the caller can fall back and still finish the run.
    """
    name = name or os.environ.get("JELLYFIN_API_KEY_NAME", "monarch-admin")

    def find():
        status, _, body = _http(JELLYFIN_BASE, "/Auth/Keys",
                                headers=jellyfin_headers(token))
        if status != 200 or not isinstance(body, dict):
            return ""
        for key in body.get("Items") or []:
            if key.get("AppName") == name and key.get("AccessToken"):
                return key["AccessToken"]
        return ""

    existing = find()
    if existing:
        _log(f"Jellyfin API key '{name}' already exists - reusing it")
        return existing
    status, _, _ = _http(
        JELLYFIN_BASE, "/Auth/Keys?app=" + urllib.parse.quote(name),
        method="POST", headers=jellyfin_headers(token))
    if status not in (200, 204):
        _log(f"WARNING: could not create the Jellyfin API key '{name}' (HTTP {status}).")
        return ""
    # The list endpoint lags the create on this build.
    for _ in range(5):
        created = find()
        if created:
            _log(f"Created Jellyfin API key '{name}'")
            return created
        time.sleep(1)
    _log(f"WARNING: created the Jellyfin API key '{name}' but could not read it back.")
    return ""


def jellyfin_plugin_installed(token) -> bool:
    """Whether Jellyfin has an LDAP auth plugin loaded.

    Matched on the name it reports, not on the folder it lives in: upstream calls
    it "LDAP-Auth" in its catalog entry and "LDAP Authentication" in its own
    meta.json, and the folder is Jellyfin's to name. Retired copies report
    `Superseded` and are not loaded, so they do not count as installed — the
    build itself is `scripts/jellyfin-plugin-pin.py`'s job, not this call's.
    """
    status, _, j = _http(JELLYFIN_BASE, "/Plugins", headers=jellyfin_headers(token))
    if status == 200 and isinstance(j, list):
        return any(p.get("Name") in LDAP_PLUGIN_NAMES
                   and p.get("Status") != "Superseded" for p in j)
    return False


def install_ldap_plugin_via_catalog(token) -> bool:
    """Try the official Jellyfin plugin catalog (best effort)."""
    repo = urllib.parse.quote(LDAP_PLUGIN_CATALOG_REPO, safe="")
    status, _, entries = _http(
        JELLYFIN_BASE, f"/Plugins/Repository?repositoryUrl={repo}",
        headers=jellyfin_headers(token))
    if status != 200 or not isinstance(entries, list):
        return False
    entry = next((e for e in entries if e.get("Name") in LDAP_PLUGIN_NAMES), None)
    if not entry:
        return False
    body = {"Name": entry.get("Name"), "Version": entry.get("Version"),
            "RepositoryUrl": LDAP_PLUGIN_CATALOG_REPO}
    status, _, _ = _http(
        JELLYFIN_BASE, f"/Plugins/Install?repositoryUrl={repo}", method="POST",
        body=body, headers=jellyfin_headers(token))
    return status in (200, 202, 204)


def install_ldap_plugin_via_pin() -> bool:
    """Fallback install: the pinned release, verified, into the pinned folder.

    The catalog is asked first because it is upstream's own distribution, but it
    is not trusted to pick the *build*: this is the path that used to fetch
    "GitHub's latest release" and, when that failed, leave whatever folder was
    there. That is how LDAP-Auth v23 ended up installed beside v24, which made
    every authentication return HTTP 500. The pin is one build, in one folder,
    checked before it is written.
    """
    return install_pinned_plugin(pin_for("ldap"))


def ldap_plugin_config_path() -> str:
    """Where the LDAP-Auth plugin reads its config from.

    Plugin configs live in {data}/plugins/configurations/ (same as the bundled
    TMDb/MusicBrainz configs), named after the assembly.
    """
    return os.path.join(APPDATA, "jellyfin", "data", "plugins", "configurations",
                        f"{LDAP_PLUGIN_NAME}.xml")


# The one element of this file the plugin owns rather than init: the Jellyfin
# accounts it has linked to LDAP identities.
LDAP_USERS_RE = re.compile(r"<LdapUsers\s*/>|<LdapUsers>.*?</LdapUsers>", re.S)
# Elements whose contents are the plugin's business, so a comparison of managed
# values must not read them as drift - the plugin adds a `<LdapUser>` record every
# time somebody signs in over LDAP.
PLUGIN_OWNED_TAGS = {"LdapUsers"}


def plugin_owns(path: str) -> bool:
    """Whether a `/Tag[i]/Tag[i]` path sits inside an element the plugin owns."""
    return any(segment.split("[", 1)[0] in PLUGIN_OWNED_TAGS
               for segment in path.split("/") if segment)


def plugin_config_values(xml: str) -> dict:
    """Every value in a plugin config, by element path, or `{}` if it will not parse.

    Deep, not just the root's children: the OIDC config keeps the client secret
    two levels down (`/Providers/OidcProviderConfig/ClientSecret`), so a shallow
    map would not notice a rotation - and a rotated secret that is written but
    never loaded looks configured and is not. Repeated siblings are kept apart by
    index (`/RoleMappings/RoleMapping[1]`), so a change to one mapping is not
    hidden by the next.

    Compared instead of the file's bytes, because these files are shared with the
    plugin that owns them: the LDAP plugin keeps its linked accounts in
    `<LdapUsers>` and rewrites the whole file in its own shape (including an
    `encoding="utf-8"` XML declaration) as soon as it has linked one. A byte
    comparison therefore reported a change on **every** run - so `needs_restart`
    was always true and `monarch-init` restarted Jellyfin, ~40s of outage and the
    503 window `drift-check` used to read, whether or not anything init manages
    had moved. Measured on monarch 2026-10-06: every managed value identical, and
    the run restarted Jellyfin anyway. `PLUGIN_OWNED_TAGS` is what keeps the deep
    comparison from counting the plugin's own bookkeeping as a change.
    """
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return {}
    values: dict[str, str] = {}

    def walk(node: ET.Element, path: str) -> None:
        for index, child in enumerate(node):
            here = f"{path}/{child.tag}[{index}]"
            values[here] = (child.text or "").strip()
            walk(child, here)

    walk(root, "")
    return {path: value for path, value in values.items()
            if not plugin_owns(path)}


def plugin_config_changed(previous: str | None, xml: str) -> bool:
    """Whether a value init MANAGES moved - not whether the file differs."""
    if previous is None:
        return True
    return plugin_config_values(previous) != plugin_config_values(xml)


def read_plugin_config(path: str) -> str | None:
    """A plugin config file as it stands, or None when it is not there."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def write_plugin_config(path: str, xml: str) -> None:
    """Write a plugin config file and hand it to the uid Jellyfin runs as."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(xml)
    try:
        ensure_owner(path)
    except Exception:
        pass


def apply_plugin_config(path: str, xml: str, previous: str | None, label: str) -> bool:
    """Write `xml` only when the values init manages moved. True when it wrote.

    A write is not free and not harmless: Jellyfin re-reads a plugin config only
    at startup, so the caller restarts it for a write, and both of these files are
    shared with the plugin that owns them - writing one that already says what this
    deployment sets is a ~40s outage for nothing, and it hands the plugin a file in
    init's shape to rewrite again.
    """
    if not plugin_config_changed(previous, xml):
        _log(f"{label} plugin config already says what this deployment sets - left as is")
        return False
    write_plugin_config(path, xml)
    _log(f"{label} plugin config written -> {path}")
    return True


def render_ldap_plugin_config(existing: str | None = None) -> str:
    """The LDAP-Auth plugin config for this deployment, as text.

    `existing` is the file as it stands, so the plugin's own `<LdapUsers>` - the
    Jellyfin accounts it has linked to LDAP identities - can be carried across
    rather than overwritten with the empty element the template holds. Those links
    are the plugin's, and dropping them is not init's to do; carrying them is also
    the other half of `plugin_config_changed` settling.
    """
    bind_dn = f"cn={LDAP_BIND_USER},ou=users,{LDAP_BASE_DN}"
    search_filter = f"(memberOf=cn={LDAP_BIND_GROUP},ou=groups,{LDAP_BASE_DN})"
    admin_filter = f"(memberOf=cn={LDAP_ADMIN_GROUP},ou=groups,{LDAP_BASE_DN})"
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<PluginConfiguration xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
  <LdapUsers />
  <LdapServer>{LDAP_SERVER}</LdapServer>
  <LdapPort>{LDAP_PORT}</LdapPort>
  <UseSsl>false</UseSsl>
  <UseStartTls>false</UseStartTls>
  <SkipSslVerify>false</SkipSslVerify>
  <LdapBindUser>{bind_dn}</LdapBindUser>
  <LdapBindPassword>{LDAP_BIND_TOKEN}</LdapBindPassword>
  <LdapBaseDn>{LDAP_BASE_DN}</LdapBaseDn>
  <LdapSearchFilter>{search_filter}</LdapSearchFilter>
  <LdapAdminBaseDn />
  <LdapAdminFilter>{admin_filter}</LdapAdminFilter>
  <EnableLdapAdminFilterMemberUid>false</EnableLdapAdminFilterMemberUid>
  <LdapSearchAttributes>uid, cn, mail, displayName</LdapSearchAttributes>
  <LdapClientCertPath />
  <LdapClientKeyPath />
  <LdapRootCaPath />
  <CreateUsersFromLdap>true</CreateUsersFromLdap>
  <AllowPassChange>false</AllowPassChange>
  <LdapUidAttribute>uid</LdapUidAttribute>
  <LdapUsernameAttribute>cn</LdapUsernameAttribute>
  <LdapPasswordAttribute>userPassword</LdapPasswordAttribute>
  <EnableLdapProfileImageSync>false</EnableLdapProfileImageSync>
  <RemoveImagesNotInLdap>false</RemoveImagesNotInLdap>
  <LdapProfileImageAttribute>jpegphoto</LdapProfileImageAttribute>
  <LdapProfileImageFormat>Default</LdapProfileImageFormat>
  <EnableAllFolders>true</EnableAllFolders>
  <EnabledFolders />
  <PasswordResetUrl>{LDAP_PUBLIC_URL}/if/user/</PasswordResetUrl>
</PluginConfiguration>
"""
    carried = LDAP_USERS_RE.search(existing or "")
    if carried:
        xml = LDAP_USERS_RE.sub(lambda _match: carried.group(0), xml, count=1)
    return xml


# ---------------------------------------------------------------------------
# Jellyfin OIDC plugin (the SSO button on Jellyfin's own login page)
#
# Two halves have to agree, and both are written here from the deployment's own
# values: the plugin binary (pinned in init/jellyfin-plugins.json) and its config
# (the provider, this zone's client id/secret, and the group -> library mappings). They fail in opposite-looking ways - a config with no Authority
# renders a button that dies inside Authentik, and a provider that never got the
# callback dies at the redirect with `redirect_uri does not match` - so
# `scripts/jellyfin-oidc-sso.py` judges both afterwards, in drift-check.
# ---------------------------------------------------------------------------

def load_plugin_pins() -> list[dict]:
    """Every pinned plugin, as init/jellyfin-plugins.json records it."""
    with open(PLUGIN_PINS_FILE, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    plugins = payload.get("plugins") if isinstance(payload, dict) else payload
    if not isinstance(plugins, list) or not plugins:
        raise ValueError(f"{PLUGIN_PINS_FILE} pins no plugins")
    for pin in plugins:
        for key in ("name", "asset", "asset_sha256", "assembly", "assembly_sha256",
                    "plugin_dir"):
            if not pin.get(key):
                raise ValueError(f"{PLUGIN_PINS_FILE} does not pin {key!r} for "
                                 f"{pin.get('name') or '(unnamed plugin)'}")
    return plugins


def pin_for(name: str) -> dict:
    """One pin by name."""
    pins = load_plugin_pins()
    for pin in pins:
        if pin["name"] == name:
            return pin
    raise ValueError(f"no plugin pin named {name!r} in {PLUGIN_PINS_FILE} "
                     f"(have: {', '.join(p['name'] for p in pins)})")


def plugins_dir() -> str:
    return os.path.join(APPDATA, "jellyfin", "data", "plugins")


def pinned_plugin_state(pin: dict) -> str:
    """'ok' | 'missing' | 'stale' | 'duplicate'.

    Matched on the pinned hash, not on the file existing: a plugin folder left
    behind by an older build still shows up in Jellyfin's plugin list, so "there
    is a .dll" is not the question the deployment needs answered. A second
    non-retired copy is its own answer — Jellyfin loads every folder that carries
    the assembly, and one auth plugin loaded twice fails every authentication.
    """
    import hashlib
    root = plugins_dir()
    found = []
    for entry in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        folder = os.path.join(root, entry)
        if not os.path.isdir(folder) or "superseded" in entry:
            continue
        if os.path.isfile(os.path.join(folder, pin["assembly"])):
            found.append(os.path.join(folder, pin["assembly"]))
    if not found:
        return "missing"
    if len(found) > 1:
        return "duplicate"
    digest = hashlib.sha256()
    with open(found[0], "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return "ok" if digest.hexdigest() == pin["assembly_sha256"] else "stale"


def install_pinned_plugin(pin: dict) -> bool:
    """Read one pinned zip (a release URL, or the bundled artifact), verify BOTH hashes, extract it.

    The zip's hash is checked and so is the assembly inside it: the assembly is
    what Jellyfin loads, and a zip that hashes correctly but carries a different
    build is exactly the swap nobody writes down.

    A pin with `asset_path` names a zip committed beside the pin file (the OIDC
    plugin, rebuilt for Jellyfin 12 because upstream has no 12.0 release); the
    path is resolved against the pin file's own directory.
    """
    import hashlib
    url = os.environ.get("JELLYFIN_PLUGIN_URL") or pin.get("release_url")
    blob = None
    if not url and pin.get("asset_path"):
        local = os.path.join(os.path.dirname(PLUGIN_PINS_FILE), pin["asset_path"])
        _log(f"Reading the bundled {pin['name']} plugin {pin.get('tag', '')} from {local}")
        try:
            with open(local, "rb") as fh:
                blob = fh.read()
        except OSError as exc:
            _log(f"WARNING: could not read the bundled {pin['name']} plugin at "
                 f"{local}: {exc}")
            return False
    if blob is None:
        if not url:
            url = (f"https://github.com/{pin['repo']}/releases/download/{pin['tag']}/"
                   f"{pin['asset']}")
        _log(f"Fetching the {pin['name']} plugin {pin.get('tag', '')} from {url}")
        try:
            with urllib.request.urlopen(url, timeout=120) as resp:
                blob = resp.read()
        except Exception as exc:  # noqa: BLE001
            _log(f"WARNING: could not download the {pin['name']} plugin: {exc}")
            return False
    if pin.get("asset_bytes") and len(blob) != int(pin["asset_bytes"]):
        _log(f"WARNING: {pin['asset']} is {len(blob)} bytes, the pin says "
             f"{pin['asset_bytes']} - not installing it.")
        return False
    digest = hashlib.sha256(blob).hexdigest()
    if digest != pin["asset_sha256"]:
        _log(f"WARNING: {pin['asset']} hashes to {digest}, the pin says "
             f"{pin['asset_sha256']} - not installing it.")
        return False

    plugin_dir = os.path.join(plugins_dir(), pin["plugin_dir"])
    os.makedirs(plugin_dir, exist_ok=True)
    tmp = os.path.join(plugin_dir, pin["asset"])
    try:
        with open(tmp, "wb") as fh:
            fh.write(blob)
        with zipfile.ZipFile(tmp) as zf:
            members = [n for n in zf.namelist() if n.endswith(pin["assembly"])]
            if not members:
                _log(f"WARNING: {pin['asset']} does not contain {pin['assembly']}.")
                return False
            inner = hashlib.sha256(zf.read(members[0])).hexdigest()
            if inner != pin["assembly_sha256"]:
                _log(f"WARNING: the {pin['assembly']} inside {pin['asset']} is not the "
                     "pinned build - not installing it.")
                return False
            zf.extractall(plugin_dir)
        os.remove(tmp)
        # Jellyfin runs as uid/gid 1000, and a plugin it cannot read is a plugin
        # it does not load.
        for root, _dirs, files in os.walk(plugin_dir):
            for name in files:
                ensure_owner(os.path.join(root, name))
            ensure_owner(root)
        return True
    except Exception as exc:  # noqa: BLE001
        _log(f"WARNING: {pin['name']} plugin extract failed: {exc}")
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def oidc_plugin_config_path() -> str:
    """Where the OIDC plugin reads its provider config from."""
    return os.path.join(plugins_dir(), "configurations", OIDC_PLUGIN_CONFIG)


def render_oidc_plugin_config() -> str:
    """The OIDC plugin config (providers + group mappings), as text.

    Rendered, not written, and the caller writes it only when the values here
    moved: Jellyfin re-reads this file only on a restart, so a rotated client
    secret that is written but never loaded looks configured and is not - and a
    write on every run is a restart (and ~40s of Jellyfin outage) on every run.
    """
    authority = (f"{MONARCH_SSO_AUTHENTIK_BASE}"
                 f"/application/o/{MONARCH_SSO_APP}/")
    mappings = "\n".join(f"""    <RoleMapping>
      <RoleName>{m['role']}</RoleName>
      <IsAdmin>{m['is_admin']}</IsAdmin>
      <EnableAllLibraries>true</EnableAllLibraries>
      <LibraryIds />
      <LibraryNames />
      <EnableLiveTv>true</EnableLiveTv>
      <EnableLiveTvManagement>{m['live_tv_management']}</EnableLiveTvManagement>
      <EnableMediaPlayback>{m['media_playback']}</EnableMediaPlayback>
      <EnableRemoteAccess>true</EnableRemoteAccess>
      <EnableTranscoding>true</EnableTranscoding>
      <EnableContentDeletion>{m['content_deletion']}</EnableContentDeletion>
      <EnableCollectionManagement>{m['is_admin']}</EnableCollectionManagement>
      <EnableSubtitleManagement>{m['is_admin']}</EnableSubtitleManagement>
      <MaxParentalRating xsi:nil="true" />
      <Priority>{m['priority']}</Priority>
    </RoleMapping>""" for m in OIDC_ROLE_MAPPINGS)
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<PluginConfiguration xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
  <Providers>
    <OidcProviderConfig>
      <ProviderId>{OIDC_PROVIDER_ID}</ProviderId>
      <DisplayName>{OIDC_DISPLAY_NAME}</DisplayName>
      <Authority>{authority}</Authority>
      <ClientId>{MONARCH_SSO_CLIENT_ID}</ClientId>
      <ClientSecret>{MONARCH_SSO_CLIENT_SECRET}</ClientSecret>
      <Scopes>openid profile email groups</Scopes>
      <RoleClaim>groups</RoleClaim>
      <UsernameClaim>preferred_username</UsernameClaim>
      <DisplayNameClaim>name</DisplayNameClaim>
      <PictureClaim>picture</PictureClaim>
      <SyncProfileImage>true</SyncProfileImage>
      <Enabled>true</Enabled>
      <ButtonColor>{OIDC_BUTTON_COLOR}</ButtonColor>
      <ButtonIcon />
      <AdditionalParameters />
      <ServerBaseUrl>{MONARCH_SSO_SERVER_BASE_URL}</ServerBaseUrl>
    </OidcProviderConfig>
  </Providers>
  <RoleMappings>
{mappings}
  </RoleMappings>
  <DefaultProvider>{OIDC_PROVIDER_ID}</DefaultProvider>
</PluginConfiguration>
"""
    return xml


@arrived("jellyfin OIDC SSO")
def configure_jellyfin_oidc():
    _log("--- Jellyfin OIDC (SSO button on its own login page) ---")
    if not MONARCH_SSO_CLIENT_SECRET:
        _issues.append(
            "jellyfin-oidc: MONARCH_SSO_CLIENT_SECRET is not set in .env - the login "
            "page's Cerulean Authentik button cannot sign anyone in. It is the same "
            "client the media gateways use (Authentik application "
            f"'{MONARCH_SSO_APP}').")
        return False

    try:
        pin = pin_for("oidc")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        _issues.append(f"jellyfin-oidc: cannot read the plugin pins {PLUGIN_PINS_FILE} ({exc})")
        return False

    path = oidc_plugin_config_path()
    previous = read_plugin_config(path)
    xml = render_oidc_plugin_config()
    needs_restart = apply_plugin_config(path, xml, previous, "OIDC")

    state = pinned_plugin_state(pin)
    if state == "ok":
        _log(f"OIDC plugin {pin.get('version') or pin.get('tag')} already installed.")
    elif state == "duplicate":
        # Installing cannot fix this, and it is not cosmetic: Jellyfin loads
        # every folder that carries the assembly, and one auth plugin loaded
        # twice fails every authentication with HTTP 500.
        _issues.append(
            f"jellyfin-oidc: more than one installed plugin folder carries "
            f"{pin['assembly']} - Jellyfin loads all of them and logins fail with "
            "HTTP 500. Retire the older folder (rename it `….superseded-<date>`), "
            "then restart Jellyfin.")
        return False
    else:
        _log(f"OIDC plugin is {state} - installing {pin.get('tag')} "
             f"({pin['asset']}).")
        if not install_pinned_plugin(pin):
            _issues.append(
                f"jellyfin-oidc: could not install the pinned OIDC plugin "
                f"({pin['repo']} {pin.get('tag')}) - the login page will have no SSO "
                "button. Fetch/verify it with "
                "scripts/jellyfin-plugin-pin.py --install --plugin oidc.")
            return False
        needs_restart = True
        _log(f"OIDC plugin installed ({pin['assembly']} into {pin['plugin_dir']}).")

    if needs_restart:
        token = ""
        try:
            with open(os.path.join(INIT_DIR, "jellyfin-api-key.txt"), "r") as fh:
                token = fh.read().strip()
        except OSError:
            pass
        if not token:
            _issues.append("jellyfin-oidc: config written but no Jellyfin token to restart "
                           "with - restart Jellyfin so the plugin loads it")
            return False
        _log("Restarting Jellyfin so the plugin loads...")
        status, _, _ = _http(JELLYFIN_BASE, "/System/Restart", method="POST",
                             headers=jellyfin_headers(token))
        _log(f"Jellyfin restart triggered (HTTP {status}).")
        if not wait_for_jellyfin_restart("Jellyfin (after OIDC restart)", token):
            return False
        time.sleep(10)

    _results["jellyfin-oidc"] = "configured"
    return True


@arrived("jellyfin ldap wiring")
def configure_jellyfin_ldap():
    _log("--- Jellyfin LDAP (Authentik login gate) ---")
    token = ""
    try:
        with open(os.path.join(INIT_DIR, "jellyfin-api-key.txt"), "r") as fh:
            token = fh.read().strip()
    except OSError:
        pass
    if not token:
        _issues.append("jellyfin-ldap: no Jellyfin admin token available - run Jellyfin setup first")
        return False
    if not AUTHENTIK_BASE_URL or not AUTHENTIK_BOOTSTRAP_TOKEN:
        # Authentik is not part of this deployment (e.g. the CI full-stack
        # check blanks it on purpose) - there is no LDAP outpost to point the
        # plugin at, and installing it would restart Jellyfin for nothing.
        _log("WARNING: Authentik not configured - skipping Jellyfin LDAP wiring.")
        return False
    if not LDAP_BIND_TOKEN:
        _issues.append("jellyfin-ldap: AUTHENTIK_LDAP_BIND_TOKEN is not set in docker-compose.yml")
        return False

    # Read BEFORE writing. This used to write first and compare afterwards, and a
    # file always equals what was just written to it — so `needs_restart` was never
    # true and a rotated bind token sat on disk while Jellyfin kept serving the old
    # one out of memory. That is the whole failure this ordering avoids: the plugin
    # re-reads its config only on a restart.
    #
    # And what moved, not what the bytes are: this file is shared with the plugin,
    # so comparing it whole is true on every run (see `plugin_config_values`).
    path = ldap_plugin_config_path()
    previous = read_plugin_config(path)
    xml = render_ldap_plugin_config(previous)
    needs_restart = apply_plugin_config(path, xml, previous, "LDAP-Auth")
    state = pinned_plugin_state(pin_for("ldap"))
    if state == "ok" and jellyfin_plugin_installed(token):
        _log("LDAP-Auth plugin already installed, and it is the pinned build.")
    elif state == "duplicate":
        _issues.append(
            "jellyfin-ldap: more than one installed plugin folder carries LDAP-Auth.dll - "
            "Jellyfin loads all of them, the plugin's config type is cast across two "
            "load contexts, and every authentication returns HTTP 500. Retire the older "
            "folder (rename it `….superseded-<date>`), then restart Jellyfin.")
        return False
    else:
        _log(f"LDAP-Auth plugin is {state} - installing the pinned build "
             f"(catalog first, then init/jellyfin-plugins.json)...")
        ok = install_ldap_plugin_via_catalog(token)
        if not ok:
            _log("Catalog install unavailable - falling back to the pinned release.")
            ok = install_ldap_plugin_via_pin()
        if not ok:
            _issues.append("jellyfin-ldap: could not install the pinned LDAP-Auth plugin - "
                           "install it in Jellyfin Dashboard > Plugins > Catalog (name: "
                           "LDAP-Auth), or run scripts/jellyfin-plugin-pin.py --install "
                           "--plugin ldap on the host. The config file is already in place.")
            return False
        needs_restart = True
        _log("LDAP-Auth plugin installed.")

    if needs_restart:
        _log("Restarting Jellyfin so the plugin loads the new config...")
        status, _, _ = _http(JELLYFIN_BASE, "/System/Restart", method="POST",
                             headers=jellyfin_headers(token))
        _log(f"Jellyfin restart triggered (HTTP {status}).")
        if not wait_for_jellyfin_restart("Jellyfin (after restart)", token):
            return False
        time.sleep(10)

    if jellyfin_plugin_installed(token):
        _log("LDAP-Auth plugin loaded. Jellyfin logins now resolve against Authentik LDAP "
             f"({LDAP_SERVER}:{LDAP_PORT}, group cn={LDAP_BIND_GROUP}, "
             f"admins cn={LDAP_ADMIN_GROUP}).")
        _results["jellyfin-ldap"] = "configured"
        return True
    _issues.append("jellyfin-ldap: plugin not visible after restart - check Dashboard > Plugins")
    return False


# ---------------------------------------------------------------------------
# Jellyfin Live TV (native M3U tuner + XMLTV guide)
#
# Jellyfin tunes the **Comcast dial** that scripts/livetv_lineup.py writes into
# /opt/epg, not the raw upstream playlist. The raw playlist has no channel
# numbers, no category groups, and collapses a network's SD and HD rows (42
# CNN / 842 CNN HD) to one channel, because Jellyfin keeps one channel per
# tvg-id; the dial gives every row a unique id and renumbers the guide to match
# it. `LIVETV_M3U_URL` remains the **upstream source** the dial is built from,
# so pointing it at a paid provider still works — the tuner URL stays the dial.
#
# monarch-init builds the dial on first boot when /opt/epg is empty (the script
# is mounted read-only), and monarch-livetv-dial.timer rebuilds it twice a day
# after the guide grab. The old raw tuner/provider are removed here on an
# existing install so the two do not import duplicate channels.
# ---------------------------------------------------------------------------

LIVETV_M3U_URL = os.environ.get(
    "LIVETV_M3U_URL",
    "https://iptv-org.github.io/iptv/countries/us.m3u")
LIVETV_TUNER_URL = os.environ.get(
    "LIVETV_TUNER_URL", "http://iptv:3000/comcast-springfield.m3u")
LIVETV_GUIDE_URL = os.environ.get(
    "LIVETV_GUIDE_URL", "http://iptv:3000/comcast-springfield.xml")
# The pre-dial deployment pointed the provider at the raw sharded guide. An
# existing .env still carries that value, and honoring it would wire the wrong
# guide while the dial files sit unused beside it. Only that exact value is
# rewritten: a custom provider's XMLTV URL may also end in /guide.xml.
LEGACY_GUIDE_URL = "http://iptv:3000/guide.xml"
if LIVETV_GUIDE_URL.rstrip("/") == LEGACY_GUIDE_URL:
    LIVETV_GUIDE_URL = "http://iptv:3000/comcast-springfield.xml"
LIVETV_DIAL_SCRIPT = "/scripts/livetv_lineup.py"
LIVETV_DIAL_PATH = "/opt/epg/comcast-springfield.m3u"
LIVETV_CHANNELS_SRC = "/init/livetv.channels.xml"   # bundled fallback
LIVETV_CHANNELS_DST = "/opt/epg/channels.xml"       # read by the iptv container
# Free guide sources with both streams in the iptv-org playlist and EPG data.
# Ordered most-useful first: the list is assembled in this order, so a channel
# covered by two sites is offered to the grabber from both and the richer guide
# wins when Jellyfin merges them.
#
# Chosen by measurement, not reputation: every site under
# https://github.com/iptv-org/epg/tree/master/sites was matched against the
# dial's 1,470 stream ids, and these are the ones that actually cover it.
# xumo.tv alone covers 128 and the playable US fast-channels; tvtv.us adds 163
# (the cable networks), tvpassport.com 91 and tvguide.com 63 (the same networks'
# listings from a second source), then the smaller FAST guides. Together they
# take the dial from 128 channels with a guide to 339 — the remaining streams are
# community-sourced FAST feeds no EPG site publishes.
#
# Override with LIVETV_EPG_SITES="a.com,b.com" to use a paid source instead.
LIVETV_EPG_SITES = [
    site.strip()
    for site in os.environ.get(
        "LIVETV_EPG_SITES",
        "xumo.tv,tvtv.us,tvpassport.com,tvguide.com,i24news.tv,"
        "watch.whaletvplus.com,distro.tv,watchyour.tv,epg.iptvx.one,gatotv.com",
    ).split(",")
    if site.strip()
]
LIVETV_EPG_RAW = ("https://raw.githubusercontent.com/iptv-org/epg/master/"
                  "sites/{site}/{site}.channels.xml")


def _fetch_livetv_channels():
    """Assemble an EPG channel list from iptv-org's per-site files.

    Returns XML text, or None if every site fetch failed. Entries without an
    xmltv_id are dropped (no guide data) and duplicates are removed.

    A duplicate is the same channel *from the same site* — `site_id` alone is
    not unique, because two sites may each label a channel `cnn`, and keying on
    it would drop the second site's copy and with it a second guide source.
    Distinct sites covering one xmltv_id are both kept, which is what lets the
    grabber merge their listings.
    """
    seen, parts = set(), []
    for site in LIVETV_EPG_SITES:
        url = LIVETV_EPG_RAW.format(site=site)
        try:
            with urllib.request.urlopen(url, timeout=25) as resp:
                text = resp.read().decode("utf-8", "replace")
        except Exception as exc:
            _log(f"livetv: could not fetch {site} channel list ({exc})")
            continue
        for m in re.finditer(r"<channel\b[^>]*>.*?</channel>", text, re.S):
            tag = m.group(0)
            if 'xmltv_id=""' in tag:
                continue
            key = re.search(r'site_id="([^"]*)"', tag)
            if key:
                pair = (site, key.group(1))
                if pair in seen:
                    continue
                seen.add(pair)
            parts.append(tag)
    if not parts:
        return None
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<channels>\n'
            + "\n".join(parts) + "\n</channels>\n")


def ensure_livetv_dial() -> bool:
    """Make the Comcast dial exist before Jellyfin is pointed at it.

    On a fresh host /opt/epg is empty: the guide/dial timers run at 00:00/00:30
    and 12:00/12:30, so a tuner added at 09:00 would 404 for hours. The generator
    is mounted at /scripts/livetv_lineup.py, so build the playlist (only the
    playlist — the guide needs the grabber's guide.xml) here. On an existing
    host the file is already there and this is one stat().
    """
    if os.path.exists(LIVETV_DIAL_PATH):
        return True
    if not os.path.exists(LIVETV_DIAL_SCRIPT):
        _log(f"livetv: {LIVETV_DIAL_SCRIPT} is not mounted - cannot build the dial")
        return False
    try:
        result = subprocess.run([sys.executable, LIVETV_DIAL_SCRIPT, "--out", "/opt/epg"],
                                capture_output=True, text=True, timeout=300)
    except Exception as exc:
        _log(f"livetv: building the dial failed ({exc})")
        return False
    for line in (result.stdout or "").splitlines()[-4:]:
        _log(f"livetv: {line}")
    if result.returncode != 0 or not os.path.exists(LIVETV_DIAL_PATH):
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-2:]
        _log("livetv: building the dial failed: " + " / ".join(tail))
        return False
    return True


def write_livetv_channels() -> bool:
    """Make /opt/epg/channels.xml exist for the iptv EPG grabber.

    Prefers a fresh list assembled from iptv-org's site files; falls back to
    the bundled list. Never overwrites a file that is already there (it may
    be a custom list the user placed themselves).
    """
    if not os.path.isdir(os.path.dirname(LIVETV_CHANNELS_DST)):
        _log(f"livetv: {os.path.dirname(LIVETV_CHANNELS_DST)} not mounted - "
             "skipping channels.xml (Live TV will have no guide)")
        return False
    if os.path.exists(LIVETV_CHANNELS_DST):
        _log("livetv: /opt/epg/channels.xml already exists - leaving it as-is "
             "(delete it to refresh from iptv-org)")
        return True
    text = _fetch_livetv_channels()
    if text is None and os.path.exists(LIVETV_CHANNELS_SRC):
        with open(LIVETV_CHANNELS_SRC, "r", encoding="utf-8") as fh:
            text = fh.read()
        _log("livetv: using the bundled channel list (site fetches failed)")
    if text is None:
        _issues.append("livetv: could not obtain an EPG channel list - "
                       "Live TV channels will work but the guide will be empty")
        return False
    try:
        with open(LIVETV_CHANNELS_DST, "w", encoding="utf-8") as fh:
            fh.write(text)
        _log(f"livetv: wrote {LIVETV_CHANNELS_DST} "
             f"({len(re.findall(r'<channel\b', text))} channels)")
        return True
    except OSError as exc:
        _issues.append(f"livetv: could not write {LIVETV_CHANNELS_DST}: {exc}")
        return False


@arrived("jellyfin livetv")
def configure_livetv():
    _log("--- Jellyfin Live TV (Comcast dial + XMLTV guide) ---")
    write_livetv_channels()
    dial_ready = ensure_livetv_dial()
    tuner_url = LIVETV_TUNER_URL if dial_ready else LIVETV_M3U_URL
    guide_url = LIVETV_GUIDE_URL if dial_ready else LEGACY_GUIDE_URL
    if not dial_ready:
        _log(f"livetv: the Comcast dial is not available - falling back to {tuner_url} "
             "for this run; monarch-livetv-dial.timer will build it")
        _issues.append("livetv: the Comcast dial could not be built - Jellyfin is "
                       "tuned to the raw playlist until the next dial run")

    token = ""
    try:
        with open(os.path.join(INIT_DIR, "jellyfin-api-key.txt"), "r") as fh:
            token = fh.read().strip()
    except OSError:
        pass
    if not token:
        _issues.append("livetv: no Jellyfin admin token available - run Jellyfin setup first")
        return False

    # Existing tuners/providers - keeps re-runs idempotent.
    status, _, cfg = _http(JELLYFIN_BASE, "/System/Configuration/livetv",
                           headers=jellyfin_headers(token))
    tuners = cfg.get("TunerHosts", []) if isinstance(cfg, dict) else []
    providers = cfg.get("ListingProviders", []) if isinstance(cfg, dict) else []

    # The raw tuner (and, on the pre-dial installs, a second Comcast tuner) is
    # removed rather than left beside the dial: two tuners with the same streams
    # import every channel twice, which is exactly the flat list the dial exists
    # to replace. Only known raw URLs are touched — a tuner the operator added
    # deliberately is not ours to delete.
    LEGACY_TUNERS = {LIVETV_M3U_URL, "https://iptv-org.github.io/iptv/countries/us.m3u"}
    for tuner in tuners:
        url = tuner.get("Url") or ""
        if tuner.get("Type") != "m3u" or url == tuner_url:
            continue
        if url not in LEGACY_TUNERS:
            continue
        status, _, _ = _http(
            JELLYFIN_BASE, f"/LiveTv/TunerHosts?id={tuner.get('Id')}",
            method="DELETE", headers=jellyfin_headers(token))
        if status in (200, 204):
            _log(f"livetv: removed the raw M3U tuner -> {url}")
        else:
            _issues.append(f"livetv: could not remove the raw M3U tuner (HTTP {status})")

    if any(t.get("Type") == "m3u" and t.get("Url") == tuner_url for t in tuners):
        _log("livetv: M3U tuner already configured.")
    else:
        status, _, created = _http(
            JELLYFIN_BASE, "/LiveTv/TunerHosts", method="POST",
            body={
                "Type": "m3u",
                "Url": tuner_url,
                "FriendlyName": ("Comcast Springfield (cable dial)" if dial_ready
                                 else "IPTV (upstream source)"),
                "ImportFavoritesOnly": False,
                "AllowHWTranscoding": False,
                "EnableStreamLooping": False,
                "TunerCount": 0,
                "Source": "",
                "UserAgent": "",
            },
            headers=jellyfin_headers(token))
        if status in (200, 201, 204):
            _log(f"livetv: added M3U tuner -> {tuner_url} "
                 "(Jellyfin is refreshing channels in the background)")
        else:
            _issues.append(f"livetv: adding the M3U tuner failed (HTTP {status})")

    # The guide provider must be scoped to the dial tuner, not to every tuner:
    # a second tuner would otherwise be paired with Comcast numbers that belong
    # to another playlist. Re-read the config because the POST above may have
    # created the tuner and we need its Id.
    status, _, cfg = _http(JELLYFIN_BASE, "/System/Configuration/livetv",
                           headers=jellyfin_headers(token))
    tuners = cfg.get("TunerHosts", []) if isinstance(cfg, dict) else []
    providers = cfg.get("ListingProviders", []) if isinstance(cfg, dict) else []
    tuner_ids = [t.get("Id") for t in tuners
                 if t.get("Type") == "m3u" and t.get("Url") == tuner_url]

    # The raw guide duplicates the same programmes under the old ids now that
    # the tuner ids are unique. Remove it; the dial guide is the one to keep.
    for provider in providers:
        path = provider.get("Path") or ""
        if provider.get("Type") != "xmltv" or path == guide_url:
            continue
        if path != LEGACY_GUIDE_URL:
            continue
        status, _, _ = _http(
            JELLYFIN_BASE, f"/LiveTv/ListingProviders?id={provider.get('Id')}",
            method="DELETE", headers=jellyfin_headers(token))
        if status in (200, 204):
            _log(f"livetv: removed the raw XMLTV provider -> {path}")
        else:
            _issues.append(f"livetv: could not remove the raw XMLTV provider (HTTP {status})")

    if any(p.get("Type") == "xmltv" and p.get("Path") == guide_url
           for p in providers):
        _log("livetv: XMLTV guide provider already configured.")
    else:
        status, _, _ = _http(
            JELLYFIN_BASE,
            "/LiveTv/ListingProviders?validateListings=false&validateLogin=false",
            method="POST",
            body={
                "Type": "xmltv",
                "Path": guide_url,
                "EnableAllTuners": False,
                "EnabledTuners": tuner_ids,
                "PreferredLanguage": "en",
                "UserAgent": "",
            },
            headers=jellyfin_headers(token))
        if status in (200, 201, 204):
            _log(f"livetv: added XMLTV guide provider -> {guide_url}")
        else:
            _issues.append(f"livetv: adding the XMLTV guide provider failed (HTTP {status})")

    _log("livetv: done - if the guide is empty, run 'sudo docker restart iptv' to "
         "trigger an immediate EPG grab, or 'systemctl start monarch-livetv-dial' "
         "to rebuild the dial once guide.xml exists.")
    _results["jellyfin-livetv"] = "configured"
    return True


# ---------------------------------------------------------------------------
# Sonarr / Radarr / Lidarr / Whisparr
# ---------------------------------------------------------------------------

def monarch_app_base(svc, port):
    return f"http://{svc}:{port}"


def parse_arr_allowlist(text):
    """The names in init/arr-allowlist.txt, comment lines and blanks removed."""
    names = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0]
        for name in line.replace(",", " ").split():
            if name and name not in names:
                names.append(name)
    return names


def arr_allowlist():
    """The shared allowlist, or [] when it is not mounted where we expect."""
    try:
        with open(ARR_ALLOWLIST_FILE, "r", encoding="utf-8") as handle:
            return parse_arr_allowlist(handle.read())
    except OSError:
        return []


def ensure_allowed_hosts(base, api, key):
    """Make an *arr answer its in-network callers, not only the edge name.

    Keeps every name already in the list (an operator's addition is not ours to
    drop) and reports that a restart is what applies the change: a running app
    has already read the old list, which is how four registered apps sat next to
    an empty indexer list in all four of them.
    """
    want = arr_allowlist()
    if not want:
        return False, f"no allowlist at {ARR_ALLOWLIST_FILE}"
    status, _, j = _http(base, f"/api/{api}/config/host", headers={"X-Api-Key": key})
    if status != 200 or not isinstance(j, dict):
        return False, "config/host unreachable"
    have = [h.strip() for h in (j.get("allowedHosts") or "").split(",") if h.strip()]
    missing = [h for h in want if h not in have]
    if not missing:
        return True, "allowed hosts complete"
    j["allowedHosts"] = ",".join(have + missing)
    # Servarr rejects the PUT unless these agree; there is no per-field endpoint.
    if j.get("password"):
        j["passwordConfirmation"] = j["password"]
    status, _, _ = _http(base, f"/api/{api}/config/host", method="PUT", body=j,
                         headers={"X-Api-Key": key})
    if status in (200, 202):
        return True, (f"allowed hosts extended (+{len(missing)}) - restart the app "
                      "to apply it")
    return False, f"allowed hosts not applied (HTTP {status})"


def set_monarch_app_auth(base, api, key):
    """Let Cerulean Authentik be the ONLY login for a *arr app.

    The Monarch NPM hosts put an Authentik auth_request gate in front of these
    apps (the `fa` flag in scripts/npm-hosts.conf), and the apps have no OIDC of
    their own. Their built-in Forms login would be a SECOND prompt after SSO, so
    it is switched to `external` - *arr's mode for "a reverse proxy already
    authenticated this user" - which stops the app from challenging.
    """
    status, _, j = _http(base, f"/api/{api}/config/host", headers={"X-Api-Key": key})
    if status != 200 or not isinstance(j, dict):
        return False, "config/host unreachable"
    if j.get("authenticationMethod") == "external":
        return True, "external auth already set"
    j["authenticationMethod"] = "external"
    # Older builds still validate these fields even in external mode.
    j["username"] = USER
    j["password"] = PASS
    # Newer *arr versions require passwordConfirmation to match password or
    # the PUT is rejected with HTTP 400 (and an empty body).
    j["passwordConfirmation"] = PASS
    j.setdefault("authenticationRequired", "disabledForLocalAddresses")
    status, _, _ = _http(base, f"/api/{api}/config/host", method="PUT", body=j,
                         headers={"X-Api-Key": key})
    if status in (200, 202):
        return True, "external auth set (Cerulean SSO is the only login)"
    return False, f"auth not applied (HTTP {status})"


def ensure_root_folder(base, api, key, path, want_name=None, extra=None):
    status, _, j = _http(base, f"/api/{api}/rootfolder", headers={"X-Api-Key": key})
    if status == 200 and isinstance(j, list):
        if any(str(rf.get("path", "")).rstrip("/") == path.rstrip("/") for rf in j):
            return True, "exists"
    body = {"path": path}
    if want_name:
        body["name"] = want_name
    if extra:
        body.update(extra)
    status, _, _ = _http(base, f"/api/{api}/rootfolder", method="POST", body=body,
                         headers={"X-Api-Key": key})
    if status in (200, 201):
        return True, "added"
    return False, f"could not add (HTTP {status})"


def lidarr_root_folder_defaults(base, key):
    """Lidarr v2 rejects rootfolder POSTs without profile IDs."""
    extra = {}
    st, _, profs = _http(base, "/api/v1/qualityprofile", headers={"X-Api-Key": key})
    if st == 200 and isinstance(profs, list) and profs:
        extra["defaultQualityProfileId"] = profs[0]["id"]
    st, _, profs = _http(base, "/api/v1/metadataprofile", headers={"X-Api-Key": key})
    if st == 200 and isinstance(profs, list) and profs:
        extra["defaultMetadataProfileId"] = profs[0]["id"]
    return extra


def category_field(resource: dict):
    """The field that holds this app's download-client category, or None.

    The spelling is the app's own: Sonarr and Whisparr send `tvCategory`,
    Radarr `movieCategory`, Lidarr `musicCategory`. Almost every Servarr
    resource calls a value like this `category`, which is why the bug here was
    invisible - a schema built with `category` set had no field by that name, so
    the value was dropped and the client was still reported as configured.
    """
    fields = {f.get("name"): f for f in resource.get("fields") or []}
    for name in CATEGORY_FIELDS:
        if name in fields:
            return fields[name]
    return None


def ensure_transmission_client(base, api, key, category):
    """Add the Transmission download client, or correct the one that exists.

    Transmission has no categories of its own: Servarr sends `category` to it as
    a subfolder of Transmission's download dir, so the category is what decides
    where a download lands (/data/torrents/<category>). A client present with the
    WRONG category is the failure this used to miss - it returned "exists" on the
    implementation name alone, so a hand-set category survived every run of
    monarch-init and the download landed wherever that name pointed (a library
    root, once). Correcting it is a whole-resource PUT; Servarr has no per-field
    endpoint.
    """
    status, _, j = _http(base, f"/api/{api}/downloadclient", headers={"X-Api-Key": key})
    clients = j if status == 200 and isinstance(j, list) else []
    existing = [c for c in clients
                if isinstance(c, dict) and c.get("implementation") == "Transmission"]
    if existing:
        client = existing[0]
        field = category_field(client)
        if field is None or field.get("value") == category:
            return True, "exists"
        previous = field.get("value")
        field["value"] = category
        # Servarr has no per-field endpoint: the whole resource travels back.
        st, _, _ = _http(base, f"/api/{api}/downloadclient/{client['id']}", method="PUT",
                         body=client, headers={"X-Api-Key": key})
        if st in (200, 202):
            return True, f"category {previous!r} -> {category!r}"
        return False, f"could not correct the category (HTTP {st})"

    status, _, schema = _http(base, f"/api/{api}/downloadclient/schema",
                              headers={"X-Api-Key": key})
    if status != 200 or not isinstance(schema, list):
        return False, "schema unreachable"
    payload = None
    for entry in schema:
        if entry.get("implementation") == "Transmission":
            payload = entry
            break
    if not payload:
        return False, "no Transmission schema"

    # No username/password: the daemon keeps no local login (docker-compose.yml),
    # so the apps reach it unauthenticated on the compose network. `category` is
    # Servarr's name for the download subfolder under Transmission's download dir.
    #
    # urlBase is deliberately NOT overridden. Servarr builds the RPC URL from its
    # own field, and its default is `/transmission/` - the path LinuxServer's
    # Transmission serves the API on. Setting it empty made every app ask for the
    # site root, which answers 301 to /transmission/web/, and Servarr refused with
    # `Unknown exception: Remote site redirected to /transmission/web/` - a 400
    # that named neither Transmission nor the field. Measured against
    # lscr.io/linuxserver/transmission and sonarr: empty -> 400, /transmission/ ->
    # 201, and every *arr holds the client afterwards.
    values = {
        "host": "transmission",
        "port": 9091,
        "useSsl": False,
        "username": "",
        "password": "",
    }
    for field in payload.get("fields", []):
        name = field.get("name")
        if name in values:
            field["value"] = values[name]
    field = category_field(payload)
    if field is None:
        return False, "this build's Transmission schema has no category field"
    field["value"] = category
    payload["name"] = "Transmission"
    payload["enable"] = True
    status, _, err = _http(base, f"/api/{api}/downloadclient", method="POST",
                           body=payload, headers={"X-Api-Key": key})
    if status in (200, 201):
        return True, "added"
    # The body is what says WHY: Servarr answers 400 with the validation errors
    # from its own connection test ("Unable to connect to Transmission", a bad
    # base path, a missing field), and dropping it left the operator with a
    # number that named neither the field nor the cause.
    detail = ""
    if err:
        try:
            import json as _json
            detail = ": " + _json.dumps(err)[:400]
        except (TypeError, ValueError):
            detail = ": " + str(err)[:400]
    return False, f"could not add (HTTP {status}{detail})"


def ensure_media_mgmt(base, api, key):
    status, _, j = _http(base, f"/api/{api}/config/mediamanagement",
                         headers={"X-Api-Key": key})
    if status != 200 or not isinstance(j, dict):
        return False, "config/mediamanagement unreachable"
    changed = False
    for field, val in (("copyUsingHardlinks", True),
                       ("importExtraFiles", True),
                       ("extraFileExtensions", "srt,sub,nfo")):
        if j.get(field) != val:
            j[field] = val
            changed = True
    if changed:
        status, _, _ = _http(base, f"/api/{api}/config/mediamanagement", method="PUT",
                             body=j, headers={"X-Api-Key": key})
        ok = status in (200, 202)
        return ok, ("updated" if ok else f"could not update (HTTP {status})")
    return True, "unchanged"


@arrived("sonarr/radarr/lidarr/whisparr setup")
def configure_monarch_apps():
    _log("--- *arr apps ---")
    for app in MONARCH_APPS:
        svc = app["svc"]
        key = api_key_for(svc)
        if not key:
            _issues.append(f"{svc}: API key not found in {APPDATA}/{svc}/config.xml")
            _log(f"WARNING: {svc} API key not found - skipped.")
            continue
        base = monarch_app_base(svc, app["port"])
        api = app["api"]

        if not wait_for(base, f"/api/{api}/system/status", f"{svc}",
                        timeout=900, headers={"X-Api-Key": key}):
            continue

        ok, msg = set_monarch_app_auth(base, api, key)
        _log(f"{svc}: auth -> {msg}")
        if not ok:
            _issues.append(f"{svc}: {msg}")

        ok, msg = ensure_allowed_hosts(base, api, key)
        _log(f"{svc}: allowed hosts -> {msg}")
        if not ok:
            _issues.append(f"{svc}: {msg}")

        media_root = f"/data/media/{app['media']}"
        want_name = "Music" if svc == "lidarr" else None
        extra = lidarr_root_folder_defaults(base, key) if svc == "lidarr" else None
        ok, msg = ensure_root_folder(base, api, key, media_root, want_name, extra)
        _log(f"{svc}: root folder {media_root} -> {msg}")
        if not ok and "exists" not in msg:
            _issues.append(f"{svc}: root folder {media_root} {msg}")

        ok, msg = ensure_transmission_client(base, api, key, app["category"])
        _log(f"{svc}: Transmission client -> {msg}")
        if not ok and "exists" not in msg:
            _issues.append(f"{svc}: Transmission client {msg}")

        ok, msg = ensure_media_mgmt(base, api, key)
        _log(f"{svc}: media management -> {msg}")

        _results[svc] = "configured"
    return True


# ---------------------------------------------------------------------------
# Prowlarr
# ---------------------------------------------------------------------------

def prowlarr_post(path, body, key):
    """POST with fallback for the renamed applications/downloadclients endpoints.

    Newer Prowlarr versions renamed /api/v1/apps to /api/v1/applications; the
    old name answers 405 (not 404), so treat both as "try the next candidate".
    """
    seen = set()
    for cand in (path, path.replace("/apps", "/applications"),
                 path.replace("/downloadclient", "/downloadclients")):
        if cand in seen:
            continue
        seen.add(cand)
        status, _, _ = _http(PROWLARR_BASE, cand, method="POST", body=body,
                             headers={"X-Api-Key": key})
        if status not in (404, 405):
            return status
    return 404


@arrived("prowlarr setup")
def configure_prowlarr():
    _log("--- Prowlarr ---")
    key = api_key_for("prowlarr")
    if not key:
        _issues.append("prowlarr: API key not found")
        return False
    if not wait_for(PROWLARR_BASE, "/api/v1/system/status", "Prowlarr",
                    timeout=900, headers={"X-Api-Key": key}):
        return False

    status, _, j = _http(PROWLARR_BASE, "/api/v1/config/host", headers={"X-Api-Key": key})
    if status == 200 and isinstance(j, dict) and j.get("authenticationMethod") != "external":
        # `external`: the Cerulean Authentik gate on prowlarr.<MONARCH_DOMAIN>
        # is the only login - no second prompt from Prowlarr's own Forms auth.
        j["authenticationMethod"] = "external"
        j["username"] = USER
        j["password"] = PASS
        # Newer versions require passwordConfirmation to match password or
        # the PUT is rejected with HTTP 400.
        j["passwordConfirmation"] = PASS
        j.setdefault("authenticationRequired", "disabledForLocalAddresses")
        status, _, _ = _http(PROWLARR_BASE, "/api/v1/config/host", method="PUT",
                             body=j, headers={"X-Api-Key": key})
        _log(f"Prowlarr: external auth set (HTTP {status})")
    else:
        _log("Prowlarr: external auth already configured")

    # The other half of the wiring: the *arrs reach Prowlarr at
    # `http://prowlarr:9696`, and a Host that is not listed is a 400 no matter
    # who is asking or what credential they hold.
    ok, msg = ensure_allowed_hosts(PROWLARR_BASE, "v1", key)
    _log(f"Prowlarr: allowed hosts -> {msg}")
    if not ok:
        _issues.append(f"prowlarr: {msg}")

    # Transmission download client (skip if one already exists).
    status, _, clients = _http(PROWLARR_BASE, "/api/v1/downloadclient",
                               headers={"X-Api-Key": key})
    if status == 200 and isinstance(clients, list) and any(
            c.get("implementation") == "Transmission" for c in clients):
        _log("Prowlarr: Transmission download client already exists - skipping.")
    else:
        status, _, schema = _http(PROWLARR_BASE, "/api/v1/downloadclient/schema",
                                  headers={"X-Api-Key": key})
        if status == 200 and isinstance(schema, list):
            payload = None
            for entry in schema:
                if entry.get("implementation") == "Transmission":
                    payload = entry
                    break
            if payload:
                # No credentials: the daemon keeps no local login. Prowlarr
                # itself only searches, but the client must exist here so every
                # indexer can hand Prowlarr's download URLs to it.
                # urlBase left at the schema's default for the same reason as
                # the *arr apps above (an empty one redirects to the web UI).
                values = {"host": "transmission", "port": 9091, "useSsl": False,
                          "username": "", "password": "", "category": ""}
                for field in payload.get("fields", []):
                    if field.get("name") in values:
                        field["value"] = values[field["name"]]
                payload["name"] = "Transmission"
                payload["enable"] = True
                st = prowlarr_post("/api/v1/downloadclient", payload, key)
                _log(f"Prowlarr: Transmission download client -> HTTP {st}")
            else:
                _issues.append("prowlarr: no Transmission schema found")
        else:
            _issues.append(f"prowlarr: downloadclient schema unreachable (HTTP {status})")

    # Register the *arr apps. Newer Prowlarr renamed the resource to
    # /api/v1/applications; try the modern name first, fall back to /apps.
    def prowlarr_list(path):
        for cand in (path, path.replace("/applications", "/apps")):
            status, _, j = _http(PROWLARR_BASE, cand, headers={"X-Api-Key": key})
            if status == 200 and isinstance(j, list):
                return j
        return None

    apps = prowlarr_list("/api/v1/applications")
    existing = {a.get("implementation") for a in apps} if apps else set()
    schema = None
    for cand in ("/api/v1/applications/schema", "/api/v1/apps/schema"):
        status, _, j = _http(PROWLARR_BASE, cand, headers={"X-Api-Key": key})
        if status == 200 and isinstance(j, list):
            schema = j
            break
    if not isinstance(schema, list):
        _issues.append("prowlarr: apps schema unreachable")
        return False

    for app in MONARCH_APPS:
        impl = PROWLARR_APP_IMPLS[app["svc"]]
        if impl in existing:
            _log(f"Prowlarr app {impl} already registered - skipping.")
            continue
        app_key = api_key_for(app["svc"])
        if not app_key:
            _issues.append(f"prowlarr: no API key for {app['svc']} app")
            continue
        payload = None
        for entry in schema:
            if entry.get("implementation") == impl:
                payload = entry
                break
        if not payload:
            _issues.append(f"prowlarr: no {impl} app schema")
            continue
        values = {
            "prowlarrUrl": "http://prowlarr:9696",
            "baseUrl": f"http://{app['svc']}:{app['port']}",
            "apiKey": app_key,
            "syncLevel": "fullSync",
        }
        for field in payload.get("fields", []):
            if field.get("name") in values:
                field["value"] = values[field["name"]]
        payload["name"] = impl
        st = prowlarr_post("/api/v1/apps", payload, key)
        if st in (200, 201):
            _log(f"Prowlarr app {impl} registered (sync level fullSync).")
        else:
            _issues.append(f"prowlarr: registering {impl} app failed (HTTP {st})")

    # FlareSolverr indexer proxy (README: tag indexers 'cloudflare' to route
    # them through it). Creates the proxy + tag on first run - idempotent, and
    # a no-op for indexers until one is tagged.
    try:
        status, _, proxies = _http(PROWLARR_BASE, "/api/v1/indexerproxy",
                                   headers={"X-Api-Key": key})
        if status == 200 and isinstance(proxies, list) and any(
                p.get("implementation") == "FlareSolverr" for p in proxies):
            _log("Prowlarr: FlareSolverr proxy already exists - skipping.")
        else:
            payload = None
            status, _, schema = _http(PROWLARR_BASE, "/api/v1/indexerproxy/schema",
                                      headers={"X-Api-Key": key})
            if status == 200 and isinstance(schema, list):
                for entry in schema:
                    if entry.get("implementation") == "FlareSolverr":
                        payload = entry
                        break
            if not payload:
                _issues.append("prowlarr: no FlareSolverr proxy schema found")
            else:
                values = {"host": "http://flaresolverr:8191/", "requestTimeout": 60}
                for field in payload.get("fields", []):
                    if field.get("name") in values:
                        field["value"] = values[field["name"]]
                # The proxy only routes indexers tagged 'cloudflare'.
                tag_id = None
                status, _, tags = _http(PROWLARR_BASE, "/api/v1/tag",
                                        headers={"X-Api-Key": key})
                if status == 200 and isinstance(tags, list):
                    for tag in tags:
                        if tag.get("label") == "cloudflare":
                            tag_id = tag.get("id")
                            break
                if tag_id is None:
                    status, _, created = _http(PROWLARR_BASE, "/api/v1/tag",
                                               method="POST",
                                               body={"label": "cloudflare"},
                                               headers={"X-Api-Key": key})
                    if status in (200, 201) and isinstance(created, dict):
                        tag_id = created.get("id")
                payload["name"] = "FlareSolverr"
                payload["tags"] = [tag_id] if tag_id else []
                payload["enable"] = True
                st = prowlarr_post("/api/v1/indexerproxy", payload, key)
                if st in (200, 201):
                    _log("Prowlarr: FlareSolverr proxy added - tag an indexer "
                         "'cloudflare' to route it through the proxy.")
                else:
                    _issues.append(f"prowlarr: adding FlareSolverr proxy failed (HTTP {st})")
    except Exception as exc:  # noqa: BLE001 - best effort
        _issues.append(f"prowlarr: FlareSolverr proxy setup failed: {exc}")

    _results["prowlarr"] = "configured"
    return True


# ---------------------------------------------------------------------------
# Transmission
# ---------------------------------------------------------------------------

def _transmission_rpc(base, method, arguments=None, opener=None):
    """One Transmission RPC call, doing the session-id handshake when asked.

    Transmission guards its RPC with an `X-Transmission-Session-Id` header: the
    first request answers HTTP 409 carrying the current id, and the caller must
    repeat the request with it. Returns (status, arguments_or_None, detail). The
    daemon keeps no local login (docker-compose.yml), so no credential travels.
    """
    opener = opener or urllib.request.build_opener()
    body = json.dumps({"method": method, "arguments": arguments or {}}).encode("utf-8")
    session_id = ""
    for attempt in (1, 2):
        req = urllib.request.Request(
            f"{base.rstrip('/')}/transmission/rpc", data=body, method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"})
        if session_id:
            req.add_header("X-Transmission-Session-Id", session_id)
        try:
            with opener.open(req, timeout=30) as resp:
                text = resp.read().decode("utf-8", "replace")
                status = resp.status
        except urllib.error.HTTPError as exc:
            if exc.code == 409 and attempt == 1:
                session_id = exc.headers.get("X-Transmission-Session-Id", "")
                continue
            return exc.code, None, exc.read()[:400].decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001 - best effort by design
            return 0, None, str(exc)
        try:
            parsed = json.loads(text or "{}")
        except ValueError:
            return status, None, text[:400]
        if parsed.get("result") not in (None, "success"):
            return status, None, str(parsed.get("result"))
        return status, parsed.get("arguments") or {}, ""
    return 0, None, "session handshake failed"


@arrived("Transmission setup")
def configure_transmission():
    _log("--- Transmission ---")
    if not wait_for(TRANSMISSION_BASE, "/transmission/web/", "Transmission WebUI"):
        return False

    status, session, detail = _transmission_rpc(TRANSMISSION_BASE, "session-get")
    if status != 200 or not session:
        _issues.append("Transmission RPC session-get failed "
                       f"(HTTP {status}{': ' + detail if detail else ''})")
        _log("WARNING: Transmission RPC unreachable - download dir NOT verified.")
        return False

    # ── Cerulean is the only door ───────────────────────────────────────────
    # Transmission, unlike qBittorrent, has no per-subnet auth bypass: a local
    # login is either required for everyone or for no one. The WebUI is
    # published on loopback only and transmission-sso is the sole route to it,
    # so the correct posture is NO local login (the same as Bazarr and Seerr).
    # The linuxserver entrypoint forces this whenever USER/PASS are unset;
    # assert it here so a stray USER/PASS is reported rather than quietly
    # putting a second login behind Cerulean.
    if session.get("rpc-authentication-required"):
        _issues.append("Transmission still requires its own WebUI login - every user "
                       "meets a SECOND login after Cerulean. Unset USER/PASS on the "
                       "transmission service and recreate it, then re-run monarch-init.")
        _log("WARNING: Transmission still has rpc-authentication-required=true.")
    else:
        _log("Transmission WebUI keeps no local login - Cerulean is the only door.")

    # ── Download dir: the per-app folders are category subfolders here ─────
    # Servarr sends its category to Transmission, which files the torrent in a
    # subfolder of the download dir, so this one setting is what puts every
    # download under /data/torrents/<type> instead of a library root.
    want_dir = "/data/torrents"
    current = session.get("download-dir")
    if current == want_dir:
        _log(f"Transmission download dir already {want_dir}.")
    else:
        st, _, set_detail = _transmission_rpc(
            TRANSMISSION_BASE, "session-set",
            {"download-dir": want_dir, "incomplete-dir-enabled": False})
        if st in (200, 204):
            _log(f"Transmission download dir {current!r} -> {want_dir!r}")
        else:
            _issues.append(f"Transmission: could not set download dir to {want_dir} "
                           f"(HTTP {st}{': ' + set_detail if set_detail else ''})")

    _results["transmission"] = "configured"
    return True


# ---------------------------------------------------------------------------
# Bazarr (best effort)
# ---------------------------------------------------------------------------

def bazarr_api_key() -> str:
    """Bazarr's API key from its config.yaml (auth section)."""
    try:
        with open(f"{APPDATA}/bazarr/config/config.yaml", "r",
                  encoding="utf-8") as fh:
            text = fh.read()
        m = re.search(r"^\s*apikey:\s*(\S+)\s*$", text, re.MULTILINE)
        if m:
            return m.group(1).strip()
    except OSError:
        pass
    return ""


@arrived("bazarr setup")
def configure_bazarr():
    _log("--- Bazarr ---")
    if not wait_for(BAZARR_BASE, "/api/system/status", "Bazarr"):
        return False

    key = bazarr_api_key()
    if not key:
        _issues.append("bazarr: API key not found in config.yaml - configure manually")
        return False
    auth_hdr = {"X-API-KEY": key}

    status, _, settings = _http(BAZARR_BASE, "/api/system/settings", headers=auth_hdr)
    if status != 200 or not isinstance(settings, dict):
        _issues.append("bazarr: /api/system/settings unreachable - configure manually")
        _log("WARNING: Bazarr settings are not readable via API yet - manual setup needed.")
        return False

    auth = settings.get("auth", {}) or {}
    _log("Bazarr local login: %s" % (auth.get("type") or "none"))

    # Bazarr's settings API takes form fields named settings-<section>-<key>;
    # the password is stored MD5-hashed by the server. `settings-auth-type` is
    # deliberately NOT sent: bazarr.<MONARCH_DOMAIN> already carries the
    # Cerulean Authentik auth_request gate, so Bazarr must keep its default of
    # no local login rather than gaining a second one. The API cannot express
    # "no auth" anyway - it accepts only None/basic/form, and rejects an empty
    # or "none" value with HTTP 406 - so the field is left untouched.
    form = {
        "settings-general-use_sonarr": "true",
        "settings-general-use_radarr": "true",
    }
    sonarr_key = api_key_for("sonarr")
    radarr_key = api_key_for("radarr")
    if sonarr_key:
        form.update({
            "settings-sonarr-ip": "sonarr",
            "settings-sonarr-port": "8989",
            "settings-sonarr-apikey": sonarr_key,
            "settings-sonarr-ssl": "false",
            "settings-sonarr-base_url": "/",
        })
    if radarr_key:
        form.update({
            "settings-radarr-ip": "radarr",
            "settings-radarr-port": "7878",
            "settings-radarr-apikey": radarr_key,
            "settings-radarr-ssl": "false",
            "settings-radarr-base_url": "/",
        })

    st, _, _ = _http(BAZARR_BASE, "/api/system/settings", method="POST",
                     body=form, headers=auth_hdr, raw_form=True)
    if st in (200, 201, 202, 204):
        _log("Bazarr: local login off + Sonarr/Radarr connections saved via API.")
        _results["bazarr"] = "configured"
        return True
    _issues.append(f"bazarr: settings could not be saved via API (HTTP {st}) - configure manually")
    return False


# ---------------------------------------------------------------------------
# Jellyseerr (best effort)
# ---------------------------------------------------------------------------

def _jellyseerr_opener():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def _jellyseerr_login(opener):
    """Sign in via Jellyfin (creates the admin user + Jellyfin connection on
    first run and sets the session cookie)."""
    # Once the Jellyfin connection is stored, /auth/jellyfin rejects a
    # hostname with 500 "Jellyfin hostname already configured" - try with it
    # first (first run), then without it (subsequent runs).
    bodies = ({
        "username": USER, "password": PASS,
        "hostname": "jellyfin", "port": 8096, "useSsl": False,
        "urlBase": "", "email": "admin@innotel.us",
        "serverType": 2,  # MediaServerType.JELLYFIN
    }, {
        "username": USER, "password": PASS,
        "email": "admin@innotel.us",
        "serverType": 2,
    })
    for body in bodies:
        status, _, j = _http(JELLYSEERR_BASE, "/api/v1/auth/jellyfin",
                             method="POST", body=body, opener=opener)
        if status == 200 and isinstance(j, dict) and bool(j.get("id")):
            return True
    return False


def _jellyseerr_enable_jellyfin_login(opener):
    """Settings -> Users: let subscribers sign in with their Jellyfin accounts."""
    # /api/v1/settings/public needs no auth. When Seerr is already initialized
    # AND Jellyfin sign-in is on, there is nothing to do - skip the credential
    # POST entirely. monarch-init runs from the drift-check timer's --heal, so
    # this path fires on a schedule; logging in with the admin password every
    # cycle wrote failed-sign-in noise into Seerr's log (and once a password
    # rotation lands, regular 401s) for zero effect.
    status, _, public = _http(JELLYSEERR_BASE, "/api/v1/settings/public")
    if (status == 200 and isinstance(public, dict)
            and public.get("initialized") and public.get("mediaServerLogin")):
        _log("Jellyseerr: already initialized with Jellyfin sign-in enabled.")
        return True
    if not _jellyseerr_login(opener):
        _issues.append("jellyseerr: admin login failed - Jellyfin sign-in was not "
                       "enabled (set it under Settings -> Users).")
        return False
    status, _, main = _http(JELLYSEERR_BASE, "/api/v1/settings/main", opener=opener)
    if status != 200 or not isinstance(main, dict):
        _issues.append("jellyseerr: /settings/main unreachable - Jellyfin sign-in "
                       "was not enabled.")
        return False
    if main.get("mediaServerLogin"):
        _log("Jellyseerr: Jellyfin sign-in already enabled.")
        return True
    main["mediaServerLogin"] = True
    status, _, _ = _http(JELLYSEERR_BASE, "/api/v1/settings/main",
                         method="PUT", body=main, opener=opener)
    if status in (200, 201, 204):
        _log("Jellyseerr: enabled Jellyfin sign-in under Settings -> Users.")
        return True
    _issues.append(f"jellyseerr: enabling Jellyfin sign-in failed (HTTP {status}).")
    return False


@arrived("jellyseerr setup")
def configure_jellyseerr():
    _log("--- Jellyseerr ---")
    if not wait_for(JELLYSEERR_BASE, "/api/v1/status", "Jellyseerr"):
        return False

    opener = _jellyseerr_opener()
    status, _, pub = _http(JELLYSEERR_BASE, "/api/v1/settings/public", opener=opener)
    if status == 200 and isinstance(pub, dict) and pub.get("initialized"):
        _log("Jellyseerr already initialized - skipped (it keeps its settings).")
        _jellyseerr_enable_jellyfin_login(opener)
        _results["jellyseerr"] = "already initialized"
        return True

    # Sign in via Jellyfin: this creates the admin user (id=1) and stores the
    # Jellyfin connection (host/port/api key) in one call. The endpoint needs
    # the Jellyfin server itself, so Jellyfin must be set up first.
    if not _jellyseerr_login(opener):
        _issues.append("jellyseerr: could not sign in via Jellyfin (check the "
                       "Jellyfin admin credentials) - finish the wizard manually "
                       "at http://<host>:5055.")
        return False
    _log("Jellyseerr: signed in via Jellyfin (admin user + connection set).")

    # With the admin session in place, mark the setup wizard as complete.
    status, _, _ = _http(JELLYSEERR_BASE, "/api/v1/settings/initialize",
                         method="POST", body={}, opener=opener)
    if status not in (200, 201, 204):
        _issues.append(f"jellyseerr: /settings/initialize failed (HTTP {status}) - "
                       "finish the wizard manually at http://<host>:5055.")
        return False
    _log("Jellyseerr initialized against Jellyfin.")

    # Connect Radarr + Sonarr so requests land in the *arr apps.
    for app, impl in (({"svc": "radarr", "port": 7878, "api": "v3"}, "radarr"),
                      ({"svc": "sonarr", "port": 8989, "api": "v3"}, "sonarr")):
        key = api_key_for(app["svc"])
        if not key:
            continue
        base = monarch_app_base(app["svc"], app["port"])
        api = app["api"]
        profile = root_dir = None
        st, _, j = _http(base, f"/api/{api}/qualityprofile", headers={"X-Api-Key": key})
        if st == 200 and isinstance(j, list) and j:
            profile = j[0]
        st, _, j = _http(base, f"/api/{api}/rootfolder", headers={"X-Api-Key": key})
        if st == 200 and isinstance(j, list) and j:
            root_dir = j[0].get("path")
        if not profile or not root_dir:
            _issues.append(f"jellyseerr: {app['svc']} profile/root folder not found - "
                           "connect it manually in Jellyseerr settings.")
            continue

        body = {
            "name": app["svc"].capitalize(),
            "hostname": app["svc"],
            "port": app["port"],
            "apiKey": key,
            "useSsl": False,
            "baseUrl": "",
            "activeProfileId": profile["id"],
            "activeProfileName": profile["name"],
            "activeDirectory": root_dir,
            "is4k": False,
            "minimumAvailability": "released",
            "tags": [],
            "externalUrl": f"http://localhost:{app['port']}",
            "syncEnabled": True,
            "preventSearch": False,
        }
        if impl == "sonarr":
            st, _, langs = _http(base, f"/api/{api}/languageprofile", headers={"X-Api-Key": key})
            if st == 200 and isinstance(langs, list) and langs:
                body["activeLanguageProfileId"] = langs[0]["id"]
        # Jellyseerr validates these against its own schema and refuses the
        # connection without them - a bare 400 that named nothing until its body
        # was kept: radarr wants `isDefault`, sonarr wants `enableSeasonFolders`
        # too, and `isDefault` is the service Jellyseerr routes new requests to.
        body["isDefault"] = True
        if impl == "sonarr":
            body["enableSeasonFolders"] = True
        st, _, body_out = _http(JELLYSEERR_BASE, f"/api/v1/settings/{impl}",
                                method="POST", body=body, opener=opener)
        if st in (200, 201, 204):
            _log(f"Jellyseerr: {impl} connected (profile '{profile['name']}' -> {root_dir}).")
        else:
            # Jellyseerr relays the app's own refusal in this body. Without it the
            # line named neither which side refused nor why - the same bare 400
            # that hid the Transmission base URL for weeks.
            detail = ""
            if isinstance(body_out, dict):
                detail = str(body_out.get("message") or body_out.get("error") or "").strip()
            _issues.append(f"jellyseerr: connecting {impl} failed (HTTP {st}"
                           + (f": {detail[:300]}" if detail else "") + ")")

    _jellyseerr_enable_jellyfin_login(opener)
    _results["jellyseerr"] = "configured"
    return True


# ---------------------------------------------------------------------------
# Recyclarr (TRaSH Guides sync for Sonarr + Radarr)
# ---------------------------------------------------------------------------

RECYCLARR_CONFIGS = (
    ("sonarr", "sonarr.yml", """# Generated by monarch-init; edits are overwritten on the next init run.
# TRaSH Guides: WEB-1080p
sonarr:
  sonarr:
    base_url: http://sonarr:8989
    api_key: {api_key}
    quality_definition:
      type: series
    quality_profiles:
      - trash_id: 72dae194fc92bf828f32cde7744e51a1  # WEB-1080p
        reset_unmatched_scores:
          enabled: true
"""),
    ("radarr", "radarr.yml", """# Generated by monarch-init; edits are overwritten on the next init run.
# TRaSH Guides: HD Bluray + WEB
radarr:
  radarr:
    base_url: http://radarr:7878
    api_key: {api_key}
    quality_definition:
      type: movie
    quality_profiles:
      - trash_id: d1d67249d3890e49bc12e275d989a7e9  # HD Bluray + WEB
        reset_unmatched_scores:
          enabled: true
"""),
)


@arrived("recyclarr setup")
def configure_recyclarr():
    _log("--- Recyclarr ---")
    if len(RECYCLARR_API_KEY) < 32:
        _issues.append(
            "recyclarr: RECYCLARR_API_KEY is missing or shorter than 32 characters in "
            ".env - the server API is disabled. Set it (openssl rand -hex 32), recreate "
            "recyclarr, then re-run monarch-init.")
        return False
    headers = {"Authorization": f"Bearer {RECYCLARR_API_KEY}"}
    if not wait_for(RECYCLARR_BASE, "/api/v1/server", "Recyclarr", headers=headers):
        return False

    base = os.path.join(APPDATA, "recyclarr")
    cfg_dir = os.path.join(base, "configs")
    os.makedirs(cfg_dir, exist_ok=True)
    ensure_owner(base)
    ensure_owner(cfg_dir)

    changed = False
    for svc, filename, template in RECYCLARR_CONFIGS:
        key = api_key_for(svc)
        if not key:
            _issues.append(f"recyclarr: no API key found for {svc} in {APPDATA}/{svc} - "
                           f"its config was not written.")
            continue
        body = template.format(api_key=key)
        path = os.path.join(cfg_dir, filename)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                current = fh.read()
        except OSError:
            current = None
        if current == body:
            continue
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(tmp, 0o644)
        ensure_owner(tmp)
        os.replace(tmp, path)
        changed = True
        _log(f"Recyclarr: wrote {filename} for {svc}.")

    if changed:
        # A running server reloads edited config files on its one-minute
        # ResourceRefreshWorker tick. Wait for both instances to validate, then
        # queue one sync so a fresh install applies the TRaSH profile now (the
        # schedule alone would wait until midnight UTC).
        deadline = time.time() + 130
        ready = False
        while time.time() < deadline:
            status, _, payload = _http(RECYCLARR_BASE, "/api/v1/instances", headers=headers)
            if status == 200 and isinstance(payload, dict):
                rows = payload.get("instances") or []
                good = {str(r.get("name", "")).lower() for r in rows
                        if not r.get("errors") and str(r.get("status", "")).lower() != "leftout"}
                if {"sonarr", "radarr"} <= good:
                    ready = True
                    break
            time.sleep(5)
        if not ready:
            _issues.append("recyclarr: configs were written but Sonarr/Radarr instances "
                           "were not valid within 130s - check /docker/appdata/recyclarr/configs "
                           "and the recyclarr container log.")
            return False
        status, _, payload = _http(RECYCLARR_BASE, "/api/v1/sync/jobs", method="POST",
                                   body={}, headers=headers)
        if status in (200, 202):
            _log("Recyclarr: configs reloaded and a sync job was queued.")
        else:
            _issues.append(f"recyclarr: configs are valid but queuing a sync failed (HTTP {status}).")
            return False
    else:
        _log("Recyclarr: configs already current.")

    _results["recyclarr"] = "configured" if changed else "already configured"
    return True


# ---------------------------------------------------------------------------
# Cleanuparr (queue/download hygiene)
# ---------------------------------------------------------------------------

def _cleanuparr_admin_secret() -> str:
    """The local admin password Cleanuparr requires as a setup record.
    Stored beside the other init secrets; users sign in through the SSO gateway,
    so this is only the app's internal/break-glass credential."""
    path = os.path.join(INIT_DIR, "cleanuparr-admin.txt")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            existing = fh.read().strip()
    except OSError:
        existing = ""
    if existing:
        return existing
    secret = secrets.token_urlsafe(32)
    os.makedirs(INIT_DIR, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(secret + "\n")
    ensure_owner(path)
    return secret


def _cleanuparr_general_auth(opener_headers):
    status, _, general = _http(CLEANUPARR_BASE, "/api/configuration/general",
                               headers=opener_headers)
    if status != 200 or not isinstance(general, dict):
        return False
    auth = general.setdefault("auth", {})
    wanted = {"disableAuthForLocalAddresses": True,
              "trustForwardedHeaders": False,
              "trustedNetworks": []}
    if all(auth.get(k) == v for k, v in wanted.items()):
        return True
    auth.update(wanted)
    status, _, _ = _http(CLEANUPARR_BASE, "/api/configuration/general",
                         method="PUT", body=general, headers=opener_headers)
    return status in (200, 204)


def _cleanuparr_ensure_instance(svc: str, version: float, external_url: str, headers: dict):
    port = 8989 if svc == "sonarr" else 7878
    key = api_key_for(svc)
    if not key:
        _issues.append(f"cleanuparr: no API key found for {svc} in {APPDATA}/{svc}.")
        return False
    body = {
        "enabled": True,
        "name": svc.capitalize(),
        "url": f"http://{svc}:{port}",
        "apiKey": key,
        "version": version,
        "externalUrl": external_url,
    }
    status, _, cfg = _http(CLEANUPARR_BASE, f"/api/configuration/{svc}", headers=headers)
    if status != 200 or not isinstance(cfg, dict):
        _issues.append(f"cleanuparr: GET /api/configuration/{svc} failed (HTTP {status}).")
        return False
    rows = cfg.get("instances") or []
    existing = next((r for r in rows
                     if str(r.get("name", "")).lower() == svc), None)
    if existing:
        same = (
            str(existing.get("url", "")).rstrip("/") == body["url"]
            and float(existing.get("version") or 0) == float(version)
            and str(existing.get("externalUrl") or "").rstrip("/") == external_url
            and bool(existing.get("enabled")) == body["enabled"]
        )
        if same:
            _log(f"Cleanuparr: {svc} instance already configured.")
            return True
        status, _, _ = _http(CLEANUPARR_BASE,
                             f"/api/configuration/{svc}/instances/{existing.get('id')}",
                             method="PUT", body=body, headers=headers)
        ok = status in (200, 201, 204)
    else:
        status, _, _ = _http(CLEANUPARR_BASE, f"/api/configuration/{svc}/instances",
                             method="POST", body=body, headers=headers)
        ok = status in (200, 201)
    if ok:
        _log(f"Cleanuparr: {svc} instance connected.")
    else:
        _issues.append(f"cleanuparr: saving the {svc} instance failed (HTTP {status}).")
    return ok


@arrived("cleanuparr setup")
def configure_cleanuparr():
    _log("--- Cleanuparr ---")
    if not wait_for(CLEANUPARR_BASE, "/health", "Cleanuparr"):
        return False

    username = os.environ.get("CLEANUPARR_ADMIN_USER", "admin").strip() or "admin"
    password = _cleanuparr_admin_secret()

    status, _, st = _http(CLEANUPARR_BASE, "/api/auth/status")
    if status != 200 or not isinstance(st, dict):
        _issues.append(f"cleanuparr: /api/auth/status failed (HTTP {status}).")
        return False
    setup_done = bool(st.get("setupCompleted"))
    if not setup_done:
        status, _, _ = _http(CLEANUPARR_BASE, "/api/auth/setup/account",
                             method="POST", body={"username": username, "password": password})
        if status in (200, 201):
            _log("Cleanuparr: admin account created.")
        elif status == 409:
            _log("Cleanuparr: admin account already exists; completing setup.")
        else:
            _issues.append(f"cleanuparr: creating the admin account failed (HTTP {status}).")
            return False
        status, _, _ = _http(CLEANUPARR_BASE, "/api/auth/setup/complete",
                             method="POST", body={})
        if status not in (200, 204, 409):
            _issues.append(f"cleanuparr: completing setup failed (HTTP {status}).")
            return False

    # JWT for configuration calls; when the trusted-local-address bypass is
    # already on, requests from this container are authenticated without it.
    headers = {}
    status, _, login = _http(CLEANUPARR_BASE, "/api/auth/login",
                             method="POST", body={"username": username, "password": password})
    if status == 200 and isinstance(login, dict):
        token = (login.get("tokens") or {}).get("accessToken")
        if token:
            headers["Authorization"] = f"Bearer {token}"
    status, _, st = _http(CLEANUPARR_BASE, "/api/auth/status")
    bypass = bool(isinstance(st, dict) and st.get("authBypassActive"))
    if not headers and not bypass:
        _issues.append("cleanuparr: cannot authenticate to configure it (HTTP login "
                       "failed and local-address bypass is off).")
        return False

    if not _cleanuparr_general_auth(headers):
        _issues.append("cleanuparr: enabling the trusted-local-address bypass failed.")
        return False
    if not bypass:
        _log("Cleanuparr: local-address auth bypass enabled for the SSO gateway.")

    ok = True
    ok = _cleanuparr_ensure_instance("sonarr", 4, "https://tv.innotel.us", headers) and ok
    ok = _cleanuparr_ensure_instance("radarr", 6, "https://movies.innotel.us", headers) and ok

    status, _, cfg = _http(CLEANUPARR_BASE, "/api/configuration/download_client",
                           headers=headers)
    clients = (cfg.get("clients") if isinstance(cfg, dict) else None) or []
    existing = next((c for c in clients
                     if str(c.get("typeName", "")) == "Transmission"), None)
    body = {
        "enabled": True,
        "name": "Transmission",
        "typeName": "Transmission",
        "host": "http://transmission:9091",
        "username": None,
        "password": None,
        "apiKey": None,
        "httpAuthType": "Basic",
        "httpAuthUsername": None,
        "httpAuthPassword": None,
        "urlBase": "/transmission",
        "externalUrl": None,
        "downloadDirectorySource": None,
        "downloadDirectoryTarget": None,
    }
    if existing:
        same = (
            str(existing.get("host", "")).rstrip("/") == body["host"]
            and str(existing.get("urlBase") or "").strip("/") == "transmission"
            and bool(existing.get("enabled")) == body["enabled"]
        )
        if same:
            _log("Cleanuparr: Transmission download client already configured.")
        else:
            status, _, _ = _http(
                CLEANUPARR_BASE,
                f"/api/configuration/download_client/{existing.get('id')}",
                method="PUT", body=body, headers=headers)
            if status in (200, 201, 204):
                _log("Cleanuparr: Transmission download client updated.")
            else:
                _issues.append(f"cleanuparr: saving the Transmission client failed (HTTP {status}).")
                ok = False
    else:
        status, _, _ = _http(CLEANUPARR_BASE, "/api/configuration/download_client",
                             method="POST", body=body, headers=headers)
        if status in (200, 201):
            _log("Cleanuparr: Transmission download client connected.")
        else:
            _issues.append(f"cleanuparr: saving the Transmission client failed (HTTP {status}).")
            ok = False

    if not ok:
        return False
    _results["cleanuparr"] = "configured"
    return True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _pin_summary() -> list:
    """The pinned plugin builds, for the invariants manifest.

    Never fatal: an unreadable pin file is already reported by the steps that
    install from it, and a manifest that could not be written would hide every
    other invariant from the drift check.
    """
    try:
        return [{"name": p["name"], "repo": p["repo"], "tag": p.get("tag", ""),
                 "version": p.get("version", ""), "assembly": p["assembly"],
                 "plugin_dir": p["plugin_dir"],
                 "assembly_sha256": p["assembly_sha256"]}
                for p in load_plugin_pins()]
    except (OSError, ValueError, json.JSONDecodeError):
        return []


def read_drift_verdict(path: str | None = None) -> dict:
    """The last verdict `scripts/drift-check.sh` recorded, as data.

    The check keeps its own state (`drift-last`) because it runs four times a day on
    a timer and this does not. monarch-init folds that file into status.json, so the
    one file an operator already reads after an install (`sudo cat
    /docker/appdata/init/status.json`) answers "is the stack drifted right now?"
    beside "what did init do?" - no second place to remember and no second writer,
    because init only *reads* the check's verdict and never judges the stack itself.

    Never fatal: a missing or unreadable file is reported as "not recorded yet",
    which is the truth on a host whose timer has not run since it was installed.
    """
    path = path or os.path.join(INIT_DIR, "drift-last")
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return {
            "recorded": False,
            "note": f"no verdict recorded yet at {path} - scripts/drift-check.sh writes one after each run",
        }
    verdict: dict = {"recorded": True}
    findings: list[str] = []
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or not key:
            continue
        if key == "finding":
            findings.append(value)
        elif key in ("issues", "heal_streak") and value.isdigit():
            verdict[key] = int(value)
        elif key in ("verdict", "at", "host", "manifest", "heal"):
            verdict[key] = value
    verdict["findings"] = findings
    return verdict


def build_invariants() -> dict:
    """The invariants monarch-init is supposed to maintain, as data.

    Written to /docker/appdata/init/invariants.json so scripts/drift-check.sh
    asserts against EXACTLY what monarch-init configures - one source of
    truth means the two can never drift apart. Ports are the host-published
    ones (drift-check probes localhost).
    """
    # The 2026-10-30 rollback (docs/unified.md) put the *arr apps, Jellyseerr
    # and Bazarr back, so their invariants are back too: drift-check reads
    # these blocks to assert the apps are configured the way this init left
    # them. `core` is the service that is parked, and it writes none.
    arr_apps = []
    for app in MONARCH_APPS:
        arr_apps.append({
            "svc": app["svc"],
            "port": PORTS[app["svc"]],
            "api": app["api"],
            "category": app["category"],
            "media": app["media"],
            "root_folder": f"/data/media/{app['media']}",
        })
    return {
        "version": 1,
        "arr_apps": arr_apps,
        # The names every one of those apps must answer, as written by init and
        # checkable from the host (scripts/arr-allowed-hosts.py --check).
        "arr_allowed_hosts": arr_allowlist(),
        "prowlarr": {
            "port": PORTS["prowlarr"],
            "apps": [PROWLARR_APP_IMPLS[app["svc"]] for app in MONARCH_APPS],
            "download_client": "Transmission",
        },
        "transmission": {
            "port": PORTS["transmission"],
            "categories": sorted(TRANSMISSION_CATEGORIES.keys()),
            # name -> folder, so the host side (scripts/arr-download-
            # categories.py) reconciles the same map init just applied instead
            # of carrying a second copy of it. A category whose NAME is right
            # and whose folder sits inside a library root is the failure that
            # went unnoticed - both halves have to be checkable.
            "category_paths": TRANSMISSION_CATEGORIES,
            "download_dir": "/data/torrents",
            # The WebUI keeps no local login: it is loopback-only and
            # transmission-sso is the sole route, so Cerulean is the only door.
            # Asserted live by drift-check.
            "auth_required": False,
        },
        "jellyfin": {
            "port": PORTS["jellyfin"],
            "libraries": [lib["name"] for lib in JELLYFIN_LIBRARIES],
            # The SSO button on Jellyfin's own login page: which provider it
            # offers, and which build of each plugin provides it. drift-check
            # judges the wiring live (jellyfin-oidc-sso.py,
            # jellyfin-plugin-pin.py); these are what it was configured from.
            "oidc_provider": OIDC_PROVIDER_ID,
            "oidc_client_id": MONARCH_SSO_CLIENT_ID,
            "plugin_pins": _pin_summary(),
        },
        "jellyseerr": {
            "port": PORTS["jellyseerr"],
            # Who owns it (Seerr's Owner is row id 1). Asserted live by
            # drift-check through scripts/seerr-owner.py --check.
            "owner": SEERR_OWNER,
        },
        # Bazarr keeps no local login: the Cerulean Authentik gate on
        # bazarr.<domain> is the only one (drift-check asserts exactly that).
        "bazarr": {"port": PORTS["bazarr"], "auth_type": "none"},
        "recyclarr": {"port": 7982, "instances": ["sonarr", "radarr"]},
        "cleanuparr": {
            "port": 11011,
            "instances": ["Sonarr", "Radarr"],
            "download_client": "Transmission",
            "auth_bypass": True,
        },
        "authentik": {"ldap_outpost": LDAP_OUTPOST_NAME},
    }


def main() -> int:
    _log(f"monarch-init starting (user '{USER}').")
    _log("Timeout for each service: up to 15 minutes on first boot while images start.")

    configure_jellyfin()
    configure_authentik_ldap()
    configure_jellyfin_ldap()
    configure_jellyfin_oidc()
    configure_livetv()
    configure_monarch_apps()
    configure_prowlarr()
    configure_transmission()
    configure_bazarr()
    configure_jellyseerr()
    configure_recyclarr()
    configure_cleanuparr()

    try:
        os.makedirs(INIT_DIR, exist_ok=True)
        with open(os.path.join(INIT_DIR, "status.json"), "w", encoding="utf-8") as fh:
            json.dump(
                {"user": USER, "results": _results, "issues": _issues,
                 "drift": read_drift_verdict()},
                fh, indent=2,
            )
        ensure_owner(os.path.join(INIT_DIR, "status.json"))
        with open(os.path.join(INIT_DIR, "invariants.json"), "w", encoding="utf-8") as fh:
            json.dump(build_invariants(), fh, indent=2)
        ensure_owner(os.path.join(INIT_DIR, "invariants.json"))
        _log(f"invariants manifest written to {INIT_DIR}/invariants.json")
    except OSError as exc:
        _log(f"WARNING: could not write {INIT_DIR}/status.json or invariants.json: {exc}")

    _log("=" * 60)
    _log("SUMMARY")
    for svc, state in _results.items():
        _log(f"  {svc:16s} {state}")
    # The stack's own verdict, not init's: read from drift-check's file rather than
    # judged here, so "init said everything is configured" cannot be mistaken for
    # "the live stack is healthy" (they are different questions, and the second one
    # belongs to the check that actually probes the services).
    drift = read_drift_verdict()
    if drift.get("recorded"):
        _log(f"  drift            {drift.get('verdict')} at {drift.get('at')} "
             f"({drift.get('issues')} issue(s), heal={drift.get('heal')})")
    else:
        _log(f"  drift            {drift.get('note')}")
    if _issues:
        _log("")
        _log("MANUAL ACTIONS NEEDED:")
        for issue in _issues:
            _log(f"  * {issue}")
    else:
        _log("")
        _log("Everything the automation could reach is configured. Remaining manual "
             "steps are only the external ones: Stripe keys/domains in .env, "
             "indexers in Prowlarr, and adding paid users/groups in Authentik.")
    _log("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())