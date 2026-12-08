"""The shipped migrations must be discoverable: migrate.discover() refuses
duplicate numbers and badly named files, and the API process runs it at
startup (MIGRATE_ON_STARTUP), so a collision - two branches each adding the
next free number - takes the whole backend down. No database needed."""

import unittest

import migrate


class ShippedMigrationsTests(unittest.TestCase):
    def test_every_shipped_migration_is_discoverable(self):
        found = migrate.discover()
        versions = [migration.version for migration in found]
        self.assertEqual(versions[0], migrate.BASELINE_VERSION)
        self.assertEqual(len(versions), len(set(versions)))

    def test_migration_numbers_are_unique(self):
        numbers = [migration.version.split("_", 1)[0] for migration in migrate.discover()[1:]]
        self.assertEqual(len(numbers), len(set(numbers)), f"duplicate migration numbers in {numbers}")

    def test_incidents_migration_follows_source_profiles(self):
        versions = [migration.version for migration in migrate.discover()]
        self.assertIn("0063_source_profiles", versions)
        self.assertIn("0064_incidents", versions)
        self.assertLess(versions.index("0063_source_profiles"), versions.index("0064_incidents"))


if __name__ == "__main__":
    unittest.main()
