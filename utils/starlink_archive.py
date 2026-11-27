"""Lossless cold storage. SQLite is a write buffer, DuckDB retains every sample.

The sidecar lock covers reads and the copy/verify/checkpoint/delete cutover.
A crash after archive commit leaves duplicates, which readers resolve in favor
of SQLite. No row is removed from SQLite before its archived values are verified.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
from pathlib import Path
import sqlite3


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def archive_path(path: Path) -> Path:
    return path.with_suffix('.duckdb')


@contextmanager
def archive_lock(path: Path, exclusive: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.archive.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def table_info(conn, table):
    return conn.execute(f'PRAGMA table_info({quote(table)})').fetchall()


def arrow_rows(info, rows):
    import pyarrow as pa
    def dtype(declared):
        declared = declared.upper()
        if 'INT' in declared or 'BOOL' in declared:
            return pa.int64()
        if any(t in declared for t in ('REAL', 'FLOAT', 'DOUBLE')):
            return pa.float64()
        if 'BLOB' in declared:
            return pa.binary()
        if any(t in declared for t in ('TEXT', 'CHAR', 'CLOB')):
            return pa.string()
        raise ValueError(f'Unsupported telemetry column type: {declared}')
    schema = pa.schema([(col[1], dtype(col[2])) for col in info])
    return pa.Table.from_arrays([pa.array([row[i] for row in rows], type=field.type)
                                 for i, field in enumerate(schema)], schema=schema)


def archive_database(path: Path, cutoff_seconds: float, vacuum: bool = False) -> dict:
    """Move verified original rows, never aggregates; safe to retry after a crash."""
    import duckdb
    if not path.exists():
        return {}
    counts = {}
    with archive_lock(path, exclusive=True):
        with sqlite3.connect(path, timeout=30) as hot:
            tables = [row[0] for row in hot.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            eligible = []
            for table in tables:
                info = table_info(hot, table)
                names = {c[1] for c in info}
                clock = 'time_ms' if table == 'probes' else 'time'
                keys = [c[1] for c in sorted(info, key=lambda c: c[5]) if c[5]]
                if clock in names and keys:
                    eligible.append((table, info, clock, keys))
            if not eligible:
                return counts
            with duckdb.connect(str(archive_path(path))) as cold:
                cold.execute("SET threads=2")
                for table, info, clock, keys in eligible:
                    cutoff = int(cutoff_seconds * 1000) if clock == 'time_ms' else cutoff_seconds
                    total = 0
                    while True:
                        # Holding the SQLite writer lock prevents a late reply from
                        # changing a copied row between validation and deletion.
                        hot.execute('BEGIN IMMEDIATE')
                        try:
                            rows = hot.execute(f'SELECT * FROM {quote(table)} WHERE {quote(clock)} < ? '
                                               f'ORDER BY {quote(clock)} LIMIT 50000', (cutoff,)).fetchall()
                            if not rows:
                                hot.rollback()
                                break
                            incoming = arrow_rows(info, rows)
                            cold.register('incoming', incoming)
                            cold.execute('BEGIN TRANSACTION')
                            try:
                                cold.execute(f'CREATE TABLE IF NOT EXISTS {quote(table)} AS SELECT * FROM incoming LIMIT 0')
                                existing = {c[0] for c in cold.execute(f'DESCRIBE {quote(table)}').fetchall()}
                                for name, dtype, *_ in cold.execute('DESCRIBE incoming').fetchall():
                                    if name not in existing:
                                        cold.execute(f'ALTER TABLE {quote(table)} ADD COLUMN {quote(name)} {dtype}')
                                match = ' AND '.join(f'a.{quote(k)} = i.{quote(k)}' for k in keys)
                                latest = cold.execute(f'SELECT MAX({quote(clock)}) FROM {quote(table)}').fetchall()[0][0]
                                earliest = min(row[next(i for i, c in enumerate(info) if c[1] == clock)] for row in rows)
                                if latest is not None and (clock not in keys or earliest <= latest):
                                    cold.execute(f'DELETE FROM {quote(table)} a USING incoming i WHERE {match}')
                                cold.execute(f'INSERT INTO {quote(table)} BY NAME SELECT * FROM incoming')
                                columns = ', '.join('a.' + quote(c[1]) for c in info)
                                order = ', '.join('a.' + quote(k) for k in keys)
                                copied = cold.sql(f'SELECT {columns} FROM {quote(table)} a JOIN incoming i ON {match} ORDER BY {order}').to_arrow_table()
                                import pyarrow.compute as pc
                                expected = incoming.take(pc.sort_indices(incoming, sort_keys=[(k, 'ascending') for k in keys]))
                                if not copied.equals(expected):
                                    raise ValueError(f'Archive verification failed for {table}; originals retained')
                                cold.execute('COMMIT')
                            except BaseException:
                                cold.execute('ROLLBACK')
                                raise
                            cold.execute('CHECKPOINT')
                            key_positions = [next(i for i, c in enumerate(info) if c[1] == k) for k in keys]
                            where = ' AND '.join(f'{quote(k)} = ?' for k in keys)
                            hot.executemany(f'DELETE FROM {quote(table)} WHERE {where}',
                                            [tuple(row[i] for i in key_positions) for row in rows])
                            hot.commit()
                            total += len(rows)
                        except BaseException:
                            hot.rollback()
                            raise
                    counts[table] = total
            # Vacuum only empty SQLite pages after successful, durable migration.
            free_bytes = hot.execute('PRAGMA freelist_count').fetchone()[0] * hot.execute('PRAGMA page_size').fetchone()[0]
            if vacuum or free_bytes > 8 * 1024**2:
                hot.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                hot.execute('VACUUM')
                hot.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    return counts


def telemetry_query(path: Path, table: str, start, end, sql: str, params=()) -> list[dict]:
    """Query a bounded lossless union, including late replacements in the hot DB."""
    if not path.exists() and not archive_path(path).exists():
        return []
    with archive_lock(path):
        info, rows = [], []
        if path.exists():
            with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10) as hot:
                info = table_info(hot, table)
                if not archive_path(path).exists():
                    if not info:
                        return []
                    hot.row_factory = sqlite3.Row
                    return [dict(row) for row in hot.execute(sql, params)]
                if info:
                    rows = hot.execute(f'SELECT * FROM {quote(table)}').fetchall()
        import duckdb
        try:
            with duckdb.connect(str(archive_path(path)), read_only=True) as cold:
                cold.execute('SET threads=2')
                exists = cold.execute('SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=\'main\' AND table_name=?', [table]).fetchall()[0][0]
                catalog = quote(cold.execute('SELECT current_database()').fetchall()[0][0])
                clock = 'time_ms' if table == 'probes' else 'time'
                parts = []
                if info:
                    cold.register('hot_rows', arrow_rows(info, rows))
                    keys = [c[1] for c in info if c[5]]
                    match = ' AND '.join(f'a.{quote(k)} = h.{quote(k)}' for k in keys)
                    if exists:
                        parts.append(f'SELECT a.* FROM {catalog}.main.{quote(table)} a WHERE a.{quote(clock)} >= {float(start)} AND a.{quote(clock)} < {float(end)} '
                                     f'AND NOT EXISTS (SELECT 1 FROM hot_rows h WHERE {match})')
                    parts.append(f'SELECT * FROM hot_rows WHERE {quote(clock)} >= {float(start)} AND {quote(clock)} < {float(end)}')
                elif exists:
                    parts.append(f'SELECT * FROM {catalog}.main.{quote(table)} WHERE {quote(clock)} >= {float(start)} AND {quote(clock)} < {float(end)}')
                if not parts:
                    return []
                cold.execute(f'CREATE TEMP VIEW {quote(table)} AS ' + ' UNION ALL BY NAME '.join(parts))
                result = cold.execute(sql, params)
                names = [c[0] for c in result.description]
                return [dict(zip(names, row)) for row in result.fetchall()]
        except duckdb.Error as exc:
            raise sqlite3.DatabaseError(str(exc)) from exc
