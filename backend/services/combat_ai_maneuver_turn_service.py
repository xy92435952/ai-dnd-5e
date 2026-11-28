"""Replay an AI turn around its paid Maneuvering Attack movement."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_command_service import (
    combat_command_fingerprint, combat_receipt, remember_combat_response, replay_combat_response,
)
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state


_PHASE = 'ai_maneuver_turn_phase'
_STALE = '原AI机动攻击的伤害、等待或回执已改变，请刷新。'
_ATTACK = ('damage', 'attack_result', 'maneuver_results', 'target_id')


def _origin(combat_id, token, actor_id):
    return {'key': f'ai-maneuver:{combat_id}:{token}', 'combat_id': str(combat_id), 'actor_id': str(actor_id),
        'payload': {'combat_id': str(combat_id), 'expected_turn_token': token}}


def _same_prompt(a, b):
    return bool(a and b and a.get('pending_reaction_id') and all(a.get(key) == b.get(key) for key in
        ('pending_reaction_id', 'reactor_character_id', 'trigger', 'instant_spell_id')))


def _attack_lives(combat, actor, attack, token):
    if not combat or not combat.turn_order or turn_token(combat) != token or token.rsplit(':', 1)[-1] != str(actor):
        return None
    state = get_turn_state(combat, actor)
    saved = state.get('ai_attack_continuation') or {}
    if (not attack or saved.get('ai_aftermath_id') != attack or not state.get('action_used')
            or state.get('attacks_made') != saved.get('attacks_completed')
            or not isinstance(saved.get('resolved_attacks'), dict)):
        return None
    return saved


def require_paid_ai_attack(session, combat, source):
    prompt = source['prompt']
    attack, actor, token = (prompt[key] for key in ('pending_attack_id', 'source_id', 'turn_token'))
    paid = _attack_lives(combat, actor, attack, token)
    record = combat_receipt(session, f'damage:{attack}')
    if (not paid or not record or record.actor_character_id != actor or record.combat_id != str(combat.id)
            or record.fingerprint != combat_command_fingerprint({'pending_attack_id': attack})):
        raise HTTPException(409, _STALE)
    receipt = record.response or {}
    facts = paid['resolved_attacks']
    if (receipt.get('actor_id') != actor or receipt.get('pending_attack_id') != attack
            or receipt.get('target_id') != prompt.get('target_id')
            or (receipt.get('maneuver_effect') or {}).get('name') != 'maneuvering'
            or any(receipt.get(key) != facts.get(key) for key in _ATTACK)):
        raise HTTPException(409, _STALE)
    return receipt


def _push_facts(result):
    attack = deepcopy(result.get('attack_result') or {})
    if isinstance(attack.get('maneuver'), dict):
        attack['maneuver'].pop('effect', None)
    maneuvers = [{key: value for key, value in item.items() if key != 'effect'}
        for item in result.get('maneuver_results') or []]
    return (result.get('damage'), result.get('target_id'), attack, maneuvers)


def require_paid_push_result(session, combat, owner, attack):
    saved = _attack_lives(combat, owner, attack, turn_token(combat))
    record = combat_receipt(session, f'damage:{attack}')
    if (not saved or not record or not record.response or record.actor_character_id != owner
            or record.combat_id != str(combat.id)
            or record.fingerprint != combat_command_fingerprint({'pending_attack_id': attack})):
        raise HTTPException(409, _STALE)
    paid = record.response
    if (paid.get('actor_id') != owner or paid.get('pending_attack_id') != attack
            or (paid.get('maneuver_effect') or {}).get('name') != 'pushing'
            or _push_facts(paid) != _push_facts(saved['resolved_attacks'])):
        raise HTTPException(409, _STALE)
    return paid


def _check_push_turn(session, combat, root, owner, attack):
    from services.combat_ai_budget_service import merge_action_results

    paid = require_paid_push_result(session, combat, owner, attack)
    saved = get_turn_state(combat, owner)['ai_attack_continuation']
    merged = merge_action_results([*(saved.get('return_prefix') or []), paid])
    if (_push_facts(root) != _push_facts(merged) or root.get('pending_attack_id') != attack
            or root.get('maneuver_effect') != paid.get('maneuver_effect')
            or bool(root.get('pending_pushing')) != bool(paid.get('pending_pushing'))
            or bool(root.get('pending_movement')) != bool(paid.get('pending_movement'))):
        raise HTTPException(409, _STALE)
    return paid


def pushing_turn_bound(session, combat, owner, attack):
    origin = _origin(combat.id, turn_token(combat), owner)
    row = combat_receipt(session, origin['key'])
    return bool(row and row.response and row.actor_character_id == str(owner)
        and row.combat_id == str(combat.id) and row.response.get('pending_attack_id') == attack
        and (row.response.get('maneuver_effect') or {}).get('name') == 'pushing')


def sync_pushing_turn(session, combat, pending, result, *, closed=False):
    from services.combat_ai_budget_service import merge_action_results

    owner = str(pending['maneuver']['source_id'])
    token = turn_token(combat)
    attack = pending['pending_attack_id']
    origin = _origin(combat.id, token, owner)
    record = combat_receipt(session, origin['key'])
    previous = {}
    if record is not None:
        if record.actor_character_id != owner or record.combat_id != str(combat.id):
            raise HTTPException(409, _STALE)
        previous = replay_combat_response(record, origin['payload'])
        if (previous.get('pending_attack_id') != attack
                and previous.get(_PHASE) != 'resume'):
            raise HTTPException(409, _STALE)
    paid = require_paid_push_result(session, combat, owner, attack)
    state = get_turn_state(combat, owner)
    prefix = state['ai_attack_continuation'].get('return_prefix') or []
    response = {**previous, **merge_action_results([*prefix, paid]),
        'entity_positions': deepcopy(combat.entity_positions)}
    for key in ('actor_name', 'player_targeted', 'next_turn_index', 'round_number'):
        if key in result:
            response[key] = result[key]
    waiting = bool(not closed and response.get('reaction_prompt') and response.get('pending_movement'))
    if closed:
        response.update(ai_turn_resumable=False, ai_turn_continues=False)
    response.update(player_can_react=waiting,
        **{_PHASE: 'complete' if closed else 'waiting' if waiting else 'resume'})
    remember_combat_response(session, **origin, response=response)


def require_ai_push_window(session, combat, window):
    owner, attack = (window.cast_state[key] for key in ('owner_id', 'attack_id'))
    origin = _origin(combat.id, window.turn_token, owner)
    record = combat_receipt(session, origin['key'])
    if not record or record.actor_character_id != owner or record.combat_id != str(combat.id):
        raise HTTPException(409, _STALE)
    root = replay_combat_response(record, origin['payload'])
    paid = _check_push_turn(session, combat, root, owner, attack)
    prompt = root.get('reaction_prompt') or {}
    if (root.get(_PHASE) != 'waiting' or not root.get('pending_movement') or not root.get('pending_pushing')
            or not _same_prompt(prompt, paid.get('reaction_prompt'))
            or prompt.get('instant_spell_id') != window.pending_spell_id
            or prompt.get('pending_reaction_id') != window.reaction_id
            or prompt.get('reactor_character_id') != window.reactor_id):
        raise HTTPException(409, _STALE)


async def _replay_pushing_turn(db, session, combat, result, owner, attack, phase):
    if result.get('ai_return'):
        return None
    paid = _check_push_turn(session, combat, result, owner, attack)
    if phase == 'resume' and not result.get('pending_movement'):
        return None
    prompt = result.get('reaction_prompt') or {}
    if (phase != 'waiting' or not result.get('pending_movement')
            or not _same_prompt(prompt, paid.get('reaction_prompt'))):
        raise HTTPException(409, _STALE)
    if prompt.get('pushing_feather_fall_counterspell'):
        from services.instant_counterspell_service import windows
        from services.pushing_feather_fall_counterspell_service import require_origin_receipt

        window = windows(session).get(prompt.get('instant_spell_id'))
        if not window or window.reaction_id != prompt.get('pending_reaction_id'):
            raise HTTPException(409, _STALE)
        require_origin_receipt(session, window, combat=combat)
    elif prompt.get('reaction_move_feather_fall_counterspell'):
        from services.instant_counterspell_service import windows
        from services.reaction_move_feather_fall_counterspell_service import require_origin_receipt

        window = windows(session).get(prompt.get('instant_spell_id'))
        if (not window or window.reaction_id != prompt.get('pending_reaction_id')
                or window.reactor_id != prompt.get('reactor_character_id')):
            raise HTTPException(409, _STALE)
        await require_origin_receipt(db, session, window, combat=combat)
    else:
        from services.combat_active_aftermath_service import aftermath_prompts

        if not any(_same_prompt(prompt, row) for row in await aftermath_prompts(db, combat, owner, attack)):
            raise HTTPException(409, _STALE)
    return result


def _matches_paid_root(combat, actor, root, paid):
    prefix = get_turn_state(combat, actor)['ai_attack_continuation'].get('return_prefix', [])
    maneuvers = paid.get('maneuver_results') or []
    return (root.get('damage') == sum(item.get('damage') or 0 for item in [*prefix, paid])
        and root.get('attack_result') == paid.get('attack_result')
        and bool(maneuvers) and root.get('maneuver_results', [])[-len(maneuvers):] == maneuvers)


def automatic_maneuver_origin(combat, prompt):
    return _origin(combat.id, prompt['turn_token'], prompt['source_id'])


def bind_automatic_maneuver_turn(session, combat, source, paid):
    """Save the AI root only once its automatic route enters a hostile fall."""
    prompt = source['prompt']
    origin = automatic_maneuver_origin(combat, prompt)
    if source['ai_maneuver_origin'] != origin:
        raise HTTPException(409, _STALE)
    row = combat_receipt(session, origin['key'])
    if row is not None:
        if row.actor_character_id != origin['actor_id'] or row.combat_id != origin['combat_id']:
            raise HTTPException(409, _STALE)
        root = replay_combat_response(row, origin['payload'])
        if root.get('pending_attack_id') == prompt['pending_attack_id'] and root.get(_PHASE) == 'waiting':
            return
        if root.get(_PHASE) != 'resume':
            raise HTTPException(409, _STALE)
    from services.combat_ai_budget_service import merge_action_results

    prefix = get_turn_state(combat, origin['actor_id'])['ai_attack_continuation'].get('return_prefix', [])
    response = merge_action_results([*prefix, paid])
    response[_PHASE] = 'waiting'
    remember_combat_response(session, **origin, response=response)


def capture_ai_maneuver_origin(session, combat, prompt):
    if not prompt.get('ai_attack_followup'):
        return None
    actor = prompt['source_id']
    origin = _origin(combat.id, prompt['turn_token'], actor)
    record = combat_receipt(session, origin['key'])
    if record is None:
        return None  # A legacy paid AI turn can still finish its earlier movement.
    paid = require_paid_ai_attack(session, combat, {'prompt': prompt})
    if record.actor_character_id != actor or record.combat_id != str(combat.id):
        raise HTTPException(409, _STALE)
    root = replay_combat_response(record, origin['payload'])
    if (root.get(_PHASE) != 'waiting' or not root.get('pending_movement')
            or root.get('actor_id') != actor or root.get('pending_attack_id') != prompt['pending_attack_id']
            or not _same_prompt(root.get('reaction_prompt'), prompt)
            or not _same_prompt(paid.get('reaction_prompt'), prompt)
            or not _matches_paid_root(combat, actor, root, paid)):
        raise HTTPException(409, _STALE)
    return origin


def remember_maneuver_turn(session, combat, actor_id, token, result):
    if not combat or not actor_id or not token:
        return
    origin = _origin(combat.id, token, actor_id)
    record = combat_receipt(session, origin['key'])
    prompt = result.get('reaction_prompt') or {}
    if record is None and not (prompt.get('trigger') == 'maneuver_movement' and prompt.get('ai_attack_followup')
            and result.get('pending_movement') and result.get('pending_attack_id') == prompt.get('pending_attack_id')
            and _attack_lives(combat, actor_id, prompt.get('pending_attack_id'), token)):
        return
    terminal = not session.combat_active or turn_token(combat) != token
    phase = 'complete' if terminal else 'waiting' if prompt else 'resume'
    response = {**result, _PHASE: phase}
    if terminal:
        response.setdefault('pending_movement', False)
        response.setdefault('pending_counterspell', False)
        result.setdefault('pending_movement', False)
        result.setdefault('pending_counterspell', False)
        if record and ((record.response or {}).get('maneuver_effect') or {}).get('name') == 'pushing':
            response.setdefault('pending_pushing', False)
            result.setdefault('pending_pushing', False)
    remember_combat_response(session, **origin, response=response)


def sync_maneuver_turn(session, combat, prompt, response, *, closed=False):
    origin = _origin(combat.id, prompt['turn_token'], prompt['source_id'])
    record = combat_receipt(session, origin['key'])
    if record is None:
        return
    if record.actor_character_id != origin['actor_id'] or record.combat_id != origin['combat_id']:
        raise HTTPException(409, _STALE)
    root = replay_combat_response(record, origin['payload'])
    if root.get('pending_attack_id') != prompt['pending_attack_id'] or root.get(_PHASE) != 'waiting':
        raise HTTPException(409, _STALE)
    if closed and 'reaction_movement_result' in response:
        from services.combat_reaction_move_continuation_service import close_maneuver_fall_effect

        movement = deepcopy(response['reaction_movement_result'])
        root['reaction_movement_result'] = movement
        narration = (response.get('maneuver_effect') or {}).get('narration')
        if narration:
            root = close_maneuver_fall_effect(root, movement, narration)
    root.update({key: deepcopy(response[key]) for key in ('reaction_prompt', 'pending_movement', 'pending_counterspell',
        'pending_damage', 'pending_defense', 'pending_save', 'ai_turn_resumable', 'combat_over', 'outcome',
        'target_state', 'target_new_hp', 'target_results', 'entity_positions', 'maneuver_effect') if key in response})
    waiting = bool(root.get('pending_movement') and root.get('reaction_prompt'))
    if not waiting:
        root.update(reaction_prompt=None, pending_counterspell=False, pending_defense=False, pending_damage=False)
    root.update(player_can_react=waiting, **{_PHASE: 'complete' if closed else 'waiting' if waiting else 'resume'})
    remember_combat_response(session, **origin, response=root)


def require_ai_maneuver_window(session, combat, window, frame):
    source = frame['source']
    origin, prompt = source['ai_maneuver_origin'], source['prompt']
    paid = require_paid_ai_attack(session, combat, source)
    row = combat_receipt(session, origin['key'])
    if (origin != _origin(combat.id, window.turn_token, prompt['source_id']) or not row
            or row.actor_character_id != origin['actor_id'] or row.combat_id != origin['combat_id']):
        raise HTTPException(409, _STALE)
    root = replay_combat_response(row, origin['payload'])
    root_prompt = root.get('reaction_prompt') or {}
    if (root.get(_PHASE) != 'waiting' or not root.get('pending_movement')
            or root.get('actor_id') != origin['actor_id'] or root.get('pending_attack_id') != prompt['pending_attack_id']
            or root_prompt.get('instant_spell_id') != window.pending_spell_id
            or root_prompt.get('pending_reaction_id') != window.reaction_id
            or root_prompt.get('reactor_character_id') != window.reactor_id
            or (root.get('maneuver_effect') or {}).get('name') != 'maneuvering'
            or not _matches_paid_root(combat, origin['actor_id'], root, paid)):
        raise HTTPException(409, _STALE)


async def replay_maneuver_turn(db, session, combat, req):
    """The public endpoint has already authenticated the current AI driver."""
    combat_id = req.combat_id or (str(combat.id) if combat else None)
    token = req.expected_turn_token or (turn_token(combat) if combat and combat.turn_order else None)
    if not combat_id or not token:
        return None
    actor_id = token.rsplit(':', 1)[-1]
    origin = _origin(combat_id, token, actor_id)
    row = combat_receipt(session, origin['key'])
    if row is None:
        return None
    if row.combat_id != combat_id or row.actor_character_id != actor_id:
        raise HTTPException(409, _STALE)
    result = replay_combat_response(row, origin['payload'])
    phase = result.pop(_PHASE, None)
    if phase == 'complete':
        return result
    attack = result.get('pending_attack_id')
    if not combat or str(combat.id) != combat_id or not _attack_lives(combat, actor_id, attack, token):
        raise HTTPException(409, _STALE)
    if (result.get('maneuver_effect') or {}).get('name') == 'pushing':
        return await _replay_pushing_turn(db, session, combat, result, actor_id, attack, phase)
    if phase == 'resume' and not result.get('pending_movement'):
        paid = require_paid_ai_attack(session, combat, {'prompt': {'source_id': actor_id, 'pending_attack_id': attack,
            'target_id': result.get('target_id'), 'turn_token': token}})
        if not _matches_paid_root(combat, actor_id, result, paid):
            raise HTTPException(409, _STALE)
        return None  # The same command now advances only its previously paid action.
    prompt = result.get('reaction_prompt') or {}
    if phase != 'waiting' or not result.get('pending_movement'):
        raise HTTPException(409, _STALE)
    if prompt.get('reaction_move_feather_fall_counterspell'):
        from services.enemy_reaction_move_feather_fall_service import require_origin_receipt
        from services.instant_counterspell_service import windows

        window = windows(session).get(prompt.get('instant_spell_id'))
        if not window or window.reaction_id != prompt.get('pending_reaction_id'):
            raise HTTPException(409, _STALE)
        await require_origin_receipt(db, session, combat, window)
    elif prompt.get('trigger') == 'maneuver_movement':
        active = get_turn_state(combat, prompt.get('reactor_character_id')).get('pending_maneuver_move')
        if not _same_prompt(active, prompt):
            raise HTTPException(409, _STALE)
        paid = require_paid_ai_attack(session, combat, {'prompt': prompt})
        if not _matches_paid_root(combat, actor_id, result, paid):
            raise HTTPException(409, _STALE)
    return result
