"""The devices that take notifications, in SQLite: the contract."""

from pathlib import Path

import pytest

from nestor.adapters.storage.sqlite import SQLiteDatabase, SQLitePushSubscriptions
from nestor.modules.push import PushSubscriptions
from nestor.testing.push import PushSubscriptionsContract


class TestSQLitePushSubscriptions(PushSubscriptionsContract):
    @pytest.fixture(autouse=True)
    def _directory(self, tmp_path: Path) -> None:
        self.path = tmp_path / "nestor.db"

    def subscriptions(self) -> PushSubscriptions:
        return SQLitePushSubscriptions(SQLiteDatabase(self.path), owns_database=True)
