"""Resume Confusion's compulsory attack after its hit and damage defenses."""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_attack_service import resolve_rolled_attack_damage
from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from services.combat_confusion_service import (
    build_confusion_attack_log, confusion_damage_components, roll_confusion_damage, settle_confusion_attack,
)
from services.combat_incoming_attack_service import capture_incoming_hit, incoming_damage_source, offer_incoming_reaction
from services.combat_move_continuation_service import public_move_state
from services.combat_reaction_command_service import project_pending_reactions, reaction_command_payload, require_reaction_trigger
from services.combat_reaction_service import apply_absorb_elements_state, apply_paid_shield, calculate_shield_prevention
from services.combat_turn_start_effect_service import save_turn_start_effects, turn_start_effects
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.concentration_identity_service import public_class_resources
from services.instant_counterspell_service import advance, matches, project, prompt, record_resolution, save, windows
from services.state_revision_service import (
    COMBAT_BATCH_KEY, atomic_combat_batch, combat_revision_after_commit, commit_revisioned,
)

KIND = 'confusion_hit'


def confusion_hit_frame(combat, actor_id, target, actor_name, attack_result, after):
    positions = combat.entity_positions or {}
    return {
        'actor_id': actor_id, 'actor_name': actor_name, 'target': target, 'after': after,
        'actor_pos': positions.get(actor_id), 'target_pos': positions.get(target['id']),
        'attack_roll': deepcopy(attack_result.attack_roll), 'damage_profile': list(attack_result.damage_profile),
    }


def _save_frame(combat, frame, reaction_id):
    save_turn_start_effects(combat, confusion_hit={**frame, 'reaction_id': reaction_id})
    return turn_start_effects(combat)[KIND]


def _apply_enemy_shield(session, combat, defender, roll, effect):
    from services.enemy_shield_service import apply_enemy_shield

    apply_enemy_shield(session, combat, defender, effect['slot_level'])
    roll.update(target_ac=roll['target_ac'] + 5, hit=False, is_crit=False, forced_crit=None)
    effect.update(hit_blocked=True, new_ac=roll['target_ac'])


def _close_window(db, session, combat, window):
    save(session, window, remove=True)
    record_resolution(db, session, window)
    state = get_turn_state(combat, window.caster_id)
    if (state.get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id:
        state.pop('pending_defense_cast')
        save_turn_state(combat, window.caster_id, state)


async def _stage_enemy_defense(db, session, combat, defender, frame, *, kind, payment):
    from services.combat_death_save_service import turn_token

    target = frame['target']
    identity = str(uuid4())
    saved = _save_frame(combat, frame, identity)
    window = InstantCounterWindow(engine='spell_defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=target['id'], pending_spell_id=identity, pending_snapshot={'pending_reaction_id': identity},
        cast_state={'parent_kind': KIND, 'parent_frame': saved, 'actor_name': target['name'],
            'payment': payment, 'automatic_enemy': True, 'kind': kind},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=target['id'], side='enemy',
            spell_name='护盾术' if kind == 'shield' else '吸收元素', spell_level=payment['slot_level'])])
    state = get_turn_state(combat, target['id'])
    state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, target['id'], state)
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        return await _counter_prompt(db, session, combat, window)
    _close_window(db, session, combat, window)
    save_turn_start_effects(combat, confusion_hit=None)
    if window.outcome == 'resolved':
        if kind == 'shield':
            _apply_enemy_shield(session, combat, defender, frame['attack_roll'], payment)
        else:
            from services.enemy_absorb_elements_service import apply_enemy_absorb

            apply_enemy_absorb(session, combat, defender, payment)
    return None


async def offer_confusion_shield(db, session, combat, frame):
    defender = await incoming_damage_source(db, session, frame['target']['id'])
    if defender is None or not present_in_scene(defender, session):
        return None
    roll = frame['attack_roll']
    if isinstance(defender, dict):
        from services.enemy_shield_service import enemy_shield_payment_choice, pay_enemy_shield
        from services.spell_component_service import session_component_others

        others = await session_component_others(db, session)
        choice = enemy_shield_payment_choice(session, combat, defender, roll, component_others=others)
        if choice is None:
            return None
        payment = pay_enemy_shield(session, combat, defender, choice, component_others=others)
        return await _stage_enemy_defense(db, session, combat, defender, frame, kind='shield', payment=payment)

    pending = capture_incoming_hit(defender, attacker_id=frame['actor_id'], attacker_name=frame['actor_name'],
        attack_roll=roll, damage=0, damage_type=frame['damage_profile'][0].get('damage_type'), is_ranged=False)
    pending['resolution_stage'] = 'before_hit_confirmation'
    reaction = await offer_incoming_reaction(db, session, combat, defender, pending)
    if reaction:
        _save_frame(combat, frame, reaction['pending_reaction_id'])
    return reaction


