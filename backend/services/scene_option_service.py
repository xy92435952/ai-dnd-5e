"""Constrain a model decision to choices already authorized by the caller."""
import asyncio
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict


class OptionChoice(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    option_id: str


class OptionChoices(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    choices: dict[str, str]


ChoiceOrigin = Literal['model', 'fallback', 'forced_by_scene']
Proposal = Callable[[], Awaitable[str]]


def parse_option_id(raw: str) -> str:
    return OptionChoice.model_validate_json(raw).option_id


async def _proposal(propose: Proposal, parse, timeout: float):
    try:
        return parse(await asyncio.wait_for(propose(), timeout=timeout))
    except Exception:
        # The optional provider cannot interrupt an authorized scene action.
        return None


def _select(allowed: Collection[str], default: str, selection: str | None) -> tuple[str, ChoiceOrigin]:
    if len(allowed) == 1:
        return default, 'forced_by_scene'
    if selection in allowed:
        return selection, 'model'
    return default, 'fallback'


async def select_option(
    allowed: Collection[str],
    default: str,
    propose: Proposal | None,
    *,
    timeout: float = 8,
) -> tuple[str, ChoiceOrigin]:
    if default not in allowed:
        raise ValueError('Default option must be authorized by the caller')
    selected = await _proposal(propose, parse_option_id, timeout) if len(allowed) > 1 and propose else None
    return _select(allowed, default, selected)


async def select_options(
    menus: Mapping[str, Sequence[str]],
    propose: Proposal,
    *,
    timeout: float = 8,
) -> dict[str, tuple[str, ChoiceOrigin]]:
    """Use one optional provider request for all independent scene choices."""
    if any(not allowed for allowed in menus.values()):
        raise ValueError('An option menu must include a legal default')
    selectable = {key for key, allowed in menus.items() if len(allowed) > 1}
    choices = None
    if selectable:
        reply = await _proposal(propose, OptionChoices.model_validate_json, timeout)
        if reply and set(reply.choices) <= selectable:
            choices = reply.choices
    return {key: _select(allowed, allowed[0], (choices or {}).get(key)) for key, allowed in menus.items()}
