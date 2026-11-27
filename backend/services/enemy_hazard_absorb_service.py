"""Keep an enemy's environmental injury pending while its paid defense resolves."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint
from services.combat_damage_service import normalize_damage_type
from services.combat_death_save_service import turn_token
from services.combat_enemy_damage_service import enemy_target_state, finish_enemy_injury_result
from services.combat_hazard_service import (
    apply_hazard_damage_to_enemy, preview_hazard_damage, resolve_hazard_entity_save,
)
from services.combat_reaction_service import ABSORB_ELEMENTS_DAMAGE_TYPES
from services.combat_turn_state_service import get_turn_state, save_turn_state


KIND = 'enemy_hazard_absorb'
_MISMATCH = '原敌方环境伤害、防御或父命令已改变，请刷新。'


def _marker(window):
    root = window.stack[0]
    return {'counterspell_id': window.pending_spell_id,
        'fingerprint': combat_command_fingerprint({'combat_id': window.combat_id,
            'turn_token': window.turn_token, 'caster_id': window.caster_id,
            'checkpoint': window.pending_snapshot, 'continuation': window.cast_state['continuation'],
            'payment': window.cast_state['payment'], 'spell': {
                'id': root.id, 'caster_id': root.caster_id, 'side': root.side,
                'name': root.spell_name, 'level': root.spell_level,
            }})}


def parent_matches(combat, window):
    from services.enemy_hazard_parent_service import parent_matches as original_parent_matches

    marker = get_turn_state(combat, window.caster_id).get('pending_defense_cast')
    position = (combat.entity_positions or {}).get(window.caster_id)
    return (marker == _marker(window)
        and (position is None or position == window.pending_snapshot['hazard']['position'])
        and (window.cast_state.get('opening') is True or original_parent_matches(combat, window)))


async def require_origin_receipt(db, session, combat, window):
    from services.enemy_hazard_parent_service import require_origin_receipt as require_parent_receipt
    from services.enemy_shield_counterspell_service import _enemy
    from services.instant_counterspell_service import matches

    enemy = _enemy(session, window.caster_id)
    if (window.cast_state.get('opening') or not matches(session, combat, window)
            or (enemy is not None and present_in_scene(enemy, session) and int(enemy.get('hp_current') or 0) > 0
                and window.caster_id not in (combat.entity_positions or {}))):
        raise HTTPException(409, _MISMATCH)
    await require_parent_receipt(db, session, combat, window)


async def counter_prompt(db, session, combat, window):
    from services.instant_counterspell_service import project, prompt

    actor = await db.get(Character, window.reactor_id)
    if actor is None:
        raise HTTPException(409, '原反制角色已缺失，请刷新。')
    return await project(db, session, combat, actor, prompt(window, actor))


async def _apply_enemy_hazard(db, session, combat, enemy, hazard, saving_throw):
    result = apply_hazard_damage_to_enemy(enemy, hazard, saving_throw=saving_throw)
    enemies = list((session.game_state or {}).get('enemies') or [])
    return await finish_enemy_injury_result(db, session, enemies, result, combat=combat)


async def begin_enemy_hazard(db, *, session, combat, enemy, hazard, continuation):
    """Pay any automatic defense after rolling the original environmental save."""
    from services.enemy_absorb_elements_service import enemy_absorb_payment_choice, pay_enemy_absorb
    from services.instant_counterspell_service import advance, save
    from services.spell_component_service import session_component_others

    saving_throw = resolve_hazard_entity_save(enemy, hazard, is_enemy=True)
    # An automatic Indomitable use belongs to the initial contact, even if HP awaits Counterspell.
    if hasattr(session, '_sa_instance_state'):
        flag_modified(session, 'game_state')
    component = preview_hazard_damage(enemy, hazard, saving_throw)['component']
    if normalize_damage_type(component['damage_type']) not in ABSORB_ELEMENTS_DAMAGE_TYPES or component['damage'] <= 0:
        return await _apply_enemy_hazard(db, session, combat, enemy, hazard, saving_throw), None

    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy, [component], component_others=others)
    if choice is None:
        return await _apply_enemy_hazard(db, session, combat, enemy, hazard, saving_throw), None

    caster_id, spell_id = str(enemy['id']), str(uuid4())
    if get_turn_state(combat, caster_id).get('pending_defense_cast'):
        raise HTTPException(409, '已有施放中的防御法术，请先完成原反制链。')
    payment = pay_enemy_absorb(session, combat, enemy, choice, component_others=others)
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=spell_id,
        pending_snapshot={'hazard': deepcopy(hazard), 'saving_throw': deepcopy(saving_throw),
            'movement_owner_id': continuation.get('movement_owner_id')},
        cast_state={'parent_kind': KIND, 'continuation': deepcopy(continuation), 'opening': True,
            'actor_name': enemy.get('name') or 'Enemy', 'payment': payment},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy',
            spell_name='吸收元素', spell_level=payment['slot_level'])])
    state = get_turn_state(combat, caster_id)
    state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, caster_id, state)
    save(session, window)
    await advance(db, session, combat, window)
    public = await counter_prompt(db, session, combat, window) if window.reactor_id else None
    window.cast_state.pop('opening')
    if window.reactor_id:
        save(session, window)
        return None, public
    return await _finish_enemy_hazard(db, session, combat, window), None


async def _finish_enemy_hazard(db, session, combat, window):
    from services.enemy_absorb_elements_service import apply_enemy_absorb
    from services.enemy_shield_counterspell_service import _clear_defense, _enemy
    from services.instant_counterspell_service import record_resolution, save

    checkpoint, cast = window.pending_snapshot, window.cast_state
    hazard, saving_throw = deepcopy(checkpoint['hazard']), deepcopy(checkpoint['saving_throw'])
    enemy = _enemy(session, window.caster_id)
    position = (combat.entity_positions or {}).get(window.caster_id)
    closing = cast.get('closing_combat')
    if (closing or enemy is None or int(enemy.get('hp_current') or 0) <= 0
            or not present_in_scene(enemy, session) or position != hazard['position']):
        window.outcome = 'cancelled'
    save(session, window, remove=True)
    _clear_defense(combat, window)
    record_resolution(db, session, window)

    payment = cast['payment']
    effect = {**payment, 'type': 'absorb_elements', 'caster_id': window.caster_id, 'reaction_spent': True,
        'outcome': window.outcome, 'counterspelled': window.outcome == 'countered',
        'cancelled': window.outcome == 'cancelled', 'counterspell_events': deepcopy(window.events)}
    if window.outcome == 'resolved':
        effect.update(apply_enemy_absorb(session, combat, enemy, payment))
        enemy = _enemy(session, window.caster_id)
    if window.outcome == 'cancelled':
        hp = (enemy or {}).get('hp_current')
        result = {**hazard, 'target_id': window.caster_id, 'target_name': cast['actor_name'], 'target_type': 'enemy',
            'applied': False, 'cancelled': True, 'cancellation_reason': 'combat_ended' if closing else 'participant_absent',
            'hp_before': hp, 'hp_after': hp, 'damage': 0, 'final_damage': 0, 'saving_throw': saving_throw,
            'save_success': saving_throw.get('success') if saving_throw else None,
            'target_state': enemy_target_state(enemy) if enemy else None}
    else:
        result = await _apply_enemy_hazard(db, session, combat, enemy, hazard, saving_throw)
    result['absorb_elements'] = effect
    return result


async def continue_cast(db, session, combat, window):
    from services.enemy_hazard_parent_service import resume_enemy_hazard

    if window.reactor_id:
        response = await resume_enemy_hazard(db, session=session, combat=combat, window=window,
            result=None, prompt=await counter_prompt(db, session, combat, window))
    else:
        result = await _finish_enemy_hazard(db, session, combat, window)
        response = await resume_enemy_hazard(db, session=session, combat=combat, window=window,
            result=result, prompt=None)
    return response, CombatUpdate(**response)
