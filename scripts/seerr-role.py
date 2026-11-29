#!/usr/bin/env python3
"""seerr-role.py — set any Seerr account's role, including the Owner's.

WHY THIS EXISTS
---------------
Seerr's API decides who may change a role, and the answer is narrower than the
operator expects. Measured in the image this stack runs
(`ghcr.io/seerr-team/seerr@sha256:aadee014…`, v3.5.2), `dist/routes/user/index.js`:

    // Only let the owner grant admin privileges
    const canMakePermissionsChange = (permissions, user) =>
      !(hasPermission(Permission.ADMIN, permissions) && user?.id !== 1);
    // Only the owner can modify another admin's account
    const canModifyUser = (user, requester) => ...

Both `PUT /api/v1/user` and `PUT /api/v1/user/:id` apply those guards, and the
users screen in the UI is the same endpoint. The consequences, all of them seen
on this estate:

  * an admin who is **not row id 1** gets `403 You do not have permission to
    grant this level of access` when promoting anybody — so from the `admin`
    account the role control appears broken for every user;
  * that admin also cannot edit a **fellow admin** at all, not even to take
    admin away;
  * the **Owner** is `user.id === 1` and no endpoint can move or demote it (see
    `seerr-owner.py` for why the badge, and the right to grant admin, follow the
    row id rather than a permission).

`Permission.ADMIN` (bit 2) is the capability behind the "Admin" role. Every other
bit — requests, auto-approve, 4K, issue management, blocklist, watchlist — is
independent, and this script only ever flips bit 2, leaving the rest of each
account's capability mask exactly as it was.

It is a database write rather than a call for the same reason `seerr-owner.py`
is: the API is the thing refusing.

USAGE
-----
    python3 scripts/seerr-role.py --list                    # every account's role
    python3 scripts/seerr-role.py --account cola            # one account's role
    python3 scripts/seerr-role.py --account cola --role admin --apply
    python3 scripts/seerr-role.py --account dhunter --role user --apply
    python3 scripts/seerr-role.py --db /path/db.sqlite3 --list

A run that would change something reports it and exits 1 unless `--apply` is
given, so it is safe to run for a look. Re-running an --apply is a no-op.

Demoting row id 1 is allowed on purpose — that is the case the UI refuses — and
it is recoverable, because id 1 stays the Owner and can always be given admin
back with `--account <owner> --role admin --apply`.

Runs on the media host, where Seerr's database is bind-mounted at
`/docker/appdata/jellyfin/db/db.sqlite3`-style paths; the default is
`/docker/appdata/jellyseerr/db/db.sqlite3` and `SEERR_DB` overrides it. Seerr may
be running: the write is one transaction (SQLite WAL).

Exit codes: 0 = the account is already in the requested role, or --apply made it
so; 1 = the role differs and --apply was not given; 2 = cannot run (no database,
no such account, ambiguous name).
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

DEFAULT_DB = Path(os.environ.get("SEERR_DB", "/docker/appdata/jellyseerr/db/db.sqlite3"))
# Permission.ADMIN (server/lib/permissions.ts). The only bit this script touches:
# it is what the users screen calls the Admin role.
ADMIN_PERMISSION = 2
ROLES = ("admin", "user")
# Columns that name the account, in the order a person would recognise it.
NAME_COLUMNS = ("jellyfinUsername", "username", "email")


class SeerrError(RuntimeError):
    pass


def connect(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SeerrError(
            f"no Seerr database at {path} — pass --db, or run this on the media host"
        )
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    return db


def is_admin(permissions: int | None) -> bool:
    return bool(int(permissions or 0) & ADMIN_PERMISSION)


def role_of(row: sqlite3.Row) -> str:
    return "admin" if is_admin(row["permissions"]) else "user"


def name_of(row: sqlite3.Row) -> str:
    for column in NAME_COLUMNS:
        try:
            value = row[column]
        except IndexError:
            continue
        if value:
            return str(value)
    return f"id {row['id']}"


def describe(row: sqlite3.Row) -> str:
    return (
        f"id {row['id']:<4} {name_of(row):<28} {role_of(row):<6} "
        f"permissions {int(row['permissions'] or 0)}"
    )


def accounts(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(db.execute(
        "SELECT id, jellyfinUsername, username, email, permissions "
        "FROM user ORDER BY id"
    ))


def find_account(db: sqlite3.Connection, account: str) -> sqlite3.Row:
    wanted = account.strip().casefold()
    matches = [
        row for row in accounts(db)
        if any(str(row[c] or "").strip().casefold() == wanted
               for c in NAME_COLUMNS if c in row.keys())
    ]
    if not matches:
        raise SeerrError(
            f"no Seerr account matches {account!r} — the account has to sign in "
            f"once (Jellyfin/Cerulean) before it has a row"
        )
    if len(matches) > 1:
        raise SeerrError(
            f"{account!r} matches more than one account: "
            + ", ".join(f"id {row['id']} ({name_of(row)})" for row in matches)
        )
    return matches[0]


def set_role(db: sqlite3.Connection, user_id: int, admin: bool) -> tuple[int, int]:
    """Flip bit 2 on one row. Returns (before, after). Never renumbers anything."""
    row = db.execute("SELECT permissions FROM user WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        raise SeerrError(f"no user row {user_id}")
    before = int(row["permissions"] or 0)
    after = before | ADMIN_PERMISSION if admin else before & ~ADMIN_PERMISSION
    if after != before:
        with db:
            db.execute("UPDATE user SET permissions = ? WHERE id = ?", (after, user_id))
    return before, after


def report(db: sqlite3.Connection) -> int:
    rows = accounts(db)
    if not rows:
        print("seerr-role: no accounts yet — Seerr has not been set up", file=sys.stderr)
        return 2
    for row in rows:
        marker = "  <- Owner" if row["id"] == 1 else ""
        print(f"  {describe(row)}{marker}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Set any Seerr account's role (Admin/User), including the Owner's."
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--list", action="store_true", help="report every account's role")
    parser.add_argument("--account", help="Jellyfin login name, Seerr username or email")
    parser.add_argument("--role", choices=ROLES, help="the role the account should have")
    parser.add_argument("--apply", action="store_true", help="write the change")
    args = parser.parse_args(argv)

    try:
        db = connect(args.db)
    except SeerrError as error:
        print(f"seerr-role: {error}", file=sys.stderr)
        return 2

    try:
        if args.list or not args.account:
            return report(db)

        try:
            row = find_account(db, args.account)
        except SeerrError as error:
            print(f"seerr-role: {error}", file=sys.stderr)
            return 2

        if not args.role:
            print(f"  {describe(row)}{'  <- Owner' if row['id'] == 1 else ''}")
            return 0

        wanted_admin = args.role == "admin"
        before, after = set_role(db, row["id"], wanted_admin) if args.apply else (
            int(row["permissions"] or 0),
            int(row["permissions"] or 0) | ADMIN_PERMISSION if wanted_admin
            else int(row["permissions"] or 0) & ~ADMIN_PERMISSION,
        )
        current = "admin" if is_admin(before) else "user"
        print(f"  {describe(row)}{'  <- Owner' if row['id'] == 1 else ''}")

        if before == after:
            print(f"\nok: {args.account!r} is already {args.role}")
            return 0
        if not args.apply:
            print(f"\n{args.account!r} is {current}, not {args.role} "
                  f"(permissions {before} -> {after}).\n"
                  f"re-run with --apply to write it.")
            return 1

        print(f"\nok: {args.account!r} is now {args.role} (permissions {before} -> {after})")
        if row["id"] == 1 and not wanted_admin:
            print("note: id 1 is still the Owner; give it admin back with "
                  f"--account {args.account!r} --role admin --apply", file=sys.stderr)
        return 0
    except sqlite3.Error as error:
        print(f"seerr-role: the write failed and was rolled back ({error})", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
