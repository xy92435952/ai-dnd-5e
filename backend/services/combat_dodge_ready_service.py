"""Resolve ready appearance spells after a creature finishes its Dodge action."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from services.character_control_service import is_ai_controlled
from services.combat_action_rules_service import can_take_reaction
from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from services.combat_core_spell_service import field, resolve_target
from services.combat_death_save_service import turn_token
from services.combat_ready_action_service import READY_TRIGGER_TARGET_DODGES, resolve_ready_action
from services.combat_ready_illusion_service import matches_enemy_illusion_hold, perceives_illusion_trigger
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.combat_ready_trigger_service import PROMPT
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.weapon_bond_service import plane_of


DODGE_EVENT = '_dodge_ready_event'


async def _can_release(db, session, combat, caster, dodger, ready):
    if not caster or not ready:
        return False
    state = get_turn_state(combat, field(caster, 'id'))
    dodger_id = str(field(dodger, 'id'))
    return bool(
        ready.get('trigger') == READY_TRIGGER_TARGET_DODGES
        and ready.get('target_id') == dodger_id
        and ready.get('ready_illusion_cast')
        and state.get('ready_action') == ready
        and not state.get('reaction_used')
        and can_take_reaction(caster)
        and (matches_enemy_illusion_hold(caster, ready) if isinstance(caster, dict)
            else ready_spell_concentration_matches(ready, caster.concentration))
        and plane_of(caster, session) == plane_of(dodger, session)
        and await perceives_illusion_trigger(
            db, combat, caster, dodger_id, (session.game_state or {}).get('enemies', []), None, ready)
    )


async def _release(db, session, combat, caster, dodger, ready, combat_service):
    return await resolve_ready_action(
        db=db, session=session, combat=combat, actor_id=field(caster, 'id'), target_id=field(dodger, 'id'),
        ready=ready,
        combat_service=combat_service, has_ally_adjacent_to=None,
    )


async def _advance(db, session, combat, dodger, event, combat_service):
    dodger_id = str(field(dodger, 'id'))
    dodger_name = field(dodger, 'name')
    results = []
    while event['waiting']:
        actor_id, ready = event['waiting'].pop(0)
        caster = await resolve_target(db, (session.game_state or {}).get('enemies', []), actor_id)
        if not await _can_release(db, session, combat, caster, dodger, ready):
            continue
        if isinstance(caster, dict) or is_ai_controlled(session, caster):
            if result := await _release(db, session, combat, caster, dodger, ready, combat_service):
                results.append(result)
            continue
        identity = f'ready-dodge:{uuid4()}'
        prompt = {
            'pending_reaction_id': identity, 'combat_id': str(combat.id),
            'reactor_character_id': actor_id, 'reactor_name': caster.name,
            'target_id': dodger_id, 'target_name': dodger_name, 'trigger': 'readied_spell',
            'resolution_stage': 'before_ready_action', 'can_react': True,
            'context': f"{dodger_name}完成闪避。是否释放已保留的{ready['spell_name']}？忽略后仍须维持专注。",
            'options': [{'type': 'ready_spell', 'label': '发动准备法术', 'character_id': actor_id,
                'target_id': dodger_id, 'cost': '消耗反应；释放已保留的法术能量，不重复扣法术位'}],
        }
        state = get_turn_state(combat, actor_id)
        state[PROMPT] = prompt
        save_turn_state(combat, actor_id, state)
        event['active'] = {'actor_id': actor_id, 'id': identity, 'ready': ready}
        break

    state = get_turn_state(combat, dodger_id)
    if event.get('active') or (event.get('ai') and DODGE_EVENT in state):
        state[DODGE_EVENT] = event
    else:
        state.pop(DODGE_EVENT, None)
    save_turn_state(combat, dodger_id, state)
    return results


async def after_dodge(db, session, combat, dodger, combat_service, *, ai=None):
    dodger_id = str(field(dodger, 'id'))
    waiting = []
    for participant in combat.turn_order or []:
        actor_id = str(participant.get('character_id') or '')
        if not actor_id or actor_id == dodger_id:
            continue
        ready = (combat.turn_states or {}).get(actor_id, {}).get('ready_action') or {}
        if ready.get('trigger') != READY_TRIGGER_TARGET_DODGES or ready.get('target_id') != dodger_id:
            continue
        caster = await resolve_target(db, (session.game_state or {}).get('enemies', []), actor_id)
        if await _can_release(db, session, combat, caster, dodger, ready):
            waiting.append((actor_id, deepcopy(ready)))
    if waiting:
        return await _advance(db, session, combat, dodger,
            {'turn': turn_token(combat), 'waiting': waiting, **({'ai': ai} if ai is not None else {})}, combat_service)
    return []


def is_dodge_ready_prompt(prompt):
    return str((prompt or {}).get('pending_reaction_id') or '').startswith('ready-dodge:')


async def resolve_dodge_ready(db, session, combat, caster, req, combat_service):
    state = get_turn_state(combat, caster.id)
    prompt = state.get(PROMPT) or {}
    dodger_id = prompt['target_id']
    dodger = await resolve_target(db, (session.game_state or {}).get('enemies', []), dodger_id)
    dodger_state = get_turn_state(combat, dodger_id) if dodger else {}
    event = deepcopy(dodger_state.get(DODGE_EVENT) or {})
    active = event.get('active') or {}
    if (
        not dodger or not dodger_state.get('dodging')
        or event.get('turn') != turn_token(combat) or req.combat_id != str(combat.id)
        or active.get('actor_id') != str(caster.id)
        or not req.pending_reaction_id
        or active.get('id') != req.pending_reaction_id or prompt.get('pending_reaction_id') != req.pending_reaction_id
        or req.target_id not in {None, dodger_id} or req.reaction_type not in {'ready_spell', 'decline'}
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
        'reaction_effect': {'type': 'ready_trigger', 'accepted': accepted, 'target_id': dodger_id},
        'ready_action_results': results,
        **({'ai_turn_resumable': not event.get('active')} if event.get('ai') else {})}


def ai_dodge_event(combat, actor_id, token):
    event = get_turn_state(combat, actor_id).get(DODGE_EVENT) or {}
    return event if event.get('ai') and event.get('turn') == token else None


def ai_dodge_prompt(combat, event):
    active = event.get('active') or {}
    if not active:
        return None
    prompt = get_turn_state(combat, active['actor_id']).get(PROMPT)
    if not prompt or prompt.get('pending_reaction_id') != active['id']:
        raise HTTPException(409, '原闪避触发的反应选择已改变，请刷新。')
    return prompt


def finish_ai_dodge_event(combat, actor_id, event):
    if event.get('active'):
        raise HTTPException(409, '请先完成闪避触发的反应选择。')
    state = get_turn_state(combat, actor_id)
    if not state.get('dodging'):
        raise HTTPException(409, '原闪避动作已改变，请刷新。')
    state.pop(DODGE_EVENT)
    save_turn_state(combat, actor_id, state)


def save_ai_dodge_prefix(combat, actor_id, event, prefix):
    if prefix:
        state = get_turn_state(combat, actor_id)
        state[DODGE_EVENT] = {**event, 'prefix': deepcopy(prefix)}
        save_turn_state(combat, actor_id, state)


def _receipt_key(combat_id, token):
    return f'ai-dodge-ready:{combat_id}:{token}'


def remember_ai_dodge(session, combat, actor_id, token, response, *, waiting):
    combat_id = str(combat.id)
    remember_combat_response(session, key=_receipt_key(combat_id, token), combat_id=combat_id,
        actor_id=actor_id, payload={'combat_id': combat_id, 'expected_turn_token': token},
        response={'waiting': waiting, 'result': response})


async def replay_ai_dodge(db, session, combat, req, user_id):
    if not (req.combat_id and req.expected_turn_token):
        return None
    record = combat_receipt(session, _receipt_key(req.combat_id, req.expected_turn_token))
    if record is None:
        return None
    actor = await db.get(Character, record.actor_character_id)
    if actor is not None:
        from api.deps import assert_can_act
        await assert_can_act(session, user_id, actor.id, db,
            require_current_turn=False, allow_incapacitated=True)
    replay = replay_combat_response(record, {
        'combat_id': req.combat_id, 'expected_turn_token': req.expected_turn_token})
    if not replay['waiting']:
        from services.ai_counterspell_service import identity
        # Turn-start hazards and legendary windows can advance the same receipt.
        # Their existing continuation remains authoritative once Dodge has settled.
        if combat_receipt(session, identity(req.combat_id, req.expected_turn_token)):
            return None
        return replay['result']
    event = (ai_dodge_event(combat, record.actor_character_id, req.expected_turn_token)
        if combat and str(combat.id) == req.combat_id and turn_token(combat) == req.expected_turn_token else None)
    if event is None:
        raise HTTPException(409, '原AI闪避等待已结束，请刷新。')
    prompt = ai_dodge_prompt(combat, event)
    return {**replay['result'], 'reaction_prompt': prompt} if prompt else None
