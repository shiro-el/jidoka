import sqlite3
from pathlib import Path

TABLES = ('session', 'event', 'turn', 'model_response', 'message', 'message_copy', 'content_block', 'tool_call',
          'action', 'command_exec', 'file_edit', 'blob', 'fts_indexed')


def counts(db: Path) -> dict[str, int]:
    c = sqlite3.connect(db)
    c.execute('ATTACH ? AS raw', (str(db.parent / 'raw.db'),))
    out = {t: c.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in TABLES}
    out['raw.event_raw'] = c.execute('SELECT count(*) FROM raw.event_raw').fetchone()[0]
    c.close()
    return out


def query(db: Path, sql: str, args=()) -> list[tuple]:
    c = sqlite3.connect(db)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()
