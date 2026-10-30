"""Explicit, revocable party willingness. No turn budget or spell costs.

The UI grants one named caster permission for one spell for this combat. It is
not a queued cast. Every execution, including a paid Ready release, rechecks it.
The private ledger lives with CombatState; GET projections never write saves.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.character_control_service import character_operator
from services.gameplay_domain import controller_for, read_gameplay_state
from services.spell_effect_identity_service import effect_identity

LEDGER_KEY = '_spell_consents'
SPELL_NAME = 'Stoneskin'


def spell_id():
    return effect_identity({'spell_name': SPELL_NAME})['spell_id']


def consent_key(caster_id, target_id):
    return f'{spell_id()}:{caster_id}:{target_id}'


async def control_stamp(db, session, character):
    control = controller_for(session, character)
    return [control.kind, await character_operator(db, session, character),
            read_gameplay_state(session).adjudication.control_epochs.get(str(character.id), '')]


async def consent_status(db, session, grid, caster, target):
    record = (grid or {}).get(LEDGER_KEY, {}).get(consent_key(caster.id, target.id))
    if not record:
        return None, 'missing'
    valid = (record.get('caster_control') == await control_stamp(db, session, caster)
             and record.get('target_control') == await control_stamp(db, session, target))
    return record, record['status'] if valid else 'expired'


async def require_spell_consent(db, session, grid, caster, target):
    if str(caster.id) == str(target.id):
        return
    _, status = await consent_status(db, session, grid, caster, target)
    if status != 'accepted':
        raise HTTPException(400, '石皮术需要目标明确同意；请先发送意愿请求，由目标当前控制者确认。')


async def change_consent(db, *, session, combat, caster, target, action, expected_version):
    record, status = await consent_status(db, session, combat.grid_data, caster, target)
    version = int((record or {}).get('version', 0))
    if expected_version != version:
        raise HTTPException(409, '施法意愿已改变，请刷新后重新选择。')
    if str(caster.id) == str(target.id):
        raise HTTPException(400, '对自己施法无需另行确认意愿。')
    if action == 'request' and status not in {'missing', 'expired'}:
        # A new request cannot undo the recipient's refusal/revocation.
        return record
    if action != 'request' and status in {'missing', 'expired'}:
        raise HTTPException(409, '施法意愿请求已失效，请由施法者重新发起。')
    if action == 'revoke' and status != 'accepted':
        raise HTTPException(409, '当前没有可撤回的同意，请刷新意愿状态。')
    updated = {
        'id': (record or {}).get('id') or uuid4().hex,
        'combat_id': str(combat.id), 'spell_id': spell_id(),
        'caster_id': str(caster.id), 'target_id': str(target.id),
        'caster_control': await control_stamp(db, session, caster),
        'target_control': await control_stamp(db, session, target),
        'status': {'request': 'pending', 'accept': 'accepted', 'decline': 'declined', 'revoke': 'revoked'}[action],
        'version': version + 1,
    }
    grid = deepcopy(combat.grid_data or {})
    grid.setdefault(LEDGER_KEY, {})[consent_key(caster.id, target.id)] = updated
    combat.grid_data = grid
    flag_modified(combat, 'grid_data')
    return updated


async def public_consents(db, session, combat, party, viewer_ids):
    entities = {str(c.id): c for c in party}
    result = []
    for record in (combat.grid_data or {}).get(LEDGER_KEY, {}).values():
        caster, target = entities.get(record['caster_id']), entities.get(record['target_id'])
        if not caster or not target or not viewer_ids.intersection({str(caster.id), str(target.id)}):
            continue
        _, status = await consent_status(db, session, combat.grid_data, caster, target)
        result.append({key: record[key] for key in ('id', 'spell_id', 'caster_id', 'target_id', 'version')}
            | {'spell_name': SPELL_NAME, 'status': status,
               'caster_name': caster.name, 'target_name': target.name,
               'can_decide': str(target.id) in viewer_ids and status != 'expired'})
    return result
