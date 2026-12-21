import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from database_manager import DatabaseManager, LEAD_STATUS_NEW, LEAD_STATUS_SENT


class TestDatabaseManager(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='tgflow-crm-test-')
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        override = patch('database_manager.USER_DATA_DIR', self.data_dir)
        override.start()
        self.addCleanup(override.stop)

    def test_crm_tab_import_uses_restored_database_manager(self):
        from PyQt6.QtWidgets import QWidget
        from crm_tab import CRMTab, DatabaseManager as CRMDatabaseManager

        self.assertTrue(issubclass(CRMTab, QWidget))
        self.assertIs(CRMDatabaseManager, DatabaseManager)
        self.assertEqual(list(self.data_dir.iterdir()), [])

    def test_save_and_reopen_preserves_lead_status_and_history(self):
        path = self.data_dir / 'isolated.db'
        manager = DatabaseManager(path)
        self.assertTrue(manager.add_lead(101, '@synthetic', 'Synthetic Lead', 'source-a'))
        manager.update_lead_status(101, LEAD_STATUS_SENT, note='Synthetic status')
        self.assertFalse(manager.add_lead(101, '@synthetic', 'Synthetic Updated', 'source-b'))
        manager.log_parsing_session('synthetic-source', 1)

        reopened = DatabaseManager(path)
        row = reopened.get_leads()[0]
        self.assertEqual(row['full_name'], 'Synthetic Updated')
        self.assertEqual(row['source_chat'], 'source-a | source-b')
        self.assertEqual(row['status'], LEAD_STATUS_SENT)
        self.assertEqual(row['username_norm'], 'synthetic')
        self.assertEqual(reopened.get_stats()['TOTAL'], 1)
        self.assertEqual(reopened.filter_sendable_leads([101]), ([], {101: LEAD_STATUS_SENT}))
        self.assertEqual({entry['new_status'] for entry in reopened.get_history(101)}, {LEAD_STATUS_NEW, LEAD_STATUS_SENT})
        with closing(reopened.get_connection()) as conn:
            count = conn.execute('SELECT collected_count FROM parsing_sessions').fetchone()[0]
        self.assertEqual(count, 1)

    def test_switch_reopen_and_duplicate_database(self):
        default = DatabaseManager()
        default.add_lead(101, None, 'Synthetic Default', 'source-a')
        default.set_database_tag('first')
        new_path = default.create_empty_internal_database('Synthetic Second', tag='second')
        default.switch_database(new_path)
        default.add_lead(202, None, 'Synthetic Second', 'source-b')
        reopened = DatabaseManager()
        self.assertEqual(reopened.db_path, new_path)
        self.assertEqual(reopened.get_database_tag(), 'second')
        self.assertEqual([row['user_id'] for row in reopened.get_leads()], [202])
        entries = reopened.list_internal_databases()
        self.assertEqual(len(entries), 2)
        self.assertEqual([row['path'] for row in entries if row['is_active']], [str(new_path)])
        backup_path = reopened.duplicate_to_internal_database('Synthetic Backup')
        backup = DatabaseManager(backup_path)
        self.assertEqual(backup.get_database_tag(), 'second')
        self.assertEqual(backup.get_leads()[0]['user_id'], 202)
        original = DatabaseManager(self.data_dir / 'tgflow_crm.db')
        self.assertEqual(original.get_leads()[0]['user_id'], 101)

    def test_failed_switch_preserves_previous_database(self):
        manager = DatabaseManager()
        original = manager.db_path
        manager.add_lead(101, None, 'Synthetic Lead', 'source-a')
        invalid_path = self.data_dir / 'invalid.db'
        invalid_path.write_text('not a database')
        with self.assertRaises(sqlite3.DatabaseError):
            manager.switch_database(invalid_path)
        self.assertEqual(manager.db_path, original)
        self.assertEqual(DatabaseManager().db_path, original)
        self.assertEqual(manager.get_leads()[0]['user_id'], 101)

    def test_write_error_is_not_reported_as_duplicate(self):
        path = self.data_dir / 'isolated.db'
        manager = DatabaseManager(path)
        manager.add_lead(101, None, 'Synthetic Lead', 'source-a')
        connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
        connection.row_factory = sqlite3.Row
        with patch.object(manager, 'get_connection', return_value=connection):
            with self.assertRaises(sqlite3.OperationalError):
                manager.add_lead(202, None, 'Synthetic Rejected', 'source-b')
        self.assertEqual(manager.get_stats()['TOTAL'], 1)

    def test_legacy_schema_migrates_synthetic_row(self):
        path = self.data_dir / 'legacy.db'
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute('''CREATE TABLE leads (user_id INTEGER PRIMARY KEY, username TEXT, full_name TEXT,
                            source_chat TEXT, status TEXT, last_online TEXT, added_at TEXT)''')
            conn.execute('INSERT INTO leads VALUES (?, ?, ?, ?, ?, ?, ?)',
                         (101, '@synthetic', 'Synthetic Legacy', 'source-a', LEAD_STATUS_SENT, None, '2020-01-01'))
        manager = DatabaseManager(path)
        row = manager.get_leads()[0]
        self.assertEqual(row['status'], LEAD_STATUS_SENT)
        self.assertEqual(row['username_norm'], 'synthetic')
        self.assertEqual(row['profile_link'], 'https://t.me/synthetic')
        self.assertEqual(row['last_status_at'], '2020-01-01')
