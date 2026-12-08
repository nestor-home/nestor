import pytest

from nestor.core import Component


async def test_a_component_is_closed_even_when_its_user_fails() -> None:
    class Tracked(Component):
        closed = False

        async def close(self) -> None:
            self.closed = True

    component = Tracked()
    with pytest.raises(RuntimeError):
        async with component:
            raise RuntimeError("boom")
    assert component.closed
