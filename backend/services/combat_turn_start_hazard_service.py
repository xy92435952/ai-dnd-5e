"""Finish a saved start-of-turn hazard without advancing or resetting the turn again."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.combat_hazard_decision_service import hazard_with_choice, hazard_choice_response, hazard_wait_identity
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_turn_start_effect_service import (
    resolve_turn_start_confusion, turn_start_effects, save_turn_start_effects,
)

FEATHER_EXPIRATION = 'feather_fall_expiration'
FEATHER_RESULTS = 'feather_fall_expiration_results'


def turn_start_wait_fields(prompt):
    from services.combat_hazard_control_save_service import is_hazard_control_prompt
    control_wait = is_hazard_control_prompt(prompt)
    counter = bool(prompt and (prompt.get('hazard_absorb_counterspell') or prompt.get('enemy_hazard_absorb_counterspell')
        or prompt.get('return_feather_fall_counterspell') or prompt.get('confusion_shield_counterspell')
        or prompt.get('confusion_absorb_counterspell') or prompt.get('confusion_ready_defense_counterspell')
        or prompt.get('reaction_move_feather_fall_counterspell')))
    waiting_damage = counter or bool(prompt and (prompt.get('trigger') in {'hazard_absorb', 'fall_damage'}
        or prompt.get('resolution_stage') in {'before_hit_confirmation', 'before_damage'}))
    return {'pending_save': control_wait or (bool(prompt) and prompt.get('trigger') in {
        'failed_saving_throw', 'spell_save', 'reaction_saving_throw', 'maneuver_saving_throw'}),
        'pending_damage': waiting_damage, 'pending_defense': waiting_damage,
        'awaiting_attack': (prompt or {}).get('resolution_stage') in {
            'before_attack', 'before_ready_action', 'before_attack_effect'},
        'reaction_prompt': prompt, 'player_can_react': bool(prompt), 'pending_movement': False,
        **({'pending_after_damage': True} if control_wait else {}),
        **({'pending_counterspell': True} if counter else {})}


async def _begin_return_consequences(db, *, session, combat, owner_id, after):
    from services.combat_banishment_return_hazard_service import begin_return_hazards, _events, _current_turn, event_turn
    from services.combat_banishment_return_ready_service import begin_return_ready
    while True:
        prompt = await begin_return_hazards(db, session=session, combat=combat, owner_id=owner_id, after=after)
        if prompt:
            return prompt
        prompt = await begin_return_ready(db, session=session, combat=combat, owner_id=owner_id, after=after)
        if prompt:
            return prompt
        if not any(event_turn(event) == _current_turn(combat) and event['status'] != 'complete' for event in _events(combat)):
            return None


def _return_wait(combat, prompt):
    from services.combat_banishment_return_hazard_service import return_hazard_results
    from services.combat_banishment_return_ready_service import return_ready_results
    result = {'trigger': 'banishment_returns', 'return_hazards': return_hazard_results(combat),
        'ready_action_results': return_ready_results(combat),
        **{key: value for key, value in turn_start_wait_fields(prompt).items()
            if key in {'pending_save', 'pending_damage', 'pending_defense', 'pending_counterspell', 'pending_after_damage'}},
        'target_id': prompt.get('hazard_target_id') or prompt['reactor_character_id'],
        'pending_reaction_id': hazard_wait_identity(prompt)}
    return _with_expirations(combat, result), prompt


def _ordinary_wait(combat, entity_id, prompt, returned):
    wait = turn_start_wait_fields(prompt)
    result = {'trigger': 'turn_start', 'target_id': entity_id, 'pending_reaction_id': hazard_wait_identity(prompt),
        **{key: wait[key] for key in ('pending_save', 'pending_after_damage', 'pending_damage',
            'pending_defense', 'pending_counterspell') if key in wait}}
    if returned:
        result['return_hazards'] = returned
    return _with_expirations(combat, result), prompt


def _with_expirations(combat, result):
    expired = turn_start_effects(combat).get(FEATHER_RESULTS, [])
    return {**(result or {'trigger': FEATHER_EXPIRATION}), FEATHER_RESULTS: expired} if expired else result


def _expiration_wait(results, prompt):
    wait = turn_start_wait_fields(prompt)
    return {'trigger': FEATHER_EXPIRATION, FEATHER_RESULTS: results,
        **{key: wait[key] for key in ('pending_save', 'pending_damage', 'pending_defense', 'pending_after_damage')
            if key in wait},
        'target_id': prompt['reactor_character_id'], 'pending_reaction_id': hazard_wait_identity(prompt)}, prompt


def turn_start_hazard_narration(result):
    # Completed expired falls each have their own durable log and original dice.
    if (result or {}).get('trigger') == FEATHER_EXPIRATION or (result or {}).get('confusion_contact'):
        return ''
    return hazard_result_to_log_text(result)


def has_feather_expiration(result):
    hazard = result.get('turn_start_hazard') or {}
    return bool(hazard.get(FEATHER_RESULTS)) or hazard.get('trigger') == FEATHER_EXPIRATION


async def begin_turn_start_hazard(db, *, session, combat, entity_id, after):
    from services.combat_absorb_elements_service import advance_enemy_absorb_elements
    from services.combat_banishment_return_hazard_service import return_hazard_results
    from services.combat_feather_fall_expiration_service import begin_battle_feather_expirations
    from services.enemy_shield_service import expire_enemy_shield_at_turn_start
    legacy_confusion = after.get('finish_confusion_ai')
    if not legacy_confusion:
        expire_enemy_shield_at_turn_start(session, combat, entity_id)
        advance_enemy_absorb_elements(session, combat, entity_id, phase='start')
        if FEATHER_RESULTS not in turn_start_effects(combat):
            expired, fall_prompt = await begin_battle_feather_expirations(
                db, session=session, combat=combat, entity_id=entity_id, after=after)
            if fall_prompt:
                return _expiration_wait(expired, fall_prompt)
            if expired:
                save_turn_start_effects(combat, **{FEATHER_RESULTS: expired})
    prompt = await _begin_return_consequences(db, session=session, combat=combat, owner_id=entity_id, after=after)
    if prompt:
        return _return_wait(combat, prompt)
    from services.combat_confusion_contact_service import CONTACT

    while True:
        confusion_prompt = await resolve_turn_start_confusion(db, session=session, combat=combat,
            entity_id=entity_id, after=after)
        if confusion_prompt:
            return _ordinary_wait(combat, entity_id, confusion_prompt, return_hazard_results(combat))
        # An attack or an entered hazard can break concentration and return creatures.
        prompt = await _begin_return_consequences(db, session=session, combat=combat, owner_id=entity_id, after=after)
        if prompt:
            return _return_wait(combat, prompt)
        if not turn_start_effects(combat).get(CONTACT):
            break
    returned = return_hazard_results(combat)
    saved = turn_start_effects(combat)
    # The same return/start boundary is one contact with this ordinary grid hazard.
    # This does not define the timing rules of unrelated spell areas.
    if not legacy_confusion and not saved.get('ordinary_hazard_complete'):
        same_contact = any(result.get('applied') and result.get('trigger') != 'fall_damage'
            and result.get('target_id') == entity_id
            and result.get('position') == (combat.entity_positions or {}).get(entity_id) for result in returned)
        if saved.get('ordinary_hazard_wait'):
            from services.enemy_hazard_absorb_service import counter_prompt, require_origin_receipt
            from services.instant_counterspell_service import windows
            window = windows(session).get(saved['ordinary_hazard_wait'])
            if (window is None or not window.reactor_id or window.outcome is not None
                    or window.cast_state.get('parent_kind') != 'enemy_hazard_absorb'):
                raise HTTPException(409, '回合开始危险的原反制已经改变，请刷新。')
            await require_origin_receipt(db, session, combat, window)
            prompt = await counter_prompt(db, session, combat, window)
        else:
            result, prompt = (None, None) if same_contact else await hazard_with_choice(
                db, session=session, combat=combat, entity_id=entity_id,
                position=(combat.entity_positions or {}).get(entity_id),
                continuation={'source': 'turn_start', 'after': deepcopy(after)})
        if prompt:
            if prompt.get('enemy_hazard_absorb_counterspell'):
                save_turn_start_effects(combat, ordinary_hazard_wait=hazard_wait_identity(prompt))
            return _ordinary_wait(combat, entity_id, prompt, returned)
        save_turn_start_effects(combat, ordinary_hazard_complete=True, ordinary_hazard=result)
    else:
        result = saved.get('ordinary_hazard')
    # Ordinary contact concentration loss can also return another participant.
    prompt = await _begin_return_consequences(db, session=session, combat=combat, owner_id=entity_id, after=after)
    if prompt:
        return _return_wait(combat, prompt)
    returned = return_hazard_results(combat)
    if returned:
        result = {**(result or {'trigger': 'banishment_returns'}), 'return_hazards': returned}
    from services.combat_banishment_return_ready_service import return_ready_results
    readies = return_ready_results(combat)
    if readies:
        result = {**(result or {'trigger': 'banishment_returns'}), 'ready_action_results': readies}
    return _with_expirations(combat, result), prompt


def enemy_hazard_parent_matches(combat, window):
    from services.combat_banishment_return_hazard_service import _current_turn, enemy_hazard_return_matches

    continuation = window.cast_state['continuation']
    if continuation.get('return_event_id'):
        return enemy_hazard_return_matches(combat, window)
    if 'confusion_step' in continuation:
        from services.combat_confusion_contact_service import confusion_contact_matches

        return confusion_contact_matches(combat, window.caster_id, continuation, window.pending_spell_id)
    saved = turn_start_effects(combat)
    return (_current_turn(combat)['actor_id'] == window.caster_id
        and saved.get('ordinary_hazard_wait') == window.pending_spell_id
        and not saved.get('ordinary_hazard_complete'))


def require_enemy_hazard_origin(session, combat, window):
    from services.combat_command_service import combat_receipt, replay_combat_response

    origin = window.cast_state['continuation']['after'].get('origin') or {}
    receipt = combat_receipt(session, origin['key']) if origin.get('key') else None
    response = receipt.response if receipt else None
    hazard = (response or {}).get('turn_start_hazard') or {}
    prompt = (response or {}).get('reaction_prompt') or {}
    trigger = 'banishment_returns' if window.cast_state['continuation'].get('return_event_id') else 'turn_start'
    if (not response or receipt.combat_id != str(combat.id)
            or str(receipt.actor_character_id) != origin.get('actor_id')
            or hazard.get('trigger') != trigger or hazard.get('target_id') != window.caster_id
            or hazard.get('pending_reaction_id') != window.pending_spell_id
            or prompt.get('instant_spell_id') != window.pending_spell_id or prompt.get('hazard_target_id') != window.caster_id):
        raise HTTPException(409, '原敌方环境伤害所属回合回执已经改变，请刷新。')
    replay_combat_response(receipt, origin['payload'])


def enemy_hazard_choice_fields(window, result, prompt):
    response = {'action': 'reaction_prompt' if prompt else 'environment_hazard',
        'actor_id': window.caster_id, 'actor_name': window.cast_state['actor_name'],
        'target_id': window.caster_id, 'target_name': window.cast_state['actor_name'],
        'pending_counterspell': False, **turn_start_wait_fields(prompt), 'target_state': {}}
    if result:
        response.update(hazard=deepcopy(result), target_state=result.get('target_state') or {},
            target_new_hp=result.get('hp_after'), damage=result.get('final_damage', 0),
            dice_result={'hazard': deepcopy(result)}, narration=hazard_result_to_log_text(result),
            reaction_effect={'absorb_elements': deepcopy(result['absorb_elements'])})
    return response


async def resume_enemy_hazard(db, *, session, combat, window, result, prompt):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_banishment_return_hazard_service import _current_turn, return_hazard_results, save_return_hazard
    from services.combat_turn_state_service import get_turn_state
    from services.state_revision_service import combat_revision_after_commit

    continuation = window.cast_state['continuation']
    after = continuation['after']
    owner = _current_turn(combat)['actor_id']
    event_id = continuation.get('return_event_id')
    closing = bool(window.cast_state.get('closing_combat'))
    already_completed = turn_start_effects(combat).get('ordinary_hazard_complete')
    if result is not None:
        if event_id:
            result = {**result, 'trigger': 'banishment_return'}
            save_return_hazard(db, session, combat, event_id, result=result)
        elif 'confusion_step' in continuation:
            from services.combat_confusion_contact_service import resolve_saved_confusion_contact

            resolve_saved_confusion_contact(db, session, combat, window.caster_id,
                continuation, window.pending_spell_id, result, prompt)
        else:
            save_turn_start_effects(combat, ordinary_hazard_wait=None, ordinary_hazard_complete=True, ordinary_hazard=result)

    if closing:
        hazard = {'trigger': 'banishment_returns', 'return_hazards': return_hazard_results(combat)} if event_id else result
        hazard = _with_expirations(combat, hazard)
    elif prompt and event_id:
        hazard, _ = _return_wait(combat, prompt)
    elif prompt:
        hazard, _ = _ordinary_wait(combat, owner, prompt, return_hazard_results(combat))
    else:
        hazard, prompt = await begin_turn_start_hazard(db, session=session, combat=combat, entity_id=owner, after=after)

    ordinary_log = ''
    if not already_completed and (ordinary := turn_start_effects(combat).get('ordinary_hazard')):
        ordinary_log = turn_start_hazard_narration(ordinary)
        if ordinary_log:
            db.add(GameLog(session_id=session.id, role='system', content=ordinary_log,
                log_type='combat', dice_result={'hazard': ordinary}))

    boundary = await finish_hazard_boundary(db, session, combat, after, hazard, prompt, closing=closing)
    response = {**enemy_hazard_choice_fields(window, result, boundary['reaction_prompt']), **boundary,
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'confusion_turn': get_turn_state(combat, owner).get('confusion_turn'),
        'turn_start_hazard_log': ordinary_log,
        'entity_positions': deepcopy(combat.entity_positions or {}),
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if boundary['combat_over'] else await _build_combat_snapshot(db, session, combat,
            viewer_character_id=after['origin']['actor_id'])}
    _refresh_origin_receipts(session, window.pending_spell_id, response, combat_id=str(combat.id))
    return response


async def finish_hazard_boundary(db, session, combat, after, hazard, prompt, *, closing=False):
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService

    result = {**turn_start_wait_fields(prompt), 'turn_start_hazard': hazard,
        'lair_action_prompt': None, 'legendary_action_prompt': None, 'combat_over': closing, 'outcome': None}
    if closing or prompt:
        return result
    over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
        enemies=list((session.game_state or {}).get('enemies') or []), check_combat_over=CombatService().check_combat_over)
    result.update(combat_over=over, outcome=outcome)
    if not after.get('finish_confusion_ai'):
        if not over:
            result.update(await _finish_windows(db, session, combat, after))
        return result

    result['ai_counter_complete'] = over
    if over:
        return result
    from api.combat.ai_turn import finish_ai_confusion_turn
    from services.combat_death_save_service import turn_token
    from services.combat_movement_actor_service import load_movement_actor
    from services.combat_turn_state_service import get_turn_state

    origin = after['origin']
    actor_id = origin['actor_id']
    actor = await load_movement_actor(db, session, actor_id)
    finished = await finish_ai_confusion_turn(db, session, combat, actor,
        get_turn_state(combat, actor_id)['confusion_turn'])
    result.update(turn_start_wait_fields(finished.get('reaction_prompt')))
    result.update({key: finished[key] for key in ('lair_action_prompt', 'legendary_action_prompt',
        'confusion_end_save', 'condition_end_saves', 'turn_start_recovery', 'expired_ready_action',
        'ready_action_expired_log') if key in finished})
    result['turn_start_hazard'] = finished.get('turn_start_hazard') or hazard
    result['ai_counter_complete'] = turn_token(combat) != origin['payload']['expected_turn_token']
    return result


async def _finish_windows(db, session, combat, after):
    from api.combat.ai_turn_utils import build_deferred_lair_action_prompt
    from api.combat._shared import _set_active_ai_control_prompt
    from api.deps import entity_snapshot
    from services.character_roster import CharacterRoster
    from services.combat_legendary_action_service import build_legendary_action_prompt
    lair = legendary = None
    if after.get('include_lair_prompt', True):
        lair = await build_deferred_lair_action_prompt(combat, session, db, after['turn_order'], after)
        if not lair:
            roster = CharacterRoster(db, session)
            candidates = [entity_snapshot(character, is_enemy=False) for character in await roster.party()
                if character and int(character.hp_current or 0) > 0]
            state = dict(session.game_state or {})
            enemies = list(state.get('enemies') or [])
            current = after['turn_order'][after['current_index']]
            legendary = build_legendary_action_prompt(enemies, trigger_entity_id=current.get('character_id'),
                trigger_entity_name=current.get('name'), positions=dict(combat.entity_positions or {}),
                target_candidates=candidates)
            if legendary:
                session.game_state = {**state, 'enemies': enemies}
                flag_modified(session, 'game_state')
    _set_active_ai_control_prompt(session, combat=combat, lair_action_prompt=lair, legendary_action_prompt=legendary)
    return {'lair_action_prompt': lair, 'legendary_action_prompt': legendary}


def _refresh_origin_receipts(session, event_id, response, *, combat_id=None, extra_fields=()):
    """Refresh end-turn and preceding child receipts that reached this same hazard."""
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    state = read_gameplay_state(session)
    changed = False
    fields = ('pending_save', 'pending_damage', 'pending_defense', 'reaction_prompt', 'player_can_react', 'turn_start_hazard', 'turn_start_hazard_log', 'confusion_turn',
        'awaiting_attack', 'pending_movement', 'combat_over', 'outcome', 'lair_action_prompt', 'legendary_action_prompt', 'combat_revision', 'combat')
    for key, record in state.adjudication.combat_commands.items():
        previous = record.response
        if not previous or (combat_id is not None and record.combat_id != combat_id):
            continue
        saved_hazard_id = (previous.get('turn_start_hazard') or {}).get('pending_reaction_id')
        saved_prompt = previous.get('reaction_prompt') or {}
        # Older boss child receipts saved the same private prompt but no hazard summary.
        legacy_boss_wait = (combat_id is not None and not saved_hazard_id
            and previous.get('return_boss') in {'legendary', 'lair'}
            and event_id in (saved_prompt.get('pending_reaction_id'), saved_prompt.get('instant_spell_id')))
        if saved_hazard_id != event_id and not legacy_boss_wait:
            continue
        record.response = {**previous, **{key: deepcopy(response.get(key)) for key in fields + extra_fields}}
        if key.startswith('ai-counterspell:'):
            if 'ai_counter_complete' in response:
                record.response.update({name: deepcopy(response[name]) for name in (
                    'next_turn_index', 'round_number', 'ai_counter_complete', 'confusion_end_save',
                    'condition_end_saves', 'turn_start_recovery', 'expired_ready_action', 'ready_action_expired_log')
                    if name in response})
            saved_confusion = previous.get('confusion_turn') or {}
            if previous.get('ai_counter_complete') and key.endswith(f':{saved_confusion.get("turn_token")}'):
                # The next actor can resolve their own hazard after this AI turn ended.
                record.response['confusion_turn'] = deepcopy(saved_confusion)
        if (combat_id is not None or 'ai_counter_complete' in response
                or (previous.get('turn_start_hazard') or {}).get(FEATHER_RESULTS)) and 'entity_positions' in previous:
            record.response['entity_positions'] = deepcopy(response.get('entity_positions', previous['entity_positions']))
        if 'pending_counterspell' in previous or response.get('pending_counterspell'):
            record.response['pending_counterspell'] = bool(response.get('pending_counterspell'))
        if 'pending_after_damage' in previous or response.get('pending_after_damage'):
            record.response['pending_after_damage'] = bool(response.get('pending_after_damage'))
        if previous.get('return_boss'):
            from services.combat_banishment_return_boss_service import refresh_boss_return_prompt

            if 'pending_concentration' in previous or response.get('pending_concentration'):
                record.response['pending_concentration'] = bool(response.get('pending_concentration'))
            refresh_boss_return_prompt(record.response)
        for key in ('actor_state', 'target_state'):
            if response.get('target_id') and (previous.get(key) or {}).get('target_id') == response['target_id']:
                record.response[key] = {**previous[key], **deepcopy(response['target_state'])}
        if str(record.actor_character_id) == response.get('target_id') and 'class_resources' in previous and 'class_resources' in response:
            record.response['class_resources'] = deepcopy(response['class_resources'])
        if str(record.actor_character_id) == response.get('target_id') and 'turn_state' in previous and 'turn_state' in response:
            record.response['turn_state'] = deepcopy(response['turn_state'])
        changed = True
    if changed:
        write_gameplay_state(session, state)


def require_turn_start_feather_expiration(session, combat, character, req, continuation):
    from services.combat_command_service import combat_receipt, replay_combat_response
    from services.combat_feather_fall_expiration_service import require_combat_feather_fall_expiration
    require_combat_feather_fall_expiration(session, combat, character, req, continuation)
    origin = continuation['after'].get('origin') or {}
    key = origin.get('key')
    receipt = combat_receipt(session, key) if key else None
    result = receipt.response if receipt and receipt.combat_id == str(combat.id) else None
    hazard = (result or {}).get('turn_start_hazard') or {}
    if (not result or str(receipt.actor_character_id) != origin.get('actor_id')
            or hazard.get('trigger') != FEATHER_EXPIRATION
            or hazard.get('pending_reaction_id') != req.pending_reaction_id):
        raise HTTPException(409, '羽落术期满所属回合回执已经改变，请刷新。')
    replay_combat_response(receipt, origin['payload'])


async def resume_turn_start_feather_expiration(db, *, session, combat, character, req, continuation, save, user_id=None):
    from api.combat._shared import _broadcast_combat, _build_combat_snapshot, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate
    from services.combat_command_service import remember_combat_response
    from services.combat_feather_fall_expiration_service import resume_battle_feather_expirations
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_service import CombatService
    from services.combat_turn_state_service import get_turn_state
    from services.state_revision_service import commit_revisioned, combat_revision_after_commit

    require_turn_start_feather_expiration(session, combat, character, req, continuation)
    after = continuation['after']
    owner = str(combat.turn_order[combat.current_turn_index]['character_id'])
    expired, prompt, resolved = await resume_battle_feather_expirations(db, session=session,
        combat=combat, character=character, req=req, continuation=continuation, save=save)
    narration = hazard_result_to_log_text(resolved)
    ordinary_log = ''
    if prompt:
        hazard, _ = _expiration_wait(expired, prompt)
    else:
        save_turn_start_effects(combat, **{FEATHER_RESULTS: expired})
        hazard, prompt = await begin_turn_start_hazard(db, session=session, combat=combat, entity_id=owner, after=after)
        if not prompt:
            ordinary_log = turn_start_hazard_narration(hazard)
            if ordinary_log:
                db.add(GameLog(session_id=session.id, role='system', content=ordinary_log,
                    log_type='combat', dice_result={'hazard': hazard}))
    over, outcome = False, None
    windows = {'lair_action_prompt': None, 'legendary_action_prompt': None}
    if not prompt:
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies') or []), check_combat_over=CombatService().check_combat_over)
        if not over:
            windows = await _finish_windows(db, session, combat, after)
    wait = turn_start_wait_fields(prompt)
    response = {**hazard_choice_response(character, req, resolved, save, narration, prompt=prompt,
        concentration=True, control_damage='hazard_control_checkpoint' in continuation), **windows, **wait,
        'actor_id': str(character.id), 'turn_state': get_turn_state(combat, character.id),
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'confusion_turn': get_turn_state(combat, owner).get('confusion_turn'),
        'turn_start_hazard': hazard, 'turn_start_hazard_log': ordinary_log,
        'combat_over': over, 'outcome': outcome, 'entity_positions': deepcopy(combat.entity_positions or {}),
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if over else await _build_combat_snapshot(db, session, combat, viewer_character_id=str(character.id))}
    _refresh_origin_receipts(session, req.pending_reaction_id, response)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(action='saving_throw',
        actor_id=str(character.id), actor_name=character.name, target_id=str(character.id),
        target_state=response['target_state'], narration=narration, dice_result=response['dice_result'],
        turn_start_hazard=hazard, turn_start_hazard_log=ordinary_log, round_number=combat.round_number,
        reaction_prompt=prompt, pending_save=wait['pending_save'], pending_after_damage=wait.get('pending_after_damage'),
        concentration_check=resolved.get('concentration_check'), confusion_turn=response['confusion_turn'], next_turn_index=combat.current_turn_index,
        combat_over=over, outcome=outcome, **windows), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)


async def resume_turn_start_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_turn_state_service import get_turn_state
    from services.state_revision_service import commit_revisioned, combat_revision_after_commit
    from api.combat._shared import _build_combat_snapshot, _broadcast_combat
    from schemas.ws_events import CombatUpdate
    from services.combat_hazard_absence_service import hazard_position_matches, clear_absent_hazard_position
    from services.combat_banishment_return_hazard_service import (
        validate_return_choice, save_return_hazard, return_hazard_results,
    )
    current = (combat.turn_order or [])[combat.current_turn_index]
    returning = bool(continuation.get('return_event_id'))
    if returning:
        validate_return_choice(combat, character, req, continuation)
    owner_id = continuation.get('turn_start_owner_id') if returning else str(character.id)
    if (str(current.get('character_id')) != owner_id
            or not hazard_position_matches(combat, character, continuation)):
        raise HTTPException(409, '回合开始危险豁免的角色或位置已经改变，请刷新。')
    clear_absent_hazard_position(combat, character, session=session)
    paid_identity = continuation.get('hazard_absorption_paid')
    moving_confusion = 'confusion_step' in continuation
    after = continuation['after']
    if after.get('finish_confusion_ai'):
        from services.combat_confusion_contact_service import require_confusion_turn_receipt

        require_confusion_turn_receipt(session, combat, after, paid_identity or req.pending_reaction_id)
    if moving_confusion:
        from services.combat_confusion_contact_service import confusion_contact_matches, resolve_saved_confusion_contact

        if not confusion_contact_matches(combat, owner_id, continuation, paid_identity or req.pending_reaction_id):
            raise HTTPException(409, '原混乱术移动格或回执已经改变，请刷新。')
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    result, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    narration = hazard_result_to_log_text(result)
    effect_completed = not prompt
    wait = turn_start_wait_fields(prompt)
    turn_hazard = {**result, **{key: wait[key] for key in ('pending_save', 'pending_damage', 'pending_defense', 'pending_counterspell') if key in wait},
        'pending_reaction_id': hazard_wait_identity(prompt)} if prompt else result
    if returning:
        save_return_hazard(db, session, combat, continuation['return_event_id'], result=result, prompt=prompt,
            return_fall=bool(continuation.get('return_fall')))
    elif moving_confusion:
        resolve_saved_confusion_contact(db, session, combat, owner_id, continuation,
            paid_identity or req.pending_reaction_id, result, prompt)
    elif not prompt:
        save_turn_start_effects(combat, ordinary_hazard_complete=True, ordinary_hazard=result)
    if not prompt:
        turn_hazard, prompt = await begin_turn_start_hazard(db, session=session, combat=combat,
            entity_id=owner_id, after=after)
        if returning:
            # Return contacts log themselves. A different current actor's ordinary
            # hazard may finish synchronously here and still needs its own log.
            next_log = '' if prompt else turn_start_hazard_narration(turn_hazard)
            if next_log:
                db.add(GameLog(session_id=session.id, role='system', content=next_log,
                    log_type='combat', dice_result={'hazard': turn_hazard}))
                narration = f'{narration} {next_log}'.strip()
    elif returning:
        turn_hazard, _ = _return_wait(combat, prompt)
    elif return_hazard_results(combat):
        turn_hazard = {**turn_hazard, 'return_hazards': return_hazard_results(combat)}
    turn_hazard = _with_expirations(combat, turn_hazard)
    if not prompt and not returning and not moving_confusion:
        db.add(GameLog(session_id=session.id, role='system', content=narration,
            log_type='combat', dice_result={'hazard': result}))
    boundary = await finish_hazard_boundary(db, session, combat, after, turn_hazard, prompt)
    over, outcome = boundary['combat_over'], boundary['outcome']
    turn_hazard, prompt = boundary['turn_start_hazard'], boundary['reaction_prompt']
    response = {**hazard_choice_response(character, req, result, save, narration, prompt=prompt,
        concentration=bool(continuation.get('completed_hazard')),
        control_damage='hazard_control_checkpoint' in continuation), **boundary,
        'turn_state': get_turn_state(combat, character.id), 'entity_positions': deepcopy(combat.entity_positions or {}),
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'confusion_turn': get_turn_state(combat, owner_id).get('confusion_turn'),
        'turn_start_hazard_log': narration,
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if over else await _build_combat_snapshot(db, session, combat, viewer_character_id=str(character.id))}
    if effect_completed and prompt:
        response['narration'] = narration + ' 等待返场或回合开始的后续选择。'
    if paid_identity:
        response.setdefault('pending_counterspell', False)
        _refresh_origin_receipts(session, paid_identity, response, combat_id=str(combat.id))
    _refresh_origin_receipts(session, req.pending_reaction_id, response, combat_id=str(combat.id))
    from services.combat_hazard_concentration_service import refresh_hazard_receipts
    refresh_hazard_receipts(session, combat, continuation, response)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(action='saving_throw',
        actor_id=str(character.id), actor_name=character.name, target_id=str(character.id),
        target_state=response['target_state'], narration=narration, dice_result=response['dice_result'],
        turn_start_hazard=turn_hazard, turn_start_hazard_log=narration, round_number=combat.round_number,
        reaction_prompt=prompt, pending_save=turn_start_wait_fields(prompt)['pending_save'],
        pending_after_damage=response.get('pending_after_damage'), concentration_check=result.get('concentration_check'),
        confusion_turn=response['confusion_turn'],
        next_turn_index=combat.current_turn_index, combat_over=over, outcome=outcome,
        confusion_end_save=response.get('confusion_end_save'), condition_end_saves=response.get('condition_end_saves') or [],
        lair_action_prompt=boundary['lair_action_prompt'], legendary_action_prompt=boundary['legendary_action_prompt']), db=db)
    return response
