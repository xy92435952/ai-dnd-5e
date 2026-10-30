"""Explicit willingness by controllers or authored NPC policy; no spell costs.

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
from services.combat_core_spell_service import field

LEDGER_KEY = '_spell_consents'
SPELL_NAME = 'Stoneskin'


class SpellConsentRequired(HTTPException):
    def __init__(self):
        super().__init__(400, '石皮术需要目标明确同意；请先发送意愿请求，由目标当前控制者确认。')


def spell_id():
    return effect_identity({'spell_name': SPELL_NAME})['spell_id']


def consent_key(caster_id, target_id):
    return f'{spell_id()}:{caster_id}:{target_id}'


def npc_policy(actor):
    from schemas.enemy_behavior import EnemyBehavior
    try:
        return EnemyBehavior.model_validate(actor.get('ai_behavior') or {}).stoneskin_willingness
    except (ValueError, TypeError):
        return 'refuse'  # Missing/invalid legacy data never creates willingness.


async def control_stamp(db, session, character):
    if isinstance(character, dict):
        return ['npc', str(character['id']), npc_policy(character)]
    control = controller_for(session, character)
    return [control.kind, await character_operator(db, session, character),
            read_gameplay_state(session).adjudication.control_epochs.get(str(character.id), '')]


async def consent_status(db, session, grid, caster, target):
    record = (grid or {}).get(LEDGER_KEY, {}).get(consent_key(field(caster, 'id'), field(target, 'id')))
    if not record:
        return None, 'missing'
    valid = (record.get('caster_control') == await control_stamp(db, session, caster)
             and record.get('target_control') == await control_stamp(db, session, target))
    return record, record['status'] if valid else 'expired'


async def require_spell_consent(db, session, grid, caster, target):
    if str(field(caster, 'id')) == str(field(target, 'id')):
        return
    _, status = await consent_status(db, session, grid, caster, target)
    if status != 'accepted':
        raise SpellConsentRequired()


async def change_consent(db, *, session, combat, caster, target, action, expected_version):
    record, status = await consent_status(db, session, combat.grid_data, caster, target)
    version = int((record or {}).get('version', 0))
    if expected_version != version:
        raise HTTPException(409, '施法意愿已改变，请刷新后重新选择。')
    if str(field(caster, 'id')) == str(field(target, 'id')):
        raise HTTPException(400, '对自己施法无需另行确认意愿。')
    if action == 'request' and status not in {'missing', 'expired'}:
        # A new request cannot undo the recipient's refusal/revocation.
        return record
    if action != 'request' and status in {'missing', 'expired'}:
        raise HTTPException(409, '施法意愿请求已失效，请由施法者重新发起。')
    if action == 'revoke' and status != 'accepted':
        raise HTTPException(409, '当前没有可撤回的同意，请刷新意愿状态。')
    next_status = {'request': 'pending', 'accept': 'accepted', 'decline': 'declined', 'revoke': 'revoked'}[action]
    if isinstance(target, dict):
        if action != 'request':
            raise HTTPException(403, '非队伍生物的意愿由其自身决定，不能替它回应。')
        policy = npc_policy(target)
        non_party_ids = {str(e.get('id')) for e in (session.game_state or {}).get('enemies', [])}
        willing = policy == 'any_caster' or (policy == 'same_side' and str(field(caster, 'id')) in non_party_ids)
        next_status = 'accepted' if willing else 'declined'
    updated = {
        'id': (record or {}).get('id') or uuid4().hex,
        'combat_id': str(combat.id), 'spell_id': spell_id(),
        'caster_id': str(field(caster, 'id')), 'target_id': str(field(target, 'id')),
        'caster_control': await control_stamp(db, session, caster),
        'target_control': await control_stamp(db, session, target),
        'status': next_status,
        'version': version + 1,
    }
    if isinstance(target, dict):
        updated['decision_source'] = 'authored_npc_policy'
    grid = deepcopy(combat.grid_data or {})
    grid.setdefault(LEDGER_KEY, {})[consent_key(field(caster, 'id'), field(target, 'id'))] = updated
    combat.grid_data = grid
    flag_modified(combat, 'grid_data')
    return updated


async def public_consents(db, session, combat, party, viewer_ids):
    entities = {str(c.id): c for c in party}
    entities.update({str(e['id']): e for e in (session.game_state or {}).get('enemies', []) if e.get('id')})
    result = []
    for record in (combat.grid_data or {}).get(LEDGER_KEY, {}).values():
        caster, target = entities.get(record['caster_id']), entities.get(record['target_id'])
        if not caster or not target or not viewer_ids.intersection({str(field(caster, 'id')), str(field(target, 'id'))}):
            continue
        _, status = await consent_status(db, session, combat.grid_data, caster, target)
        result.append({key: record[key] for key in ('id', 'spell_id', 'caster_id', 'target_id', 'version')}
            | {'spell_name': SPELL_NAME, 'status': status,
               'caster_name': field(caster, 'name'), 'target_name': field(target, 'name'),
               'can_decide': not isinstance(target, dict) and str(target.id) in viewer_ids and status != 'expired'})
    return result


async def request_npc_cast_consent(db, *, session, combat, caster, target):
    """A selected NPC spell intent asks; it cannot answer a player's prompt."""
    from services.spell_effect_identity_service import same_effect_spell
    if not isinstance(caster, dict) or not any(same_effect_spell({'spell_name': name}, {'spell_name': SPELL_NAME})
            for name in [*(caster.get('known_spells') or []), *(caster.get('prepared_spells') or [])]):
        raise HTTPException(400, '该生物没有可用的石皮术，不能发起意愿请求。')
    if str(field(caster, 'id')) == str(field(target, 'id')):
        return
    record, _ = await consent_status(db, session, combat.grid_data, caster, target)
    return await change_consent(db, session=session, combat=combat, caster=caster, target=target,
        action='request', expected_version=int((record or {}).get('version', 0)))
