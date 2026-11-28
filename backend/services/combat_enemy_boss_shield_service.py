"""Hold a paid legendary or lair hit while its NPC target casts Shield."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import CombatState
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_enemy_boss_absorb_service import _boss_cost_matches
from services.combat_legendary_action_service import find_lair_action
from services.combat_reaction_service import character_knows_shield
from services.combat_reaction_spell_timing_service import OWN_TURN_CAST
from services.combat_recharge_absorb_service import _counter_prompt
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_counterspell_service import _effect, _enemy, _settle
from services.enemy_shield_service import _saved_enemy, enemy_shield_payment_choice, pay_enemy_shield
from services.instant_counterspell_service import advance, save, windows
from services.spell_component_service import session_component_others

KIND = 'enemy_boss_weapon_shield'
_MISMATCH = '原传奇或巢穴攻击、护盾费用或回执已改变，请刷新。'
_OUTCOMES = {'resolved', 'countered', 'cancelled'}


def _marker(window):
    cast = window.cast_state
    root = window.stack[0]
    return {'counterspell_id': window.pending_spell_id, 'boss_receipt_key': cast['boss_receipt_key'],
        KIND: True, 'fingerprint': combat_command_fingerprint({
            'combat_id': window.combat_id, 'turn_token': window.turn_token, 'caster_id': window.caster_id,
            'checkpoint': window.pending_snapshot,
            'cast': {key: value for key, value in cast.items() if key != 'closing_combat'},
            'spell': {'id': root.id, 'caster_id': root.caster_id, 'side': root.side,
                'name': root.spell_name, 'level': root.spell_level},
        })}


def parent_matches(combat, window):
    cast = window.cast_state
    if (combat is None or window.engine != 'defense' or cast.get('parent_kind') != KIND
            or cast.get('automatic_enemy') is not True or window.combat_id != str(combat.id)
            or window.turn_token != turn_token(combat)):
        return False
    try:
        snapshot = window.pending_snapshot
        root = window.stack[0]
        state = get_turn_state(combat, window.caster_id)
        return (snapshot['target_id'] == window.caster_id == root.caster_id
            and snapshot['attack_roll']['target_id'] == window.caster_id
            and snapshot['attack_roll']['attacker_id'] == cast['source_id']
            and root.side == 'enemy' and root.spell_name == '护盾术'
            and root.spell_level == cast['payment']['slot_level']
            and state.get('pending_defense_cast') == _marker(window)
            and not state.get('pending_attack_reaction'))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return False


def _live_source(session, combat, cast):
    identity = cast['source_id']
    if cast['source_is_enemy']:
        source = _enemy(session, identity)
        if (source is not None and int(source.get('hp_current') or 0) > 0
                and present_in_scene(source, session)
                and (combat.entity_positions or {}).get(identity) == cast['source_position']):
            return source
        return None
    game_state = session.game_state or {}
    # A scene-level lair is a source of attacks without an initiative entry.
    found = find_lair_action(game_state, [], source_id=identity, action_id=cast['spent']['action'].get('id'))
    return found['source'] if found else None


def participants_present(session, combat, window):
    if not parent_matches(combat, window):
        return False
    target = _saved_enemy(session, combat, window.caster_id)
    snapshot = window.pending_snapshot
    return (target is not None and present_in_scene(target, session)
        and target.get('hp_current') == snapshot['target']['hp_current']
        and (combat.entity_positions or {}).get(window.caster_id) == snapshot['target_position']
        and _live_source(session, combat, window.cast_state) is not None)


def _require_paid_state(session, combat, window):
    cast = window.cast_state
    target = _saved_enemy(session, combat, window.caster_id)
    state = get_turn_state(combat, window.caster_id)
    if (target is not None and ((target.get('spell_slots') or {}) != cast['remaining_slots']
            or state.get('reaction_used') is not True
            or state.get(OWN_TURN_CAST) != cast['own_turn_reaction_spell_cast'])):
        raise HTTPException(409, _MISMATCH)
    if (cast['kind'] == 'lair' or _enemy(session, cast['source_id']) is not None) and not _boss_cost_matches(session, cast):
        raise HTTPException(409, _MISMATCH)


def _root_receipt(session, window):
    cast = window.cast_state
    row = combat_receipt(session, cast['boss_receipt_key'])
    if (row is None or row.response is None or row.combat_id != window.combat_id
            or row.actor_character_id != cast['source_id']
            or row.fingerprint != combat_command_fingerprint(cast['boss_payload'])
            or row.response.get('pending_counterspell') is not True
            or row.response.get('attack') != window.pending_snapshot['attack_roll']):
        return None
    prompt = row.response.get('reaction_prompt')
    return row if isinstance(prompt, dict) and prompt.get('instant_spell_id') == window.pending_spell_id else None


def require_origin_receipt(session, window, *, combat):
    if not parent_matches(combat, window) or not window.reactor_id or not window.reaction_id:
        raise HTTPException(409, _MISMATCH)
    row = _root_receipt(session, window)
    prompt = ((row.response if row else {}).get('reaction_prompt') or {})
    if (prompt.get('pending_reaction_id') != window.reaction_id
            or prompt.get('reactor_character_id') != window.reactor_id):
        raise HTTPException(409, _MISMATCH)
    _require_paid_state(session, combat, window)
    return row


async def project_waiting_enemy_replay(db, session, combat_id, key, response):
    spell_id = (response.get('reaction_prompt') or {}).get('instant_spell_id')
    window = next((item for item in windows(session).values() if item.cast_state.get('parent_kind') == KIND
        and (item.pending_spell_id == spell_id or item.cast_state.get('boss_receipt_key') == key)), None)
    if window is None:
        effect = response.get('reaction_effect') or {}
        if effect.get('source') == KIND and effect.get('outcome') == 'pending':
            raise HTTPException(409, _MISMATCH)
        if spell_id or response.get('pending_counterspell'):
            combat = await db.get(CombatState, combat_id)
            for state in (combat.turn_states or {}).values() if combat is not None else ():
                marker = state.get('pending_defense_cast') or {}
                if marker.get(KIND) and (marker.get('boss_receipt_key') == key
                        or marker.get('counterspell_id') == spell_id):
                    raise HTTPException(409, _MISMATCH)
        return response
    if (window.combat_id != str(combat_id) or window.cast_state.get('boss_receipt_key') != key
            or window.pending_spell_id != spell_id):
        raise HTTPException(409, _MISMATCH)
    combat = await db.get(CombatState, combat_id)
    require_origin_receipt(session, window, combat=combat)
    return {**response, 'reaction_prompt': await _counter_prompt(db, session, combat, window)}


def _shield_effect(window):
    return {**_effect(window, outcome=window.outcome), 'reaction_spent': True,
        'source': KIND, 'outcome': window.outcome or 'pending',
        'counterspell_events': [{key: deepcopy(value) for key, value in event.items()
            if key not in {'frame_id', 'target_frame_id'}} for event in window.events]}


def _settle_spell(db, session, combat, window, attack_roll, enemy):
    if window.outcome not in _OUTCOMES:
        raise HTTPException(409, _MISMATCH)
    original = {'attack_roll': attack_roll}
    effect, _ = _settle(db, session, combat, window, original, enemy,
        outcome=window.outcome)
    return {**effect, **_shield_effect(window)}


async def offer_enemy_boss_shield(db, session, combat, frame, target_enemy, attack_roll, *, damage_dice, damage_type):
    if not attack_roll.get('hit') or not character_knows_shield(target_enemy):
        return attack_roll, None, None
    caster_id = str(target_enemy['id'])
    state = get_turn_state(combat, caster_id)
    if state.get('pending_defense_cast') or state.get('pending_attack_reaction'):
        raise HTTPException(409, _MISMATCH)
    others = await session_component_others(db, session)
    choice = enemy_shield_payment_choice(session, combat, target_enemy, attack_roll, component_others=others)
    if choice is None:
        return attack_roll, None, None
    if not _boss_cost_matches(session, frame):
        raise HTTPException(409, _MISMATCH)

    kind, request, source_id = frame['kind'], frame['request'], frame['source_id']
    payment = pay_enemy_shield(session, combat, target_enemy, choice, component_others=others)
    state = get_turn_state(combat, caster_id)
    positions = combat.entity_positions or {}
    target = {key: deepcopy(target_enemy[key]) for key in ('id', 'name', 'hp_current', 'hp_max')
        if key in target_enemy}
    source = {key: deepcopy(frame['source'][key]) for key in ('id', 'name', 'legendary_action_uses',
        'legendary_action_uses_remaining') if key in frame['source']}
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=str(uuid4()),
        pending_snapshot={'target_id': caster_id, 'target': target, 'target_position': deepcopy(positions.get(caster_id)),
            'attack_roll': deepcopy(attack_roll), 'damage_dice': damage_dice, 'damage_type': damage_type},
        cast_state={'parent_kind': KIND, 'automatic_enemy': True, 'actor_name': target_enemy.get('name') or '敌方施法者',
            'kind': kind, 'source_id': source_id, 'source': source,
            'source_is_enemy': _enemy(session, source_id) is not None,
            'source_position': deepcopy(positions.get(source_id)), 'spent': deepcopy(frame['spent']),
            'boss_receipt_key': f"boss-window:{combat.id}:{kind}:{request['window_id']}",
            'boss_payload': {'kind': kind, 'skip': False, **deepcopy(request)},
            'payment': payment, 'remaining_slots': deepcopy(target_enemy.get('spell_slots') or {}),
            'own_turn_reaction_spell_cast': deepcopy(state.get(OWN_TURN_CAST))},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy',
            spell_name='护盾术', spell_level=payment['slot_level'])])
    state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, caster_id, state)
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        return attack_roll, _shield_effect(window), await _counter_prompt(db, session, combat, window)
    effect = _settle_spell(db, session, combat, window, attack_roll, target_enemy)
    return attack_roll, effect, None


def _close(db, session, combat, window, attack_roll):
    window.outcome = 'cancelled'
    row = _root_receipt(session, window)
    intact = parent_matches(combat, window)
    effect = _settle_spell(db, session, combat, window, attack_roll, None)
    response = deepcopy(row.response) if row else {}
    response.update(action=response.get('action', 'combat_end'), resolution='interrupted',
        hit=None, is_crit=None, reaction_prompt=None, pending_counterspell=False, pending_save=False,
        pending_defense=False, pending_damage=False, awaiting_reaction=False, player_can_react=False,
        combat_over=True, combat=None, reaction_effect=effect,
        narration='战斗结束，护盾术失效，已付法术位和反应保留。')
    response['log_msg'] = response['narration']
    for key in ('special_action', 'dice_result', f"{window.cast_state['kind']}_action"):
        if isinstance(response.get(key), dict):
            response[key].update(awaiting_reaction=False, resolution='interrupted', cancelled=True, reaction_effect=effect)
    if intact and row:
        cast = window.cast_state
        remember_combat_response(session, key=cast['boss_receipt_key'], combat_id=window.combat_id,
            actor_id=cast['source_id'], payload=cast['boss_payload'], response=response)
    return response, CombatUpdate(**response)


def _link_boss_return_choices(combat, window):
    from services.combat_banishment_return_boss_service import FRAME, save_frame

    cast = window.cast_state
    frame = deepcopy((combat.grid_data or {}).get(FRAME))
    if not frame or frame.get('key') != cast['boss_receipt_key']:
        return
    if (frame.get('payload') != cast['boss_payload'] or frame.get('combat_id') != window.combat_id
            or frame.get('actor_id') != cast['source_id']):
        raise HTTPException(409, _MISMATCH)
    receipts = frame['receipts']
    tracked = {entry['key'] for entry in receipts}
    for choice in window.choices:
        key = f"reaction:{choice['event_id']}"
        if key not in tracked:
            receipts.append({'key': key, 'actor_id': choice['actor_id'], 'payload': deepcopy(choice['payload'])})
            tracked.add(key)
    save_frame(combat, frame)


async def continue_cast(db, session, combat, window):
    from api.combat.lair_actions import LairActionRequest, _finish_lair_action
    from api.combat.legendary_actions import LegendaryActionRequest, _finish_legendary_action, settle_legendary_enemy_attack

    snapshot, cast = window.pending_snapshot, window.cast_state
    attack_roll = deepcopy(snapshot['attack_roll'])
    if cast.get('closing_combat') or not session.combat_active:
        return _close(db, session, combat, window, attack_roll)
    if not parent_matches(combat, window) or _root_receipt(session, window) is None:
        raise HTTPException(409, _MISMATCH)
    _require_paid_state(session, combat, window)
    source = _live_source(session, combat, cast)
    target = _saved_enemy(session, combat, window.caster_id)
    if not participants_present(session, combat, window):
        window.outcome = 'cancelled'
    next_prompt = await _counter_prompt(db, session, combat, window) if not window.outcome else None
    shield = (_shield_effect(window) if next_prompt else _settle_spell(db, session, combat, window, attack_roll, target))
    result = await settle_legendary_enemy_attack(db, session=session, combat=combat,
        action=cast['spent']['action'], target=target if target is not None else snapshot['target'], attack_roll=attack_roll,
        damage_dice=snapshot['damage_dice'], damage_type=snapshot['damage_type'],
        shield_effect=shield, reaction_prompt=next_prompt)
    if cast['kind'] == 'lair':
        request, finish = LairActionRequest, _finish_lair_action
    else:
        request, finish = LegendaryActionRequest, _finish_legendary_action
    payload = {key: value for key, value in cast['boss_payload'].items() if key not in {'kind', 'skip'}}
    await finish(db, session=session, combat=combat, req=request(**payload), actor=source or cast['source'],
        spent=cast['spent'], effect=result, user_id=None, waiting_for_shield=bool(next_prompt))
    response = deepcopy(combat_receipt(session, cast['boss_receipt_key']).response)
    if response.get('return_boss'):
        _link_boss_return_choices(combat, window)
    return response, CombatUpdate(**response)
