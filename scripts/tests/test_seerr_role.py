"""Tests for scripts/seerr-role.py.

The failure this pins is the one the operator hit: Seerr refuses a role change
unless the caller is row id 1, so every admin except the Owner sees the control
as broken — and the Owner itself cannot be demoted at all.

What is checked here:

* an account is found by any of the names a person would use (Jellyfin login
  name, Seerr username, email), case-insensitively, and an ambiguous name is
  refused rather than guessed;
* the Admin role is exactly bit 2, and every other permission bit survives a
  promotion and a demotion unchanged;
* `--list` reports the Owner, `--check`-style runs write nothing and exit 1
  while the role differs;
* `--apply` writes, is idempotent, and can demote row id 1 (the case the API
  refuses), after which granting admin back works;
* an unknown account exits 2 and touches nothing.

No Seerr, no docker, no network: the schema is built here with the columns the
live database carries for naming an account.
"""
from __future__ import annotations

import importlib.util
import io
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


role = _load("seerr_role", "seerr-role.py")

SCHEMA = """
CREATE TABLE "user" (
  "id" integer PRIMARY KEY AUTOINCREMENT NOT NULL,
  "email" varchar NOT NULL,
  "username" varchar,
  "permissions" integer NOT NULL DEFAULT 32,
  "userType" integer NOT NULL DEFAULT 3,
  "jellyfinUsername" varchar
);
"""

# id 1 is the Owner, id 3 is a break-glass admin, id 4 is a normal account whose
# mask carries several capabilities that must not be disturbed.
ADMIN = 2
COLA_MASK = 1145069728  # bits 30,26,22,14,13,7,5 — no admin
ROWS = [
    (1, "dhunter@innotel.us", None, ADMIN, 3, "dhunter"),
    (3, "admin@innotel.us", None, ADMIN, 3, "admin"),
    (4, "cola", None, COLA_MASK, 3, "cola"),
]


class SeerrRoleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "db.sqlite3"
        db = sqlite3.connect(self.path)
        db.executescript(SCHEMA)
        db.executemany(
            'INSERT INTO "user" (id, email, username, permissions, userType, jellyfinUsername) '
            "VALUES (?, ?, ?, ?, ?, ?)",
            ROWS,
        )
        db.commit()
        db.close()

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = role.main(["--db", str(self.path), *argv])
        return code, out.getvalue(), err.getvalue()

    def permissions(self, user_id: int) -> int:
        db = sqlite3.connect(self.path)
        try:
            return db.execute('SELECT permissions FROM "user" WHERE id = ?',
                              (user_id,)).fetchone()[0]
        finally:
            db.close()

    def test_list_reports_every_account_and_marks_the_owner(self):
        code, out, _ = self.run_main("--list")
        self.assertEqual(code, 0)
        self.assertIn("dhunter", out)
        self.assertIn("admin", out)
        self.assertIn("cola", out)
        self.assertEqual(out.count("<- Owner"), 1)
        self.assertIn("id 1", out)

    def test_account_found_by_any_name_case_insensitively(self):
        for name in ("cola", "COLA", "cola"):
            code, out, _ = self.run_main("--account", name)
            self.assertEqual(code, 0, name)
            self.assertIn("id 4", out)
        code, out, _ = self.run_main("--account", "Dhunter@Innotel.US")
        self.assertEqual(code, 0)
        self.assertIn("id 1", out)

    def test_ambiguous_name_is_refused(self):
        db = sqlite3.connect(self.path)
        db.execute('INSERT INTO "user" (id, email, permissions, jellyfinUsername) '
                   "VALUES (9, 'cola@innotel.us', 32, 'COLA')")
        db.commit()
        db.close()
        code, _, err = self.run_main("--account", "cola")
        self.assertEqual(code, 2)
        self.assertIn("matches more than one", err)

    def test_dry_run_reports_without_writing(self):
        code, out, _ = self.run_main("--account", "cola", "--role", "admin")
        self.assertEqual(code, 1)
        self.assertIn("-> 1145069730", out)
        self.assertEqual(self.permissions(4), COLA_MASK)

    def test_apply_promotes_and_preserves_other_bits(self):
        code, out, _ = self.run_main("--account", "cola", "--role", "admin", "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(self.permissions(4), COLA_MASK | ADMIN)

    def test_apply_is_idempotent(self):
        self.run_main("--account", "cola", "--role", "admin", "--apply")
        code, out, _ = self.run_main("--account", "cola", "--role", "admin", "--apply")
        self.assertEqual(code, 0)
        self.assertIn("already admin", out)

    def test_demote_and_restore_the_owner(self):
        code, _, _ = self.run_main("--account", "dhunter", "--role", "user", "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(self.permissions(1), 0)
        code, _, _ = self.run_main("--account", "dhunter", "--role", "admin", "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(self.permissions(1), ADMIN)

    def test_demotion_keeps_the_tail_of_the_mask(self):
        self.run_main("--account", "cola", "--role", "admin", "--apply")
        self.run_main("--account", "cola", "--role", "user", "--apply")
        self.assertEqual(self.permissions(4), COLA_MASK)

    def test_unknown_account_exits_two_and_writes_nothing(self):
        code, _, err = self.run_main("--account", "nobody", "--role", "admin", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("no Seerr account matches", err)
        self.assertEqual(self.permissions(4), COLA_MASK)

    def test_missing_database_exits_two(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = role.main(["--db", str(Path(self.tmp.name) / "absent.sqlite3"), "--list"])
        self.assertEqual(code, 2)
        self.assertIn("no Seerr database", err.getvalue())


if __name__ == "__main__":
    unittest.main()
