"""Read marks of the web thread in SQLite: the contract."""

from pathlib import Path

import pytest

from nestor.adapters.storage.sqlite import SQLiteDatabase, SQLiteReadMarks
from nestor.modules.channels import ReadMarks
from nestor.testing.channels import ReadMarksContract


class TestSQLiteReadMarks(ReadMarksContract):
    @pytest.fixture(autouse=True)
    def _directory(self, tmp_path: Path) -> None:
        self.path = tmp_path / "nestor.db"

    def marks(self) -> ReadMarks:
        return SQLiteReadMarks(SQLiteDatabase(self.path), owns_database=True)
