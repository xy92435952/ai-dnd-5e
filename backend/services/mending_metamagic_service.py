"""Trusted Mending options; payment belongs to the first action transaction."""
from fastapi import HTTPException


def validate_metamagic(caster, option, *, paid=False):
    if option is None:
        return
    if option not in ('distant', 'subtle'):
        raise HTTPException(400, '修复术只支持远程或精妙超魔，不能叠加；瞬发和延时不适用。')
    from services.metamagic_learning_service import require_known
    from services.metamagic_service import points
    require_known(caster, option)
    if not paid and points(caster) < 1:
        raise HTTPException(400, '需要1点术法点；开始后本次施法只支付一次。')


def range_feet(option):
    return 30 if option == 'distant' else 5


def original_request(req):
    # A new optional field must not change the fingerprint of existing v1/v2 commands.
    result = req.model_dump()
    for key in ('metamagic', 'learning_source'):
        if result.get(key) is None:
            result.pop(key, None)
    return result
