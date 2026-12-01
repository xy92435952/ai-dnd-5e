"""Resolve ready appearance spells after a creature finishes its Dodge action."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from services.character_control_service import is_ai_controlled
from services.combat_action_rules_service import can_take_reaction
from services.combat_death_save_service import turn_token
from services.combat_ready_action_service import READY_TRIGGER_TARGET_DODGES, resolve_ready_action
from services.combat_ready_illusion_service import perceives_illusion_trigger
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.combat_ready_trigger_service import PROMPT
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.weapon_bond_service import plane_of


DODGE_EVENT = '_dodge_ready_event'


async def _can_release(db, session, combat, caster, dodger, ready):
    if not caster or not ready:
        return False
    state = get_turn_state(combat, caster.id)
    return bool(
        ready.get('trigger') == READY_TRIGGER_TARGET_DODGES
        and ready.get('target_id') == str(dodger.id)
        and ready.get('ready_illusion_cast')
        and state.get('ready_action') == ready
        and not state.get('reaction_used')
        and can_take_reaction(caster)
        and ready_spell_concentration_matches(ready, caster.concentration)
        and plane_of(caster, session) == plane_of(dodger, session)
        and await perceives_illusion_trigger(
            db, combat, caster, str(dodger.id), (session.game_state or {}).get('enemies', []), None, ready)
    )


async def _release(db, session, combat, caster, dodger, ready, combat_service):
    return await resolve_ready_action(
        db=db, session=session, combat=combat, actor_id=caster.id, target_id=dodger.id, ready=ready,
        combat_service=combat_service, has_ally_adjacent_to=None,
    )


async def _advance(db, session, combat, dodger, event, combat_service):
    results = []
    while event['waiting']:
        actor_id, ready = event['waiting'].pop(0)
        caster = await db.get(Character, actor_id)
        if not await _can_release(db, session, combat, caster, dodger, ready):
            continue
        if is_ai_controlled(session, caster):
            if result := await _release(db, session, combat, caster, dodger, ready, combat_service):
                results.append(result)
            continue
        identity = f'ready-dodge:{uuid4()}'
        prompt = {
            'pending_reaction_id': identity, 'combat_id': str(combat.id),
            'reactor_character_id': actor_id, 'reactor_name': caster.name,
            'target_id': str(dodger.id), 'target_name': dodger.name, 'trigger': 'readied_spell',
            'resolution_stage': 'before_ready_action', 'can_react': True,
            'context': f"{dodger.name}完成闪避。是否释放已保留的{ready['spell_name']}？忽略后仍须维持专注。",
            'options': [{'type': 'ready_spell', 'label': '发动准备法术', 'character_id': actor_id,
                'target_id': str(dodger.id), 'cost': '消耗反应；释放已保留的法术能量，不重复扣法术位'}],
        }
        state = get_turn_state(combat, actor_id)
        state[PROMPT] = prompt
        save_turn_state(combat, actor_id, state)
        event['active'] = {'actor_id': actor_id, 'id': identity, 'ready': ready}
        break

    state = get_turn_state(combat, dodger.id)
    if event.get('active'):
        state[DODGE_EVENT] = event
    else:
        state.pop(DODGE_EVENT, None)
    save_turn_state(combat, dodger.id, state)
    return results


async def after_dodge(db, session, combat, dodger, combat_service):
    waiting = []
    for participant in combat.turn_order or []:
        actor_id = str(participant.get('character_id') or '')
        if not actor_id or actor_id == str(dodger.id):
            continue
        ready = (combat.turn_states or {}).get(actor_id, {}).get('ready_action') or {}
        if ready.get('trigger') != READY_TRIGGER_TARGET_DODGES or ready.get('target_id') != str(dodger.id):
            continue
        caster = await db.get(Character, actor_id)
        if await _can_release(db, session, combat, caster, dodger, ready):
            waiting.append((actor_id, deepcopy(ready)))
    if waiting:
        return await _advance(db, session, combat, dodger,
            {'turn': turn_token(combat), 'waiting': waiting}, combat_service)
    return []


def is_dodge_ready_prompt(prompt):
    return str((prompt or {}).get('pending_reaction_id') or '').startswith('ready-dodge:')


async def resolve_dodge_ready(db, session, combat, caster, req, combat_service):
    state = get_turn_state(combat, caster.id)
    prompt = state.get(PROMPT) or {}
    dodger = await db.get(Character, prompt['target_id'])
    dodger_state = get_turn_state(combat, dodger.id) if dodger else {}
    event = deepcopy(dodger_state.get(DODGE_EVENT) or {})
    active = event.get('active') or {}
    if (
        not dodger or not dodger_state.get('action_used') or not dodger_state.get('dodging')
        or event.get('turn') != turn_token(combat) or req.combat_id != str(combat.id)
        or active.get('actor_id') != str(caster.id)
        or not req.pending_reaction_id
        or active.get('id') != req.pending_reaction_id or prompt.get('pending_reaction_id') != req.pending_reaction_id
        or req.target_id not in {None, str(dodger.id)} or req.reaction_type not in {'ready_spell', 'decline'}
        or req.pending_spell_id or req.ready_spell_target_ids is not None or req.attack_maneuver is not None
    ):
        raise HTTPException(409, '这次准备动作机会已经改变，请刷新。')
    accepted = req.reaction_type == 'ready_spell'
    ready = active['ready']
    if accepted and not await _can_release(db, session, combat, caster, dodger, ready):
        raise HTTPException(409, '当前无法发动准备法术，可以放弃这次机会。')

    state.pop(PROMPT)
    save_turn_state(combat, caster.id, state)
    event.pop('active')
    results = []
    if accepted:
        result = await _release(db, session, combat, caster, dodger, ready, combat_service)
        if result:
            results.append(result)
    results.extend(await _advance(db, session, combat, dodger, event, combat_service))
    return {'action': 'reaction', 'actor_id': str(caster.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'narration': (f'{caster.name}选择发动准备法术。' if accepted else f'{caster.name}保留反应。'),
        'reaction_effect': {'type': 'ready_trigger', 'accepted': accepted, 'target_id': str(dodger.id)},
        'ready_action_results': results}
