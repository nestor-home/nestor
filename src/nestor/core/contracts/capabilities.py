"""Capabilities: what a component can do, declared rather than assumed.

A feature asks for a capability, never for a device. Names are dotted strings
(`expression.emotion`, `vision.capture`) so that plugins can declare new ones; the
modules that consume a capability define its constant. What needs one checks it with `in` and, when it is
missing, fails with its own clear error (a task that cannot take an instruction says so).
"""

from dataclasses import dataclass
from typing import NewType

Capability = NewType("Capability", str)


@dataclass(frozen=True, slots=True)
class Capabilities:
    items: frozenset[Capability] = frozenset()

    @classmethod
    def of(cls, *capabilities: Capability) -> "Capabilities":
        return cls(frozenset(capabilities))

    def __contains__(self, capability: object) -> bool:
        return capability in self.items