async def offer_confusion_absorb(db, session, combat, frame, roll, rolled_damage):
    from services.combat_damage_service import normalize_damage_type
    from services.combat_reaction_service import ABSORB_ELEMENTS_DAMAGE_TYPES

    components = confusion_damage_components(rolled_damage)
    if not any(part['damage'] > 0 and normalize_damage_type(part['damage_type']) in ABSORB_ELEMENTS_DAMAGE_TYPES
            for part in components):
        return None
    defender = await incoming_damage_source(db, session, frame['target']['id'])
    if defender is None or not present_in_scene(defender, session):
        return None
    frame = {**frame, 'attack_roll': roll, 'rolled_damage': rolled_damage}
    if isinstance(defender, dict):
        from services.enemy_absorb_elements_service import enemy_absorb_payment_choice, pay_enemy_absorb
        from services.spell_component_service import session_component_others

        others = await session_component_others(db, session)
        choice = enemy_absorb_payment_choice(session, combat, defender, components, component_others=others)
        if choice is None:
            return None
        payment = pay_enemy_absorb(session, combat, defender, choice, component_others=others)
        return await _stage_enemy_defense(db, session, combat, defender, frame,
            kind='absorb_elements', payment=payment)

    pending = capture_incoming_hit(defender, attacker_id=frame['actor_id'], attacker_name=frame['actor_name'],
        attack_roll=roll, damage=sum(part['damage'] for part in components),
        damage_type=components[0]['damage_type'], is_ranged=False, damage_components=components)
    pending['confusion_damage'] = True
    reaction = await offer_incoming_reaction(db, session, combat, defender, pending)
    if reaction:
        _save_frame(combat, frame, reaction['pending_reaction_id'])
    return reaction


async def _counter_prompt(db, session, combat, window):
    actor = await db.get(Character, window.reactor_id)
    flag = ('confusion_absorb_counterspell' if window.cast_state.get('kind') == 'absorb_elements'
        else 'confusion_shield_counterspell')
    return {**await project(db, session, combat, actor, prompt(window, actor)), flag: True}


async def current_confusion_prompt(db, session, combat, frame):
    defender_id = frame['target']['id']
    state = get_turn_state(combat, defender_id)
    if (state.get('pending_attack_reaction') or {}).get('pending_reaction_id') == frame['reaction_id']:
        projected = await project_pending_reactions(db, combat)
        return {'combat_id': str(combat.id), **projected[defender_id]['pending_attack_reaction']}
    counter = windows(session).get((state.get('pending_defense_cast') or {}).get('counterspell_id'))
    if counter and counter.reactor_id and parent_matches(combat, counter):
        return await _counter_prompt(db, session, combat, counter)
    raise HTTPException(409, '混乱术攻击等待已改变，请刷新。')


def parent_matches(combat, window):
    saved = turn_start_effects(combat).get(KIND)
    return bool(saved and saved == window.cast_state['parent_frame']
        and saved['reaction_id'] == window.pending_snapshot.get('pending_reaction_id')
        and saved['target']['id'] == window.caster_id)


def _require_turn_receipt(session, combat, frame, wait_id):
    origin = frame['after']['origin']
    receipt = combat_receipt(session, origin['key'])
    hazard = ((receipt.response or {}).get('turn_start_hazard') or {}) if receipt else {}
    if (not receipt or receipt.combat_id != str(combat.id) or receipt.actor_character_id != origin['actor_id']
            or hazard.get('target_id') != frame['actor_id'] or hazard.get('pending_reaction_id') != wait_id):
        raise HTTPException(409, '混乱术攻击所属回合回执已经改变，请刷新。')
    replay_combat_response(receipt, origin['payload'])


async def require_counter_receipts(db, session, combat, window, *, paying):
    from services.weapon_shield_counterspell_service import require_origin_receipt

    if not window.cast_state.get('automatic_enemy'):
        require_origin_receipt(session, combat, window, kind=window.cast_state.get('kind', 'shield'))
    frame = window.cast_state['parent_frame']
    _require_turn_receipt(session, combat, frame, window.pending_spell_id)
    if paying:
        defender = await incoming_damage_source(db, session, window.caster_id)
        _, present = await _participants(db, session, combat, frame, defender)
        if not present or not parent_matches(combat, window):
            raise HTTPException(409, '原攻击参与者已离场，可以放弃本次反制。')


