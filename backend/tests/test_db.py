import threading
import unittest
from unittest.mock import MagicMock, patch

import db


class PinnedTransactionTests(unittest.TestCase):
    """transaction(pin=True) routes this thread's other db helpers onto its
    own connection rather than checking out a second one while it is held."""

    def setUp(self):
        self.pool = MagicMock()
        self.held = MagicMock(name="held")
        self.other = MagicMock(name="other")
        self.pool.connection.side_effect = lambda: MagicMock(
            __enter__=MagicMock(return_value=self.held if self.pool.connection.call_count == 1 else self.other),
            __exit__=MagicMock(return_value=False),
        )
        patcher = patch.object(db, "_get_pool", return_value=self.pool)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_pinned_reads_reuse_the_held_connection(self):
        with db.transaction(pin=True):
            db.fetch_one("select 1")
            db.fetch_all("select 2")
        self.assertEqual(self.pool.connection.call_count, 1)
        self.assertEqual(self.held.cursor.call_count, 3)

    def test_unpinned_transaction_checks_out_another_connection(self):
        with db.transaction():
            db.fetch_one("select 1")
        self.assertEqual(self.pool.connection.call_count, 2)
        self.other.cursor.assert_called_once()

    def test_pin_ends_with_the_transaction(self):
        with db.transaction(pin=True):
            pass
        db.fetch_one("select 1")
        self.assertEqual(self.pool.connection.call_count, 2)

    def test_pin_ends_when_the_transaction_raises(self):
        with self.assertRaises(RuntimeError):
            with db.transaction(pin=True):
                raise RuntimeError("boom")
        db.fetch_one("select 1")
        self.assertEqual(self.pool.connection.call_count, 2)

    def test_pin_is_per_thread(self):
        with db.transaction(pin=True):
            worker = threading.Thread(target=lambda: db.fetch_one("select 1"))
            worker.start()
            worker.join(timeout=5)
        self.assertEqual(self.pool.connection.call_count, 2)
        self.other.cursor.assert_called_once()


if __name__ == "__main__":
    unittest.main()
