"""Trusted long-spell execution dispatch, separate from catalog admission.

Only persisted typed adapters can select effects. Neither a model nor an HTTP
payload supplies an executor callback. Unknown versions fail without mutation.
"""
from fastapi import HTTPException


class LongSpellRuleError(Exception):
    """A legal target/component/qualification ceased to hold during casting."""


async def execution_error(db, session, caster, record, *, require_touch=False):
    if record.execution is None:
        return None
    if (record.execution.kind, record.spell_id) != ('mending', '5e_2014:spell:mending') or record.execution.version not in (1, 2, 3, 4, 5):
        raise ValueError('Unknown long-spell executor')
    from services.mending_service import validate_mending
    from services.mending_target_service import locate_mending_target
    from services.mending_contact_service import for_execution
    contacts = for_execution(record.execution)
    try:
        from services.mending_metamagic_service import range_feet
        await validate_mending(db, session, caster, record.execution.target, require_touch=require_touch,
            metamagic=record.execution.metamagic, paid=True, learning_source=record.execution.learning_source,
            contact_context=contacts)
        fracture = (await locate_mending_target(db, session, caster, record.execution.target,
            require_touch=require_touch, range_feet=range_feet(record.execution.metamagic),
            contact_context=contacts)).fracture
        from schemas.physical_damage import PhysicalBreak
        from pydantic import ValidationError
        try:
            saved = PhysicalBreak.model_validate(record.execution.target_snapshot).model_dump()
        except ValidationError:
            return '原破损记录无法验证，请重新选择。'
        if fracture.model_dump() != saved:
            return '原破损记录已改变，请重新选择；不会将旧施法应用到另一处破损。'
    except HTTPException as exc:
        if exc.status_code not in (400, 409):
            raise
        return str(exc.detail)
    return None


async def resolve_long_spell(db, session, caster, record):
    if record.execution is None:
        raise ValueError('Missing long-spell executor')
    if reason := await execution_error(db, session, caster, record, require_touch=True):
        raise LongSpellRuleError(reason)
    from services.mending_service import resolve_mending
    return await resolve_mending(db, session, caster, record)
