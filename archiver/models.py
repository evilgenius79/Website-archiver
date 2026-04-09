"""Simple SQLite-backed job tracking for archive tasks."""

import sqlite3
import os
import json
import time
from contextlib import contextmanager

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'archiver.db')


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    return conn


def init_db():
    conn = get_db()
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('live', 'wayback')),
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK(status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
            max_pages INTEGER DEFAULT 500,
            timestamp TEXT,
            output_dir TEXT,
            downloaded INTEGER DEFAULT 0,
            total INTEGER DEFAULT 0,
            current_url TEXT DEFAULT '',
            error_count INTEGER DEFAULT 0,
            error_details TEXT DEFAULT '[]',
            created_at REAL NOT NULL,
            finished_at REAL
        );

        CREATE TABLE IF NOT EXISTS archives (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER REFERENCES jobs(id),
            domain TEXT NOT NULL,
            url TEXT NOT NULL,
            source TEXT NOT NULL,
            path TEXT NOT NULL,
            page_count INTEGER DEFAULT 0,
            created_at REAL NOT NULL
        );
    ''')
    conn.commit()
    conn.close()


def create_job(url, source, max_pages=500, timestamp=None):
    conn = get_db()
    cur = conn.execute(
        '''INSERT INTO jobs (url, source, max_pages, timestamp, created_at)
           VALUES (?, ?, ?, ?, ?)''',
        (url, source, max_pages, timestamp, time.time())
    )
    job_id = cur.lastrowid
    conn.commit()
    conn.close()
    return job_id


_ALLOWED_JOB_COLUMNS = frozenset({
    'status', 'output_dir', 'downloaded', 'total', 'current_url',
    'error_count', 'error_details', 'finished_at',
})


def update_job(job_id, **kwargs):
    conn = get_db()
    # Whitelist column names to prevent SQL injection via key names
    for key in kwargs:
        if key not in _ALLOWED_JOB_COLUMNS:
            raise ValueError(f"Invalid column name: {key}")
    sets = ', '.join(f'{k} = ?' for k in kwargs)
    vals = list(kwargs.values()) + [job_id]
    conn.execute(f'UPDATE jobs SET {sets} WHERE id = ?', vals)
    conn.commit()
    conn.close()


def get_job(job_id):
    conn = get_db()
    row = conn.execute('SELECT * FROM jobs WHERE id = ?', (job_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_all_jobs():
    conn = get_db()
    rows = conn.execute('SELECT * FROM jobs ORDER BY created_at DESC').fetchall()
    conn.close()
    return [dict(r) for r in rows]


def create_archive(job_id, domain, url, source, path, page_count):
    conn = get_db()
    conn.execute(
        '''INSERT INTO archives (job_id, domain, url, source, path, page_count, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)''',
        (job_id, domain, url, source, path, page_count, time.time())
    )
    conn.commit()
    conn.close()


def get_all_archives():
    conn = get_db()
    rows = conn.execute(
        'SELECT * FROM archives ORDER BY created_at DESC'
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_archive(archive_id):
    conn = get_db()
    row = conn.execute('SELECT path FROM archives WHERE id = ?', (archive_id,)).fetchone()
    conn.execute('DELETE FROM archives WHERE id = ?', (archive_id,))
    conn.commit()
    conn.close()
    return dict(row) if row else None
