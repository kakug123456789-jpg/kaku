"""Unit tests for automatic SQLite rolling backup cadence & rotation."""

import os
import tempfile
import time
import unittest

from brain.memory.memory_manager import MemoryManager


class TestBackupCadence(unittest.TestCase):
    def test_backup_if_stale_skips_fresh_and_rotates(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "kaku_memory.sqlite")
            bak_dir = os.path.join(td, "backups")
            mm = MemoryManager(db_path=db_path)

            first = mm.backup_database_if_stale(bak_dir, max_age_hours=6.0, max_backups=3)
            self.assertIsNotNone(first)
            self.assertTrue(os.path.isfile(first))

            # Immediate repeat skips redundant snapshot
            self.assertIsNone(mm.backup_database_if_stale(bak_dir, max_age_hours=6.0, max_backups=3))

            # Backdate newest backup > 6h and verify fresh snapshot runs
            old_ts = time.time() - (7 * 3600)
            os.utime(first, (old_ts, old_ts))
            second = mm.backup_database_if_stale(bak_dir, max_age_hours=6.0, max_backups=3)
            self.assertIsNotNone(second)
            self.assertEqual(len([f for f in os.listdir(bak_dir) if f.endswith(".sqlite")]), 2 if second != first else 1)

            # Confirm rotation caps at max_backups=3
            for i in range(4):
                p = os.path.join(bak_dir, f"kaku_memory_20250101_00000{i}.sqlite")
                with open(p, "wb") as f:
                    f.write(b"old")
                ts = time.time() - (10000 - i * 100)
                os.utime(p, (ts, ts))
            mm.backup_database(bak_dir, max_backups=3)
            remaining = [f for f in os.listdir(bak_dir) if f.startswith("kaku_memory_") and f.endswith(".sqlite")]
            self.assertLessEqual(len(remaining), 3)


if __name__ == "__main__":
    unittest.main()
