"""Vendor-free kernel shared by every module.

- `contracts`: `Component` lifecycle and capabilities, model types, and what a call consumes (`report`)
- `events`: versioned events and their log records
- `shared`: identifiers, time, text and encoding helpers, how an outside service's availability is told
- `exceptions`: the error hierarchy
"""

from nestor.core.contracts import (
    Capabilities,
    Capability,
    Component,
    Health,
    Model,
    ModelType,
    Money,
    Tally,
    Unit,
    Usage,
    counted,
    counting,
    report,
)
from nestor.core.events import Event, Record
from nestor.core.exceptions import ContractError, NestorError, ProviderError
from nestor.core.shared import (
    Availability,
    Day,
    PersonId,
    Running,
    SessionId,
    b64url,
    b64url_decode,
    byte_size,
    duration,
    folded,
    keep_time,
    local_moment,
    new_id,
    shorten,
    stems,
    utc_now,
)

__all__ = [
    "Availability",
    "Capabilities",
    "Capability",
    "Component",
    "ContractError",
    "Day",
    "Event",
    "Health",
    "Model",
    "ModelType",
    "Money",
    "NestorError",
    "PersonId",
    "ProviderError",
    "Record",
    "Running",
    "SessionId",
    "Tally",
    "Unit",
    "Usage",
    "b64url",
    "b64url_decode",
    "byte_size",
    "counted",
    "counting",
    "duration",
    "folded",
    "keep_time",
    "local_moment",
    "new_id",
    "report",
    "shorten",
    "stems",
    "utc_now",
]
