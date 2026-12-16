"""The devices that take notifications, in SQLite: one row per endpoint, the latest subscription of it."""

import sqlite3
from collections.abc import Sequence
from datetime import datetime

from nestor.adapters.storage.sqlite.common import from_time_key, time_key
from nestor.adapters.storage.sqlite.database import SQLiteDatabase
from nestor.modules.push import PushSubscription, PushSubscriptions

_COLUMNS = "id, account_id, endpoint, p256dh, auth, label, created_at, last_success_at"


class SQLitePushSubscriptions(PushSubscriptions):
    name = "sqlite-push-subscriptions"

    def __init__(self, database: SQLiteDatabase, *, owns_database: bool = False) -> None:
        self.database = database
        self._owns_database = owns_database

    async def start(self) -> None:
        if self._owns_database:
            await self.database.start()

    async def close(self) -> None:
        if self._owns_database:
            await self.database.close()

    async def add(self, subscription: PushSubscription) -> PushSubscription:
        s = subscription
        row = (s.id, s.account_id, s.endpoint, s.p256dh, s.auth, s.label, time_key(s.created_at))

        def write(connection: sqlite3.Connection) -> None:
            connection.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (s.endpoint,))
            connection.execute(f"INSERT INTO push_subscriptions ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)", row)

        await self.database.write(write)
        return subscription

    async def of(self, account_id: str) -> Sequence[PushSubscription]:
        def query(connection: sqlite3.Connection) -> list[tuple]:
            return connection.execute(
                f"SELECT {_COLUMNS} FROM push_subscriptions WHERE account_id = ? ORDER BY created_at, id",
                (account_id,),
            ).fetchall()

        return [_subscription(row) for row in await self.database.read(query)]

    async def remove(self, subscription_id: str) -> bool:
        def write(connection: sqlite3.Connection) -> bool:
            return connection.execute("DELETE FROM push_subscriptions WHERE id = ?", (subscription_id,)).rowcount > 0

        return await self.database.write(write)

    async def succeeded(self, subscription_ids: Sequence[str], at: datetime) -> None:
        if not subscription_ids:
            return
        marks = ", ".join("?" * len(subscription_ids))
        row = (time_key(at), *subscription_ids)
        await self.database.write(
            lambda c: c.execute(f"UPDATE push_subscriptions SET last_success_at = ? WHERE id IN ({marks})", row)
        )


def _subscription(row: tuple) -> PushSubscription:
    id_, account_id, endpoint, p256dh, auth, label, created_at, last_success_at = row
    return PushSubscription(
        id=id_,
        account_id=account_id,
        endpoint=endpoint,
        p256dh=p256dh,
        auth=auth,
        label=label,
        created_at=from_time_key(created_at),
        last_success_at=from_time_key(last_success_at) if last_success_at else None,
    )
