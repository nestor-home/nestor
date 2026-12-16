"""Doubles for the household."""

from nestor.modules.household import Reach

NOWHERE = Reach(thread=None, signed_up=lambda _: False)  # no web: people are written to at their `reach` only
