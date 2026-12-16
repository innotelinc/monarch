#!/usr/bin/env python3
"""seerr-oidc.py — wire Cerulean Authentik OIDC beside Jellyfin sign-in in Seerr.

Seerr's OIDC support (the `seerr-team/seerr:preview-new-oidc` build) is driven
from two places: an Authentik OIDC application with the Seerr callback URIs,
and the `main.oidcLogin` + `oidc.providers` blocks in Seerr's `settings.json`.
There is no settings API for the provider list in this build, so `--apply`
edits `settings.json` atomically (owned by the stack's UID 1000) and restarts
the `jellyseerr` container so it loads the file. Jellyfin sign-in is never
changed; users keep both buttons.

`--apply` is idempotent:
  * creates (or updates) the Authentik OAuth2 provider/client `monarch-seerr`;
  * creates the `monarch-seerr` application and binds it to the SSO group
    (`SSO_REQUIRED_GROUP`, default `cerulean-platform`) so identities outside
    the group cannot use the SSO button;
  * registers `https://<applicationUrl>/login` and
    `https://<applicationUrl>/profile/settings/linked-accounts`;
  * writes the provider into `settings.json` and enables `main.oidcLogin`;
  * restarts `jellyseerr` and waits for `/api/v1/settings/public` to advertise
    the Authentik provider.

`--check` is read-only and is what `scripts/drift-check.sh` runs. Exit codes
follow the house rule: 0 ok, 1 drift/failure, 2 cannot run (missing settings,
no Authentik credentials, endpoint unreachable).

Usage:
    python3 scripts/seerr-oidc.py --check
    python3 scripts/seerr-oidc.py --apply
    python3 scripts/seerr-oidc.py --apply --no-restart
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS = Path(os.environ.get("SEERR_SETTINGS",
                                       "/docker/appdata/jellyseerr/settings.json"))
DEFAULT_URL = os.environ.get("SEERR_URL", "http://127.0.0.1:5055")
CLIENT_ID = "monarch-seerr"
PROVIDER_NAME = "Monarch Seerr"
APP_SLUG = "monarch-seerr"
APP_NAME = "Monarch Seerr"
APP_URL = "https://req.innotel.us"
PROVIDER_SLUG = "authentik"
LOGO = "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/authentik.png"
REDIRECT_PATHS = ("/login", "/profile/settings/linked-accounts")
SSO_GROUP_DEFAULT = "cerulean-platform"


class CannotRun(RuntimeError):
    """The check cannot make a judgement (missing config, unreachable API)."""


def read_env(path: Path) -> dict:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def pick(env: dict, *names: str, default: str = "") -> str:
    for name in names:
        if os.environ.get(name):
            return os.environ[name].strip()
    for name in names:
        if env.get(name):
            return env[name].strip()
    return default


class AuthentikApi:
    def __init__(self, base: str, token: str):
        base = base.rstrip("/")
        if not base.endswith("/api/v3"):
            base += "/api/v3"
        self.api = base
        self.token = token

    def call(self, method: str, path: str, body=None, params=None):
        url = self.api + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", "replace")
                try:
                    return resp.status, json.loads(raw) if raw else None, raw
                except ValueError:
                    return resp.status, None, raw
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", "replace")
            try:
                return err.code, json.loads(raw), raw
            except ValueError:
                return err.code, None, raw
        except OSError as err:
            raise CannotRun(f"cannot reach Authentik at {self.api} ({err})") from None


def provider_uris(application_url: str) -> list[dict]:
    base = application_url.rstrip("/")
    return [{"matching_mode": "strict",
             "url": base + path,
             "redirect_uri_type": "authorization"} for path in REDIRECT_PATHS]


def _flow_pk(api: AuthentikApi, slug: str) -> str:
    status, data, _ = api.call("GET", "/flows/instances/", params={"slug": slug})
    if status == 200 and isinstance(data, dict):
        for flow in data.get("results", []):
            if flow.get("slug") == slug:
                return flow["pk"]
    raise CannotRun(f"Authentik flow {slug!r} not found")


def _signing_key(api: AuthentikApi) -> str:
    status, data, _ = api.call("GET", "/crypto/certificatekeypairs/",
                               params={"has_key": "true", "page_size": 200})
    if status == 200 and isinstance(data, dict) and data.get("results"):
        return data["results"][0]["pk"]
    raise CannotRun("no Authentik signing keypair found")


def _scope_mappings(api: AuthentikApi) -> list[str]:
    status, data, _ = api.call("GET", "/propertymappings/provider/scope/",
                               params={"page_size": 200})
    if status != 200 or not isinstance(data, dict):
        raise CannotRun("cannot list Authentik OAuth scope mappings")
    wanted = {"openid": None, "email": None, "profile": None, "groups": None}
    by_scope: dict[str, list[dict]] = {}
    for row in data.get("results", []):
        by_scope.setdefault(str(row.get("scope_name", "")), []).append(row)
    chosen = []
    for scope in wanted:
        rows = by_scope.get(scope) or []
        if rows:
            # Prefer the estate's custom mappings when present, else the
            # default one; both expose the same standard claim.
            rows.sort(key=lambda r: (0 if "Innotel" in str(r.get("name", "")) else 1))
            chosen.append(rows[0]["pk"])
    if not chosen:
        raise CannotRun("no Authentik OAuth scope mappings found")
    return chosen


def ensure_provider(api: AuthentikApi, apply: bool, application_url: str,
                    env: dict) -> tuple[dict | None, str, bool]:
    status, data, raw = api.call("GET", "/providers/oauth2/", params={"page_size": 200})
    if status != 200 or not isinstance(data, dict):
        raise CannotRun(f"Authentik providers/oauth2 list failed (HTTP {status}): {raw[:200]}")
    providers = data.get("results", [])
    existing = next((p for p in providers
                     if p.get("client_id") == CLIENT_ID or p.get("name") == PROVIDER_NAME), None)
    wanted = provider_uris(application_url)
    changed = False

    if existing:
        current = []
        for entry in existing.get("redirect_uris") or []:
            if isinstance(entry, dict):
                url = entry.get("url")
                if url:
                    current.append({"matching_mode": entry.get("matching_mode", "strict"),
                                    "url": url,
                                    "redirect_uri_type": entry.get("redirect_uri_type", "authorization")})
            elif entry:
                current.append({"matching_mode": "strict", "url": str(entry),
                                "redirect_uri_type": "authorization"})
        known = {x["url"] for x in current}
        missing = [x for x in wanted if x["url"] not in known]
        if missing:
            if apply:
                merged = current + missing
                st, updated, out = api.call("PATCH",
                                            f"/providers/oauth2/{existing['pk']}/",
                                            body={"redirect_uris": merged})
                if st != 200:
                    raise CannotRun(f"updating provider redirect URIs failed (HTTP {st}): {out[:250]}")
                existing = updated if isinstance(updated, dict) else existing
                changed = True
            else:
                changed = True  # reports drift in check mode
        provider = existing
        secret = str(provider.get("client_secret") or "")
        if not secret:
            st, detail, out = api.call("GET", f"/providers/oauth2/{provider['pk']}/")
            if st != 200 or not isinstance(detail, dict):
                raise CannotRun(f"cannot read provider {provider['pk']} (HTTP {st})")
            secret = str(detail.get("client_secret") or "")
        if not secret:
            raise CannotRun("Authentik provider has no client_secret")
        return provider, secret, changed

    if not apply:
        return None, "", True

    ref_client = pick(env, "MONARCH_SSO_CLIENT_ID", default="monarch-media")
    ref = next((p for p in providers if p.get("client_id") == ref_client), None)
    if ref is None:
        ref = next((p for p in providers
                    if any("sso/OIDC/Callback" in (str(x.get("url", "") if isinstance(x, dict) else x))
                           for x in (p.get("redirect_uris") or []))), None)
    body = {
        "name": PROVIDER_NAME,
        "client_id": CLIENT_ID,
        "client_type": "confidential",
        "redirect_uris": wanted,
    }
    if ref:
        for key in ("authorization_flow", "invalidation_flow", "signing_key",
                    "property_mappings", "sub_mode", "issuer_mode",
                    "include_claims_in_id_token", "grant_types"):
            if ref.get(key) is not None:
                body[key] = ref[key]
    if not body.get("authorization_flow"):
        body["authorization_flow"] = _flow_pk(api, "default-provider-authorization-explicit-consent")
    if not body.get("invalidation_flow"):
        body["invalidation_flow"] = _flow_pk(api, "default-provider-invalidation-flow")
    if not body.get("signing_key"):
        body["signing_key"] = _signing_key(api)
    if not body.get("property_mappings"):
        body["property_mappings"] = _scope_mappings(api)
    body.setdefault("sub_mode", "hashed_user_id")
    body.setdefault("issuer_mode", "per_provider")
    body.setdefault("include_claims_in_id_token", True)
    body.setdefault("grant_types", ["authorization_code", "refresh_token"])
    st, created, out = api.call("POST", "/providers/oauth2/", body=body)
    if st not in (200, 201) or not isinstance(created, dict):
        raise CannotRun(f"creating provider failed (HTTP {st}): {out[:300]}")
    secret = str(created.get("client_secret") or "")
    if not secret:
        st, detail, _ = api.call("GET", f"/providers/oauth2/{created['pk']}/")
        if st == 200 and isinstance(detail, dict):
            secret = str(detail.get("client_secret") or "")
    if not secret:
        raise CannotRun("Authentik created the provider but returned no client_secret")
    return created, secret, True


def ensure_application(api: AuthentikApi, apply: bool, provider_pk, env: dict):
    status, data, raw = api.call("GET", "/core/applications/",
                                 params={"slug": APP_SLUG, "page_size": 200})
    if status != 200 or not isinstance(data, dict):
        raise CannotRun(f"Authentik applications list failed (HTTP {status}): {raw[:200]}")
    app = next((a for a in data.get("results", []) if a.get("slug") == APP_SLUG), None)
    changed = False
    if app is None:
        if not apply:
            return None, None, True
        st, created, out = api.call("POST", "/core/applications/", body={
            "name": APP_NAME, "slug": APP_SLUG, "provider": provider_pk,
            "launch_url": APP_URL, "open_in_new_tab": False,
            "policy_engine_mode": "any",
        })
        if st not in (200, 201) or not isinstance(created, dict):
            raise CannotRun(f"creating application failed (HTTP {st}): {out[:300]}")
        app = created
        changed = True
    elif str(app.get("provider")) != str(provider_pk):
        if not apply:
            changed = True
        else:
            st, updated, out = api.call("PATCH", f"/core/applications/{APP_SLUG}/",
                                        body={"provider": provider_pk})
            if st != 200:
                raise CannotRun(f"updating application provider failed (HTTP {st}): {out[:300]}")
            app = updated if isinstance(updated, dict) else app
            changed = True

    pbm = app.get("pbm_uuid") or app.get("pk")
    group_name = pick(env, "SSO_REQUIRED_GROUP", default=SSO_GROUP_DEFAULT)
    st, groups, raw = api.call("GET", "/core/groups/",
                               params={"name": group_name, "superuser_full_list": "true"})
    group = None
    if st == 200 and isinstance(groups, dict):
        group = next((g for g in groups.get("results", [])
                      if g.get("name") == group_name), None)
    if group is None:
        raise CannotRun(f"Authentik group {group_name!r} not found")
    st, bindings, raw = api.call("GET", "/policies/bindings/",
                                 params={"target": pbm, "page_size": 200})
    if st != 200 or not isinstance(bindings, dict):
        raise CannotRun(f"Authentik policy bindings list failed (HTTP {st}): {raw[:200]}")
    bound = any(b.get("group") == group["pk"] and b.get("enabled", True)
                for b in bindings.get("results", []))
    if not bound:
        if not apply:
            changed = True
        else:
            st, created, out = api.call("POST", "/policies/bindings/", body={
                "target": pbm, "group": group["pk"], "order": 0,
                "negate": False, "enabled": True,
            })
            if st not in (200, 201):
                raise CannotRun(f"binding application to {group_name} failed (HTTP {st}): {out[:300]}")
            bound = True
            changed = True
    return app, bound, changed


def desired_provider(secret: str, public_base: str) -> dict:
    return {
        "slug": PROVIDER_SLUG,
        "name": "Authentik",
        "logo": LOGO,
        "issuerUrl": f"{public_base.rstrip('/')}/application/o/{APP_SLUG}/",
        "clientId": CLIENT_ID,
        "clientSecret": secret,
        "scopes": "openid profile email",
        "requiredClaims": "",
        "newUserLogin": True,
    }


def load_settings(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as err:
        raise CannotRun(f"cannot read {path} ({err})") from None
    except json.JSONDecodeError:
        raise CannotRun(f"{path} is not JSON") from None
    if not isinstance(payload, dict):
        raise CannotRun(f"{path} is not a JSON object")
    return payload


def write_settings(path: Path, payload: dict) -> None:
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    tmp = path.with_name(path.name + ".tmp-seerr-oidc")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, mode)
    try:
        os.chown(tmp, 1000, 1000)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chown(path, 1000, 1000)
    except OSError:
        pass


def settings_match(payload: dict, wanted: dict) -> tuple[bool, str]:
    main = payload.get("main") if isinstance(payload.get("main"), dict) else {}
    if main.get("oidcLogin") is not True:
        return False, "main.oidcLogin is not true"
    providers = ((payload.get("oidc") or {}).get("providers")
                 if isinstance(payload.get("oidc"), dict) else None) or []
    current = next((p for p in providers
                    if isinstance(p, dict) and p.get("slug") == PROVIDER_SLUG), None)
    if not current:
        return False, f"oidc.providers has no {PROVIDER_SLUG!r} entry"
    for key in ("name", "issuerUrl", "clientId", "scopes", "requiredClaims", "newUserLogin"):
        if current.get(key) != wanted[key]:
            return False, f"oidc provider {key} differs from the configured value"
    if not current.get("clientSecret"):
        return False, "oidc provider clientSecret is empty"
    if current.get("clientSecret") != wanted["clientSecret"]:
        return False, "oidc provider clientSecret does not match Authentik"
    return True, ""


def apply_settings(payload: dict, wanted: dict) -> bool:
    changed = False
    main = payload.setdefault("main", {})
    if main.get("oidcLogin") is not True:
        main["oidcLogin"] = True
        changed = True
    oidc = payload.setdefault("oidc", {})
    if not isinstance(oidc, dict):
        oidc = {}
        payload["oidc"] = oidc
    providers = oidc.get("providers")
    if not isinstance(providers, list):
        providers = []
        oidc["providers"] = providers
    current = next((p for p in providers
                    if isinstance(p, dict) and p.get("slug") == PROVIDER_SLUG), None)
    if current is None:
        providers.append(wanted)
        changed = True
    elif current != wanted:
        current.clear()
        current.update(wanted)
        changed = True
    return changed


def public_providers(base_url: str) -> list | None:
    url = base_url.rstrip("/") + "/api/v1/settings/public"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            payload = json.load(resp)
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload.get("openIdProviders") or []


def restart_jellyseerr() -> bool:
    try:
        proc = subprocess.run(["docker", "restart", "jellyseerr"],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true",
                        help="create/update the Authentik app and Seerr settings, then restart Seerr")
    parser.add_argument("--check", action="store_true",
                        help="read-only check (the default)")
    parser.add_argument("--settings", type=Path,
                        default=Path(os.environ.get("SEERR_SETTINGS", str(DEFAULT_SETTINGS))))
    parser.add_argument("--url", default=os.environ.get("SEERR_URL", DEFAULT_URL))
    parser.add_argument("--no-restart", action="store_true",
                        help="with --apply: write settings.json but do not restart Seerr")
    args = parser.parse_args(argv)
    apply = bool(args.apply)
    print(f"seerr-oidc [{'apply' if apply else 'check'}] {args.settings}")

    env = read_env(REPO_ROOT / ".env")
    token = pick(env, "AUTHENTIK_BOOTSTRAP_TOKEN", "AUTHENTIK_API_TOKEN")
    if not token:
        print("seerr-oidc: no Authentik API token (AUTHENTIK_BOOTSTRAP_TOKEN) available",
              file=sys.stderr)
        return 2
    api_base = pick(env, "AUTHENTIK_API_URL", "AUTHENTIK_BASE_URL",
                    "MONARCH_SSO_AUTHENTIK_BASE", default="https://auth.innotel.us")
    public_base = pick(env, "MONARCH_SSO_AUTHENTIK_BASE", "AUTHENTIK_PUBLIC_URL",
                       "AUTHENTIK_BASE_URL", default="https://auth.innotel.us")
    api = AuthentikApi(api_base, token)

    try:
        settings = load_settings(args.settings)
    except CannotRun as err:
        print(f"seerr-oidc: {err}", file=sys.stderr)
        return 2

    application_url = str(((settings.get("main") or {}).get("applicationUrl") or APP_URL)).strip()
    if not application_url:
        application_url = APP_URL

    try:
        provider, secret, provider_changed = ensure_provider(
            api, apply, application_url, env)
        if provider is None:
            print("DRIFT: Authentik provider 'monarch-seerr' does not exist")
            return 1
        app, bound, app_changed = ensure_application(api, apply, provider["pk"], env)
        if app is None:
            print("DRIFT: Authentik application 'monarch-seerr' does not exist")
            return 1
    except CannotRun as err:
        print(f"seerr-oidc: {err}", file=sys.stderr)
        return 2

    wanted = desired_provider(secret, public_base)
    matches, reason = settings_match(settings, wanted)
    if apply:
        settings_changed = apply_settings(settings, wanted)
        if settings_changed:
            write_settings(args.settings, settings)
            print("updated settings.json (oidcLogin + Authentik provider)")
        if provider_changed:
            print("updated Authentik provider redirect URIs")
        if app_changed:
            print("updated Authentik application / group binding")
        if settings_changed and not args.no_restart:
            if not restart_jellyseerr():
                print("seerr-oidc: settings written but restarting jellyseerr failed",
                      file=sys.stderr)
                return 2
            deadline = time.time() + 90
            ok = False
            while time.time() < deadline:
                providers = public_providers(args.url)
                if providers is not None and any(
                        isinstance(p, dict) and p.get("slug") == PROVIDER_SLUG
                        for p in providers):
                    ok = True
                    break
                time.sleep(3)
            if not ok:
                print("seerr-oidc: Seerr did not advertise the Authentik provider "
                      "within 90s after restart", file=sys.stderr)
                return 1
            print("restarted jellyseerr; public settings advertise 'authentik'")
        if not settings_changed and not provider_changed and not app_changed:
            print("ok: Seerr OIDC and Authentik binding already current")
        else:
            print("ok: Seerr OIDC configured")
        return 0

    failures = []
    if provider_changed:
        failures.append("Authentik provider redirect URIs are incomplete")
    if app_changed or not bound:
        failures.append("Authentik application is missing its group binding")
    if not matches:
        failures.append(f"Seerr settings: {reason}")
    providers = public_providers(args.url)
    if providers is None:
        print("seerr-oidc: Seerr public settings unreachable at " + args.url,
              file=sys.stderr)
        return 2
    if not any(isinstance(p, dict) and p.get("slug") == PROVIDER_SLUG for p in providers):
        failures.append("Seerr's public settings do not advertise the Authentik provider")
    if failures:
        for item in failures:
            print("DRIFT: " + item)
        return 1
    print("ok: Seerr offers Authentik OIDC beside Jellyfin sign-in")
    print(f"  provider      {PROVIDER_NAME} ({CLIENT_ID})")
    print(f"  issuer        {wanted['issuerUrl']}")
    print("  jellyfin      mediaServerLogin stays enabled")
    return 0


if __name__ == "__main__":
    sys.exit(main())