async def _participants(db, session, combat, frame, defender):
    from services.combat_core_spell_service import sight_blocked
    from services.dnd_rules import get_life_state

    attacker = await incoming_damage_source(db, session, frame['actor_id'])
    positions = combat.entity_positions or {}
    if frame['target']['is_enemy']:
        defender_available = (isinstance(defender, dict) and str(defender.get('id')) == frame['target']['id']
            and int(defender.get('hp_current') or 0) > 0)
    else:
        defender_available = (isinstance(defender, Character) and str(defender.session_id) == str(session.id)
            and get_life_state(defender) != 'dead')
    present = (
        attacker is not None and defender_available
        and present_in_scene(attacker, session) and present_in_scene(defender, session)
        and positions.get(frame['actor_id']) == frame['actor_pos']
        and positions.get(frame['target']['id']) == frame['target_pos']
        and not sight_blocked(combat.grid_data or {}, frame['actor_pos'], frame['target_pos'])
    )
    return attacker, present


def _waiting_response(db, session, combat, frame, reaction, effect, *, wait_id, narration):
    from services.combat_banishment_return_hazard_service import return_hazard_results
    from services.combat_turn_start_hazard_service import _ordinary_wait, _refresh_origin_receipts, turn_start_wait_fields

    hazard, _ = _ordinary_wait(combat, frame['actor_id'], reaction, return_hazard_results(combat))
    response = {**turn_start_wait_fields(reaction), 'action': 'reaction_prompt',
        'actor_id': frame['actor_id'], 'actor_name': frame['actor_name'],
        'target_id': frame['target']['id'], 'target_name': frame['target']['name'],
        'reaction_effect': effect, 'target_state': {}, 'turn_start_hazard': hazard, 'combat_over': False,
        'confusion_turn': get_turn_state(combat, frame['actor_id']).get('confusion_turn'),
        'combat_revision': combat_revision_after_commit(db, session), 'narration': narration}
    _refresh_origin_receipts(session, wait_id, response, combat_id=str(combat.id))
    return response


