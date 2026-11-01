"""Refresh a manual condition receipt after its saved return consequences."""
from copy import deepcopy

from models import Character


async def refresh_condition_return_state(db, session, response):
    identity = str(response['entity_id'])
    previous = response.get('target_state') or {}
    if previous.get('is_enemy'):
        entity = next((e for e in (session.game_state or {}).get('enemies', []) if str(e.get('id')) == identity), None)
    else:
        entity = await db.get(Character, identity)
        if entity and str(entity.session_id) != str(session.id):
            entity = None
    if entity is None:
        return
    from services.spell_component_service import field
    from services.dnd_rules import get_life_state
    hp = field(entity, 'hp_current')
    state = {**previous, 'conditions': list(field(entity, 'conditions') or []),
        'condition_durations': deepcopy(field(entity, 'condition_durations') or {}),
        'hp_current': hp, 'new_hp': hp, 'concentration': field(entity, 'concentration'),
        'life_state': ('dead' if int(hp or 0) <= 0 else 'alive') if isinstance(entity, dict) else get_life_state(entity)}
    response.update(conditions=list(state['conditions']), concentration=state['concentration'], target_state=state)
    for container in (response.get('dice_result'), response.get('special_action')):
        if isinstance(container, dict):
            container['target_state'] = deepcopy(state)
