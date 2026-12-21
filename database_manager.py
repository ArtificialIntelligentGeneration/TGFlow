import logging
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app_paths import USER_DATA_DIR, atomic_json

DB_NAME = 'tgflow_crm.db'
DB_LIBRARY_DIR = 'crm_databases'
DB_STATE_FILE = 'crm_db_state.json'

LEAD_STATUS_NEW = 'NEW'
LEAD_STATUS_IN_PROGRESS = 'IN_PROGRESS'
LEAD_STATUS_SENT = 'SENT'
LEAD_STATUS_ERROR = 'ERROR'
LEAD_STATUS_ARCHIVED = 'ARCHIVED'


class DatabaseManager:
    def __init__(self, db_path: Optional[Path] = None):
        self.logger = logging.getLogger('DatabaseManager')
        if db_path is None:
            self.db_path = self._resolve_active_db_path()
        else:
            self.db_path = Path(db_path)

        self._ensure_db_dir()
        self.init_db()
        if db_path is None:
            self._save_active_db_path(self.db_path)

    @staticmethod
    def _state_file_path() -> Path:
        return USER_DATA_DIR / DB_STATE_FILE

    @staticmethod
    def _library_dir_path() -> Path:
        path = USER_DATA_DIR / DB_LIBRARY_DIR
        path.mkdir(parents=True, exist_ok=True)
        return path

    @classmethod
    def _default_db_path(cls) -> Path:
        return USER_DATA_DIR / DB_NAME

    @classmethod
    def _load_active_db_path(cls) -> Optional[Path]:
        state_path = cls._state_file_path()
        if not state_path.exists():
            return None
        try:
            with state_path.open('r', encoding='utf-8') as state_file:
                payload = json.load(state_file)
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        active_path = str(payload.get('active_db_path') or '').strip()
        if not active_path:
            return None
        return Path(active_path)

    @classmethod
    def _save_active_db_path(cls, db_path: Path):
        state_path = cls._state_file_path()
        payload = {'active_db_path': str(Path(db_path))}
        atomic_json(state_path, payload)

    @classmethod
    def _resolve_active_db_path(cls) -> Path:
        active = cls._load_active_db_path()
        if active:
            return active
        return cls._default_db_path()

    @staticmethod
    def _safe_path_key(path: Path) -> str:
        try:
            return str(path.resolve())
        except Exception:
            return str(path)

    @classmethod
    def _same_path(cls, first: Path, second: Path) -> bool:
        return cls._safe_path_key(Path(first)) == cls._safe_path_key(Path(second))

    @classmethod
    def display_name_for_path(cls, db_path: Path) -> str:
        path = Path(db_path)
        if cls._same_path(path, cls._default_db_path()):
            return 'Основная база'
        return path.stem.replace('_', ' ').strip() or 'База'

    @staticmethod
    def _sanitize_db_name(name: str) -> str:
        cleaned = re.sub(r'\s+', '_', str(name or '').strip())
        cleaned = re.sub(r'[^0-9A-Za-zА-Яа-яЁё_-]+', '', cleaned)
        cleaned = cleaned.strip('._-')
        return cleaned[:80] or 'База'

    @classmethod
    def make_internal_db_path(cls, display_name: str) -> Path:
        base_name = cls._sanitize_db_name(display_name)
        candidate = cls._library_dir_path() / f'{base_name}.db'
        counter = 2
        while candidate.exists():
            candidate = cls._library_dir_path() / f'{base_name}_{counter}.db'
            counter += 1
        return candidate

    @staticmethod
    def _read_tag_from_db_path(db_path: Path) -> str:
        path = Path(db_path)
        if not path.exists():
            return ''
        try:
            with closing(sqlite3.connect(path, timeout=5)) as conn, conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT value
                    FROM db_metadata
                    WHERE key = 'db_tag'
                    """
                )
                row = cursor.fetchone()
                if not row:
                    return ''
                return str(row['value'] or '')
        except Exception:
            return ''

    @staticmethod
    def _read_total_contacts(db_path: Path) -> int:
        path = Path(db_path)
        if not path.exists():
            return 0
        try:
            with closing(sqlite3.connect(path, timeout=5)) as conn, conn:
                cursor = conn.cursor()
                cursor.execute('SELECT COUNT(*) FROM leads')
                row = cursor.fetchone()
                return int(row[0] if row else 0)
        except Exception:
            return 0

    @classmethod
    def list_internal_databases(cls) -> List[Dict[str, Any]]:
        candidates: List[Path] = []
        default_db = cls._default_db_path()
        if default_db.exists():
            candidates.append(default_db)

        library_dir = cls._library_dir_path()
        for pattern in ('*.db', '*.sqlite', '*.sqlite3'):
            candidates.extend(sorted(library_dir.glob(pattern)))

        unique_paths: Dict[str, Path] = {}
        for candidate in candidates:
            if not candidate.exists():
                continue
            unique_paths[cls._safe_path_key(candidate)] = candidate

        active_path = cls._load_active_db_path()

        entries: List[Dict[str, Any]] = []
        for path in unique_paths.values():
            try:
                stat = path.stat()
                modified_at = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec='seconds')
                size_bytes = int(stat.st_size)
            except Exception:
                modified_at = ''
                size_bytes = 0

            tag = cls._read_tag_from_db_path(path)
            total_contacts = cls._read_total_contacts(path)
            is_active = bool(active_path and cls._same_path(path, active_path))
            display_name = cls.display_name_for_path(path)
            entries.append({
                'path': str(path),
                'display_name': display_name,
                'tag': tag,
                'contacts_total': total_contacts,
                'modified_at': modified_at,
                'size_bytes': size_bytes,
                'is_active': is_active,
            })

        entries.sort(key=lambda item: (not bool(item.get('is_active')), str(item.get('display_name') or '').lower()))
        return entries

    def _ensure_db_dir(self):
        if not self.db_path.parent.exists():
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _now_iso() -> str:
        return datetime.now().isoformat(timespec='seconds')

    @staticmethod
    def _normalize_username(username: Optional[str]) -> Optional[str]:
        if not username:
            return None
        val = username.strip()
        if not val:
            return None
        if val.startswith('@'):
            val = val[1:]
        return val.lower() if val else None

    @staticmethod
    def _build_profile_link(user_id: int, username: Optional[str]) -> str:
        norm = DatabaseManager._normalize_username(username)
        if norm:
            return f'https://t.me/{norm}'
        return f'tg://user?id={user_id}'

    @staticmethod
    def _merge_sources(existing_source: Optional[str], new_source: Optional[str]) -> Optional[str]:
        def split_sources(value: Optional[str]) -> List[str]:
            if not value:
                return []
            parts: List[str] = []
            for raw in value.replace('\n', '|').split('|'):
                item = raw.strip()
                if item:
                    parts.append(item)
            return parts

        merged: List[str] = []
        seen = set()
        for src in split_sources(existing_source) + split_sources(new_source):
            key = src.lower()
            if key in seen:
                continue
            seen.add(key)
            merged.append(src)

        if not merged:
            return None
        return ' | '.join(merged)

    def init_db(self):
        create_leads_table = """
        CREATE TABLE IF NOT EXISTS leads (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            username_norm TEXT,
            full_name TEXT,
            profile_link TEXT,
            source_chat TEXT,
            status TEXT DEFAULT 'NEW',
            last_online TEXT,
            added_at TEXT,
            updated_at TEXT,
            sent_at TEXT,
            error_reason TEXT,
            last_status_at TEXT
        );
        """

        create_sessions_table = """
        CREATE TABLE IF NOT EXISTS parsing_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_chat TEXT,
            collected_count INTEGER,
            date TEXT
        );
        """

        create_history_table = """
        CREATE TABLE IF NOT EXISTS lead_status_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            old_status TEXT,
            new_status TEXT NOT NULL,
            note TEXT,
            changed_at TEXT NOT NULL
        );
        """

        create_meta_table = """
        CREATE TABLE IF NOT EXISTS db_metadata (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        """

        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute(create_leads_table)
                cursor.execute(create_sessions_table)
                cursor.execute(create_history_table)
                cursor.execute(create_meta_table)
                conn.commit()

                self._migrate_schema(conn)
                self._ensure_indexes(conn)
                conn.commit()
        except sqlite3.Error as e:
            self.logger.error(f'Error initializing database: {e}')
            raise

    def _migrate_schema(self, conn: sqlite3.Connection):
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(leads)")
        existing_cols = {row['name'] for row in cursor.fetchall()}

        required_columns = {
            'username_norm': 'TEXT',
            'profile_link': 'TEXT',
            'updated_at': 'TEXT',
            'sent_at': 'TEXT',
            'error_reason': 'TEXT',
            'last_status_at': 'TEXT',
        }

        for col_name, col_type in required_columns.items():
            if col_name not in existing_cols:
                cursor.execute(f"ALTER TABLE leads ADD COLUMN {col_name} {col_type}")

        now = self._now_iso()
        cursor.execute(
            """
            UPDATE leads
            SET username_norm = lower(replace(coalesce(username, ''), '@', ''))
            WHERE username_norm IS NULL
            """
        )
        cursor.execute(
            """
            UPDATE leads
            SET profile_link = CASE
                WHEN coalesce(username, '') != '' THEN 'https://t.me/' || lower(replace(username, '@', ''))
                ELSE 'tg://user?id=' || user_id
            END
            WHERE profile_link IS NULL OR profile_link = ''
            """
        )
        cursor.execute(
            """
            UPDATE leads
            SET updated_at = coalesce(updated_at, added_at, ?),
                last_status_at = coalesce(last_status_at, added_at, ?)
            WHERE updated_at IS NULL OR last_status_at IS NULL
            """,
            (now, now),
        )

    def _ensure_indexes(self, conn: sqlite3.Connection):
        cursor = conn.cursor()
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_leads_source ON leads(source_chat)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_leads_username_norm ON leads(username_norm)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_history_user_id ON lead_status_history(user_id)')

    def _set_meta(self, key: str, value: str):
        with closing(self.get_connection()) as conn, conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO db_metadata(key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """,
                (key, value),
            )
            conn.commit()

    def _get_meta(self, key: str) -> Optional[str]:
        with closing(self.get_connection()) as conn, conn:
            cursor = conn.cursor()
            cursor.execute('SELECT value FROM db_metadata WHERE key = ?', (key,))
            row = cursor.fetchone()
            if not row:
                return None
            return str(row['value'] or '')

    def set_database_tag(self, tag: Optional[str]):
        clean_tag = str(tag or '').strip()
        self._set_meta('db_tag', clean_tag)
        self._set_meta('db_tag_updated_at', self._now_iso())

    def get_database_tag(self) -> str:
        return str(self._get_meta('db_tag') or '')

    def switch_database(self, db_path: Path):
        previous_path = self.db_path
        self.db_path = Path(db_path)
        try:
            self._ensure_db_dir()
            self.init_db()
            self._save_active_db_path(self.db_path)
        except Exception:
            self.db_path = previous_path
            raise

    def backup_to_file(self, target_path: Path, tag: Optional[str] = None):
        destination = Path(target_path)
        if not destination.parent.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)

        with closing(self.get_connection()) as source_conn, source_conn:
            with closing(sqlite3.connect(destination)) as destination_conn, destination_conn:
                source_conn.backup(destination_conn)
                destination_conn.commit()

        mirror_db = DatabaseManager(db_path=destination)
        if tag is not None:
            mirror_db.set_database_tag(tag)
        elif not mirror_db.get_database_tag():
            current_tag = self.get_database_tag()
            if current_tag:
                mirror_db.set_database_tag(current_tag)

    def create_empty_internal_database(self, display_name: str, tag: Optional[str] = None) -> Path:
        destination = self.make_internal_db_path(display_name)
        created = DatabaseManager(db_path=destination)
        if tag is not None:
            created.set_database_tag(tag)
        return destination

    def duplicate_to_internal_database(self, display_name: str, tag: Optional[str] = None) -> Path:
        destination = self.make_internal_db_path(display_name)
        self.backup_to_file(destination, tag=tag)
        return destination

    def _insert_history(self, cursor: sqlite3.Cursor, user_id: int, old_status: Optional[str], new_status: str, note: Optional[str] = None):
        cursor.execute(
            """
            INSERT INTO lead_status_history (user_id, old_status, new_status, note, changed_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, old_status, new_status, note, self._now_iso()),
        )

    def add_lead(
        self,
        user_id: int,
        username: Optional[str],
        full_name: str,
        source_chat: str,
        status: str = LEAD_STATUS_NEW,
        last_online: Optional[str] = None,
    ) -> bool:
        now = self._now_iso()
        username_norm = self._normalize_username(username)
        profile_link = self._build_profile_link(user_id, username)

        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute('SELECT status, source_chat FROM leads WHERE user_id = ?', (user_id,))
                existing = cursor.fetchone()

                if existing is None:
                    cursor.execute(
                        """
                        INSERT INTO leads (
                            user_id, username, username_norm, full_name, profile_link,
                            source_chat, status, last_online, added_at, updated_at,
                            sent_at, error_reason, last_status_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
                        """,
                        (
                            user_id,
                            username,
                            username_norm,
                            full_name,
                            profile_link,
                            source_chat,
                            status,
                            last_online,
                            now,
                            now,
                            now,
                        ),
                    )
                    self._insert_history(cursor, user_id, None, status, note=f'Источник: {source_chat}')
                    conn.commit()
                    return True

                merged_source = self._merge_sources(existing['source_chat'], source_chat)
                cursor.execute(
                    """
                    UPDATE leads
                    SET username = ?,
                        username_norm = ?,
                        full_name = ?,
                        profile_link = ?,
                        source_chat = ?,
                        last_online = ?,
                        updated_at = ?
                    WHERE user_id = ?
                    """,
                    (
                        username,
                        username_norm,
                        full_name,
                        profile_link,
                        merged_source,
                        last_online,
                        now,
                        user_id,
                    ),
                )

                old_status = existing['status']
                if not old_status:
                    cursor.execute(
                        "UPDATE leads SET status = ?, last_status_at = ? WHERE user_id = ?",
                        (status, now, user_id),
                    )
                    self._insert_history(cursor, user_id, old_status, status, note='Исправление пустого статуса')

                conn.commit()
                return False
        except sqlite3.Error as e:
            self.logger.error(f'Error adding lead {user_id}: {e}')
            raise

    def get_leads(
        self,
        status_filter: Optional[str] = None,
        source_filter: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        query = 'SELECT * FROM leads WHERE 1=1'
        params: List[Any] = []

        if status_filter:
            query += ' AND status = ?'
            params.append(status_filter)
        if source_filter:
            query += ' AND source_chat LIKE ?'
            params.append(f'%{source_filter}%')

        query += ' ORDER BY added_at DESC LIMIT ? OFFSET ?'
        params.extend([limit, offset])

        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute(query, params)
                rows = cursor.fetchall()
                return [dict(row) for row in rows]
        except sqlite3.Error as e:
            self.logger.error(f'Error fetching leads: {e}')
            return []

    def get_leads_by_ids(self, user_ids: List[int]) -> List[Dict[str, Any]]:
        if not user_ids:
            return []
        placeholders = ','.join(['?'] * len(user_ids))
        query = f'SELECT * FROM leads WHERE user_id IN ({placeholders})'
        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute(query, user_ids)
                return [dict(row) for row in cursor.fetchall()]
        except sqlite3.Error as e:
            self.logger.error(f'Error fetching leads by ids: {e}')
            return []

    def get_stats(self) -> Dict[str, int]:
        query = 'SELECT status, COUNT(*) as count FROM leads GROUP BY status'
        stats: Dict[str, int] = {}
        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute(query)
                for row in cursor.fetchall():
                    stats[row['status']] = row['count']
                cursor.execute('SELECT COUNT(*) as total FROM leads')
                total_row = cursor.fetchone()
                stats['TOTAL'] = total_row['total'] if total_row else 0
                return stats
        except sqlite3.Error as e:
            self.logger.error(f'Error getting stats: {e}')
            return {'TOTAL': 0}

    def update_lead_status(
        self,
        user_id: int,
        new_status: str,
        note: Optional[str] = None,
        sent_at: Optional[str] = None,
        error_reason: Optional[str] = None,
    ):
        now = self._now_iso()
        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute('SELECT status, sent_at FROM leads WHERE user_id = ?', (user_id,))
                row = cursor.fetchone()
                if not row:
                    return

                old_status = row['status']
                current_sent_at = row['sent_at']
                effective_sent_at = sent_at
                effective_error_reason = error_reason

                if new_status == LEAD_STATUS_SENT and not effective_sent_at:
                    effective_sent_at = now
                    effective_error_reason = None
                elif new_status == LEAD_STATUS_ERROR:
                    effective_sent_at = current_sent_at
                    if not effective_error_reason:
                        effective_error_reason = 'Неизвестная ошибка отправки'
                elif new_status == LEAD_STATUS_IN_PROGRESS:
                    effective_sent_at = current_sent_at
                    effective_error_reason = None
                elif new_status == LEAD_STATUS_NEW:
                    effective_sent_at = None
                    effective_error_reason = None

                cursor.execute(
                    """
                    UPDATE leads
                    SET status = ?,
                        sent_at = ?,
                        error_reason = ?,
                        updated_at = ?,
                        last_status_at = ?
                    WHERE user_id = ?
                    """,
                    (
                        new_status,
                        effective_sent_at,
                        effective_error_reason,
                        now,
                        now,
                        user_id,
                    ),
                )

                if old_status != new_status:
                    self._insert_history(cursor, user_id, old_status, new_status, note=note)
                elif note:
                    self._insert_history(cursor, user_id, old_status, new_status, note=note)

                conn.commit()
        except sqlite3.Error as e:
            self.logger.error(f'Error updating status for {user_id}: {e}')

    def update_lead_statuses(
        self,
        user_ids: List[int],
        new_status: str,
        note: Optional[str] = None,
        error_reason: Optional[str] = None,
    ):
        for user_id in user_ids:
            self.update_lead_status(
                user_id=user_id,
                new_status=new_status,
                note=note,
                error_reason=error_reason,
            )

    def mark_leads_in_progress(self, user_ids: List[int], note: Optional[str] = None):
        self.update_lead_statuses(user_ids, LEAD_STATUS_IN_PROGRESS, note=note)

    def mark_leads_sent(self, user_ids: List[int], status: str = LEAD_STATUS_SENT):
        self.update_lead_statuses(user_ids, status, note='Рассылка завершена')

    def mark_leads_error(self, user_ids: List[int], error_reason: str):
        self.update_lead_statuses(user_ids, LEAD_STATUS_ERROR, note='Ошибка рассылки', error_reason=error_reason)

    def reset_leads_to_new(self, user_ids: List[int], note: Optional[str] = None):
        self.update_lead_statuses(user_ids, LEAD_STATUS_NEW, note=note)

    def filter_sendable_leads(self, user_ids: List[int]) -> Tuple[List[int], Dict[int, str]]:
        if not user_ids:
            return [], {}

        placeholders = ','.join(['?'] * len(user_ids))
        query = f'SELECT user_id, status FROM leads WHERE user_id IN ({placeholders})'

        sendable: List[int] = []
        blocked: Dict[int, str] = {}
        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute(query, user_ids)
                for row in cursor.fetchall():
                    status = row['status']
                    uid = row['user_id']
                    if status in (LEAD_STATUS_SENT, LEAD_STATUS_IN_PROGRESS, LEAD_STATUS_ARCHIVED):
                        blocked[uid] = status
                    else:
                        sendable.append(uid)
        except sqlite3.Error as e:
            self.logger.error(f'Error filtering sendable leads: {e}')
            return [], {}

        return sendable, blocked

    def get_username_to_user_id_map(self, user_ids: List[int]) -> Dict[str, int]:
        if not user_ids:
            return {}
        placeholders = ','.join(['?'] * len(user_ids))
        query = f'SELECT user_id, username, username_norm FROM leads WHERE user_id IN ({placeholders})'
        mapping: Dict[str, int] = {}
        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute(query, user_ids)
                for row in cursor.fetchall():
                    uid = row['user_id']
                    username = row['username'] or ''
                    username_norm = row['username_norm'] or self._normalize_username(username)
                    if username_norm:
                        mapping[username_norm] = uid
                    if username:
                        raw = username.lstrip('@').lower()
                        if raw:
                            mapping[raw] = uid
        except sqlite3.Error as e:
            self.logger.error(f'Error building username map: {e}')
        return mapping

    def get_history(self, user_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        query = (
            'SELECT * FROM lead_status_history '
            'WHERE user_id = ? ORDER BY changed_at DESC LIMIT ?'
        )
        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute(query, (user_id, limit))
                return [dict(row) for row in cursor.fetchall()]
        except sqlite3.Error as e:
            self.logger.error(f'Error fetching history for {user_id}: {e}')
            return []

    def log_parsing_session(self, target_chat: str, count: int):
        query = 'INSERT INTO parsing_sessions (target_chat, collected_count, date) VALUES (?, ?, ?)'
        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute(query, (target_chat, count, self._now_iso()))
                conn.commit()
        except sqlite3.Error as e:
            self.logger.error(f'Error logging session: {e}')

    def delete_leads(self, user_ids: List[int]):
        if not user_ids:
            return
        placeholders = ','.join(['?'] * len(user_ids))
        delete_leads_q = f'DELETE FROM leads WHERE user_id IN ({placeholders})'
        delete_history_q = f'DELETE FROM lead_status_history WHERE user_id IN ({placeholders})'
        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute(delete_history_q, user_ids)
                cursor.execute(delete_leads_q, user_ids)
                conn.commit()
        except sqlite3.Error as e:
            self.logger.error(f'Error deleting leads: {e}')

    def clear_database(self):
        try:
            with closing(self.get_connection()) as conn, conn:
                cursor = conn.cursor()
                cursor.execute('DELETE FROM lead_status_history')
                cursor.execute('DELETE FROM leads')
                conn.commit()
        except sqlite3.Error as e:
            self.logger.error(f'Error clearing database: {e}')
