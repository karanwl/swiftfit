import unittest

from app.core.config import Settings


class ConfigImportTests(unittest.TestCase):
    def test_settings_can_be_imported_and_instantiated(self) -> None:
        settings = Settings(_env_file=None, DATABASE_URL="postgresql://example.com/db")
        self.assertEqual(settings.database_url, "postgresql://example.com/db")
        self.assertIsNone(settings.anthropic_api_key)


if __name__ == "__main__":
    unittest.main()
