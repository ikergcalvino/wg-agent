from typing import Literal

from pydantic import BaseModel, Field

VERSION_DESCRIPTION = "Version of the agent that is running."
STATUS_DESCRIPTION = "'ok' (200) if the agent can manage WireGuard on this host, or 'error' (503) if not."
ERRORS_DESCRIPTION = "The problems found, empty when the status is 'ok'."


class Health(BaseModel):
    """The agent's version, and whether it can manage WireGuard on this host."""

    version: str = Field(description=VERSION_DESCRIPTION)
    status: Literal["ok", "error"] = Field(description=STATUS_DESCRIPTION)
    errors: list[str] = Field(description=ERRORS_DESCRIPTION)
