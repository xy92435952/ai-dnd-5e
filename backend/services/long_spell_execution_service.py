"""Trusted long-spell execution dispatch, separate from catalog admission.

Only persisted typed adapters can select effects. Neither a model nor an HTTP
payload supplies an executor callback. Unknown versions fail without mutation.
"""
from fastapi import HTTPException


class LongSpellRuleError(Exception):
    """A legal target/component/qualification ceased to hold during casting."""


async def execution_error(db, session, caster, record):
    if record.execution is None:
        return None
    if (record.execution.kind, record.execution.version, record.spell_id) != ('mending', 1, '5e_2014:spell:mending'):
        raise ValueError('Unknown long-spell executor')
    from services.mending_service import validate_mending, _target
    try:
        await validate_mending(db, session, caster, record.execution.target)
        fracture = _target(caster, record.execution.target)[4]
        if fracture.model_dump() != record.execution.target_snapshot:
            return '原破损记录已改变，请重新选择；不会将旧施法应用到另一处破损。'
    except HTTPException as exc:
        if exc.status_code not in (400, 409):
            raise
        return str(exc.detail)
    return None


async def resolve_long_spell(db, session, caster, record):
    if record.execution is None:
        raise ValueError('Missing long-spell executor')
    if reason := await execution_error(db, session, caster, record):
        raise LongSpellRuleError(reason)
    from services.mending_service import resolve_mending
    return await resolve_mending(db, session, caster, record)