async def _finish(db, session, combat, frame, defender, pending, effect, *,
        wait_id, defense_kind=None, payment=None, closing=False):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    from services.combat_temporary_hp_service import build_character_target_state
    from services.combat_turn_start_hazard_service import (
        _finish_windows, _refresh_origin_receipts, begin_turn_start_hazard, turn_start_hazard_narration,
        turn_start_wait_fields,
    )

    actor_id = frame['actor_id']
    after = frame['after']
    attacker, present = await _participants(db, session, combat, frame, defender)
    roll = deepcopy(frame['attack_roll'])
    if closing or not present:
        effect['cancelled'] = True
        roll.update(hit=False, is_crit=False)
    elif defense_kind == 'shield':
        if isinstance(defender, dict):
            _apply_enemy_shield(session, combat, defender, roll, effect)
        else:
            apply_paid_shield(defender, combat, effect['slot_level'])
            effect.update(calculate_shield_prevention(pending))
            bonus = 0 if 'shield_spell' in pending.get('target_conditions_before_damage', []) else 5
            roll['target_ac'] += bonus
            if effect['blocked_attacks']:
                roll.update(hit=False, is_crit=False)
                effect['hit_blocked'] = True
    elif defense_kind == 'absorb_elements':
        if isinstance(defender, dict):
            from services.enemy_absorb_elements_service import apply_enemy_absorb

            effect.update(apply_enemy_absorb(session, combat, defender, payment))
        else:
            absorption = payment['absorption']
            effect.update(absorption, **apply_absorb_elements_state(defender, absorption['damage_type'],
                payment['slot_level'], combat=combat))

    stored = frame.get('rolled_damage')
    rolled_damage = stored
    if roll['hit'] and not stored:
        attack_result = resolve_rolled_attack_damage(*frame['damage_profile'], roll)
        rolled_damage = roll_confusion_damage(attacker, combat, attack_result)
        reaction = await offer_confusion_absorb(db, session, combat, frame, roll, rolled_damage)
        if reaction:
            return _waiting_response(db, session, combat, frame, reaction, effect,
                wait_id=wait_id, narration='混乱术攻击已命中，等待吸收元素选择后结算伤害。')

    enemies = list((session.game_state or {}).get('enemies') or [])
    attack = await settle_confusion_attack(db, session=session, combat=combat, entity_id=actor_id,
        actor=attacker, actor_name=frame['actor_name'], target=frame['target'], enemies=enemies,
        confusion_turn=get_turn_state(combat, actor_id)['confusion_turn'],
        attack_roll=roll, rolled_damage=rolled_damage)
    narration = build_confusion_attack_log(frame['actor_name'], attack)
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=narration, dice_result={'confusion_attack': attack}))
    save_turn_start_effects(combat, confusion_complete=True, confusion_hit=None)

    ai_finish = None
    if closing:
        hazard, next_prompt, hazard_log = None, None, ''
    elif after.get('ai_confusion_fallback'):
        from api.combat.ai_turn import finish_ai_confusion_turn

        ai_finish = await finish_ai_confusion_turn(db, session, combat, attacker,
            get_turn_state(combat, actor_id)['confusion_turn'])
        hazard, next_prompt = ai_finish.get('turn_start_hazard'), ai_finish.get('reaction_prompt')
        hazard_log = ai_finish.get('turn_start_hazard_log') or ''
    else:
        hazard, next_prompt = await begin_turn_start_hazard(
            db, session=session, combat=combat, entity_id=actor_id, after=after)
        hazard_log = '' if next_prompt else turn_start_hazard_narration(hazard)
        if hazard_log:
            db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                content=hazard_log, dice_result={'hazard': hazard}))

    over, outcome = closing, None
    windows_result = {key: (ai_finish or {}).get(key) for key in ('lair_action_prompt', 'legendary_action_prompt')}
    if not closing and not next_prompt:
        from services.encounter_objectives import automatic_objective

        if ai_finish is None or automatic_objective(combat):
            over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
                enemies=list((session.game_state or {}).get('enemies') or []),
                check_combat_over=CombatService().check_combat_over)
        if over:
            windows_result = dict.fromkeys(windows_result)
        elif ai_finish is None:
            windows_result = await _finish_windows(db, session, combat, after)
    if isinstance(defender, dict):
        target_state = attack['target_state'] or {'target_id': frame['target']['id'],
            'target_name': frame['target']['name'], 'hp_current': attack['target_new_hp'],
            'conditions': defender.get('conditions') or []}
    else:
        target_state = build_character_target_state(defender) if defender and str(defender.session_id) == str(session.id) else {}
    response = {**turn_start_wait_fields(next_prompt), **windows_result, 'action': 'reaction',
        'actor_id': actor_id, 'actor_name': frame['actor_name'], 'target_id': frame['target']['id'],
        'target_name': frame['target']['name'], 'damage': attack['damage'], 'hit': attack['hit'],
        'dice_result': {'attack': roll, 'damage': attack['damage_roll']},
        'target_state': target_state, 'target_new_hp': target_state.get('hp_current'), 'reaction_effect': effect,
        'narration': narration, 'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'confusion_turn': get_turn_state(combat, actor_id)['confusion_turn'], 'turn_start_hazard': hazard,
        'turn_start_hazard_log': hazard_log, 'combat_over': over, 'outcome': outcome,
        'entity_positions': deepcopy(combat.entity_positions or {}),
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if over else await _build_combat_snapshot(db, session, combat, viewer_character_id=set())}
    if ai_finish is not None:
        response.update(confusion_end_save=ai_finish['confusion_end_save'],
            condition_end_saves=ai_finish['condition_end_saves'])
    _refresh_origin_receipts(session, wait_id, response, combat_id=str(combat.id),
        extra_fields=('damage', 'hit', 'dice_result', 'target_new_hp') if stored else ())
    if ai_finish is not None:
        from services.combat_death_save_service import turn_token

        origin = after['origin']
        receipt = combat_receipt(session, origin['key'])
        updated = {**receipt.response, **{key: response[key] for key in (
            'next_turn_index', 'round_number', 'confusion_end_save', 'condition_end_saves')},
            'ai_counter_complete': over or turn_token(combat) != origin['payload']['expected_turn_token']}
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
            actor_id=origin['actor_id'], payload=origin['payload'], response=updated)
    return response


def _remember_defense(session, combat, defender, defender_id, response, *, reaction_id, key, payload):
    owned = defender is not None and str(defender.session_id) == str(session.id)
    response.update(reaction_type=payload['reaction_type'], pending_reaction_id=reaction_id,
        reaction_resolved=not response.get('pending_counterspell'),
        remaining_slots=dict(defender.spell_slots or {}) if owned else {},
        class_resources=public_class_resources(defender) if owned else {},
        turn_state=public_move_state(get_turn_state(combat, defender_id)), _turn_state_owner_id=defender_id)
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=defender_id,
        payload=payload, response=response)
    return response, CombatUpdate(**response)


