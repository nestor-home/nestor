"""How far each account has read its thread, in SQLite: one row per account, only ever moved forward."""

import sqlite3

from nestor.adapters.storage.sqlite.database import SQLiteDatabase
from nestor.modules.channels import ReadMarks


class SQLiteReadMarks(ReadMarks):
    name = "sqlite-read-marks"

    def __init__(self, database: SQLiteDatabase, *, owns_database: bool = False) -> None:
        self.database = database
        self._owns_database = owns_database

    async def start(self) -> None:
        if self._owns_database:
            await self.database.start()

    async def close(self) -> None:
        if self._owns_database:
            await self.database.close()

    async def mark(self, account_id: str, position: int) -> int:
        def write(connection: sqlite3.Connection) -> int:
            (kept,) = connection.execute(
                "INSERT INTO read_marks (account_id, position) VALUES (?, ?) ON CONFLICT (account_id) "
                "DO UPDATE SET position = MAX(position, excluded.position) RETURNING position",
                (account_id, position),
            ).fetchone()
            return int(kept)

        return await self.database.write(write)

    async def seen(self, account_id: str) -> int:
        def query(connection: sqlite3.Connection) -> int:
            row = connection.execute("SELECT position FROM read_marks WHERE account_id = ?", (account_id,)).fetchone()
            return int(row[0]) if row else 0

        return await self.database.read(query)
