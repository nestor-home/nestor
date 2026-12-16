"""How far each account read its thread: the double keeps the contract, which rejects marks that move back."""

import pytest

from nestor.modules.channels import ReadMarks
from nestor.testing.channels import InMemoryReadMarks, ReadMarksContract


class TestInMemoryReadMarks(ReadMarksContract):
    def marks(self) -> ReadMarks:
        return InMemoryReadMarks()


async def test_the_contract_rejects_marks_that_move_back() -> None:
    class Forgetting(InMemoryReadMarks):
        async def mark(self, account_id: str, position: int) -> int:
            self.positions[account_id] = position
            return position

    class Broken(ReadMarksContract):
        def marks(self) -> ReadMarks:
            return Forgetting()

    with pytest.raises(AssertionError):
        await Broken().test_each_account_keeps_the_furthest_position_it_read()
