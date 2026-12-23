"""Checks of permission tables saved by older versions. They need neither root nor Slurm."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.d_aquila import complete_permissions, default_permission_matrix  # noqa: E402

OLD = {
    "dashboard.view": ["admin", "operator", "viewer"],
    "jobs.view": ["admin", "operator", "viewer"],
    "jobs.submit": ["admin", "operator"],
    "approvals.request": ["admin", "operator", "viewer"],
    "access.manage": ["admin"],
}


class SavedPermissions(unittest.TestCase):
    def test_nothing_saved_gives_the_defaults(self):
        self.assertEqual(complete_permissions({}), default_permission_matrix())

    def test_old_table_keeps_viewing_and_does_not_open_submitting(self):
        table = complete_permissions(OLD)
        for key in ("dashboard.view", "jobs.view", "approvals.request"):
            self.assertIn("user", table[key], key)
        self.assertNotIn("user", table["jobs.submit"])
        self.assertNotIn("user", table["ops.view"])
        self.assertIn("user", table["racks.view"])

    def test_opening_submitting_later_keeps_viewing(self):
        table = complete_permissions(OLD)
        table["jobs.submit"] = [*table["jobs.submit"], "user"]
        again = complete_permissions(table)
        self.assertEqual(again, table)
        self.assertIn("user", again["jobs.view"])

    def test_shutting_everyone_out_is_respected(self):
        table = {key: ["admin"] for key in default_permission_matrix()}
        self.assertEqual(complete_permissions(table), table)


if __name__ == "__main__":
    unittest.main()