async def continue_cast(db, session, combat, window):
    context = window.cast_state
    frame = context['parent_frame']
    automatic = bool(context.get('automatic_enemy'))
    defender = await incoming_damage_source(db, session, window.caster_id)
    origin = context.get('origin')
    kind = context.get('kind', 'shield')
    payment = context['payment']
    effect = {**{key: value for key, value in payment.items() if key != 'absorption'}, 'hit_blocked': False}
    closing = bool(context.get('closing_combat'))
    owns_parent = parent_matches(combat, window)
    if window.reactor_id:
        reaction = await _counter_prompt(db, session, combat, window)
        origin_row = combat_receipt(session, frame['after']['origin']['key'])
        previous_wait = origin_row.response['turn_start_hazard']['pending_reaction_id']
        spell_name = '护盾术' if kind == 'shield' else '吸收元素'
        response = _waiting_response(db, session, combat, frame, reaction, effect, wait_id=previous_wait,
            narration=f'{spell_name}已付款，等待反制。原混乱术攻击保留同一次检定。')
    else:
        _, present = await _participants(db, session, combat, frame, defender)
        valid = owns_parent and present and matches(session, combat, window) and not closing
        if not valid:
            window.outcome = 'cancelled'
        _close_window(db, session, combat, window)
        effect.update(counterspelled=window.outcome == 'countered', cancelled=window.outcome == 'cancelled',
            counterspell_events=deepcopy(window.events))
        if owns_parent:
            wait_id = (window.pending_spell_id if automatic or combat_receipt(session, origin['receipt_key'])
                else frame['reaction_id'])
            response = await _finish(db, session, combat, frame, defender, window.pending_snapshot, effect,
                wait_id=wait_id, defense_kind=kind if window.outcome == 'resolved' else None,
                payment=payment, closing=closing)
        else:
            response = {'action': 'reaction', 'actor_id': frame['actor_id'], 'actor_name': frame['actor_name'],
                'reaction_effect': effect, 'combat_over': closing,
                'narration': '原混乱术攻击已经改变，本次反应结束。'}
    if automatic:
        return response, CombatUpdate(**response)
    return _remember_defense(session, combat, defender, window.caster_id, response,
        reaction_id=frame['reaction_id'], key=origin['receipt_key'], payload=origin['payload'])


async def resolve_confusion_defense(db, session, combat, defender, req):
    from api.combat._shared import _broadcast_combat
    from services.database_savepoint_service import transactional_savepoint
    from services.spell_defense_counterspell_service import stage_parent

    frame = turn_start_effects(combat).get(KIND) or {}
    state = get_turn_state(combat, defender.id)
    incoming, _ = require_reaction_trigger(combat, defender.id, req, state)
    stored = frame.get('rolled_damage')
    kind = 'absorb_elements' if stored else 'shield'
    stage = 'before_damage' if stored else 'before_hit_confirmation'
    if (frame.get('reaction_id') != req.pending_reaction_id or frame['target']['id'] != str(defender.id)
            or req.reaction_type not in {kind, 'decline'} or req.pending_spell_id
            or incoming.get('resolution_stage') != stage):
        raise HTTPException(409, '混乱术攻击等待已改变，请刷新。')
    if stored and ((incoming.get('events') or [{}])[0].get('damage_components') != confusion_damage_components(stored)
            or incoming.get('attacker_id') != frame['actor_id']):
        raise HTTPException(409, '原混乱术伤害已改变，请刷新。')
    _require_turn_receipt(session, combat, frame, frame['reaction_id'])
    batch = nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db)
    with batch:
        async with transactional_savepoint(db):
            if req.reaction_type == kind:
                projected = await project_pending_reactions(db, combat)
                options = projected.get(str(defender.id), {}).get('pending_attack_reaction', {}).get('options') or []
                if not any(option['type'] == kind for option in options):
                    raise HTTPException(409, '原防御反应已不可用，可以放弃。')
                _, present = await _participants(db, session, combat, frame, defender)
                if not present:
                    raise HTTPException(409, '原攻击参与者已离场，可以放弃本次反应。')
                response, event = await stage_parent(db, session, combat, defender, req, incoming,
                    parent_context={'parent_kind': KIND, 'parent_id': frame['actor_id'], 'parent_frame': frame})
            else:
                state.pop('pending_attack_reaction')
                save_turn_state(combat, defender.id, state)
                response = await _finish(db, session, combat, frame, defender, incoming, {'hit_blocked': False},
                    wait_id=frame['reaction_id'])
                response, event = _remember_defense(session, combat, defender, str(defender.id), response,
                    reaction_id=frame['reaction_id'], key=f"reaction:{frame['reaction_id']}",
                    payload=reaction_command_payload(req))
    await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    await _broadcast_combat(session, None if response.get('combat_over') else combat, event, db)
    return response
