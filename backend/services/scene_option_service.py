"""Constrain a model decision to choices already authorized by the caller."""
import asyncio
from collections.abc import Awaitable, Callable, Collection
from typing import Literal

from pydantic import BaseModel, ConfigDict


class OptionChoice(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    option_id: str


def parse_option_id(raw: str) -> str:
    return OptionChoice.model_validate_json(raw).option_id


async def select_option(
    allowed: Collection[str],
    default: str,
    propose: Callable[[], Awaitable[str]] | None,
    *,
    timeout: float = 8,
) -> tuple[str, Literal['model', 'fallback', 'forced_by_scene']]:
    if default not in allowed:
        raise ValueError('Default option must be authorized by the caller')
    if len(allowed) == 1:
        return default, 'forced_by_scene'
    if propose is not None:
        try:
            selected = parse_option_id(await asyncio.wait_for(propose(), timeout=timeout))
        except Exception:
            # The optional provider cannot interrupt an authorized scene action.
            return default, 'fallback'
        if selected in allowed:
            return selected, 'model'
    return default, 'fallback'
