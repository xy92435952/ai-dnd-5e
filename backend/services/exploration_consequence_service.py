"""Resume validated exploration effects in order, inside the owning transaction.

Only a resolved, authorized child choice advances this private cursor. Reading or
replaying a receipt never runs it, and the original clock/model result is not rerun.
"""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from schemas.gameplay import ExplorationConsequences
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.state_apply_result import ApplyResult


def _steps(data):
    steps = []
    def add(kind, rows):
        steps.extend({'kind': kind, 'payload': deepcopy(row)} for row in rows)
    delta = data.get('state_delta', {})
    add('character', delta.get('characters', []))
    for turn in data.get('ai_turns', []):
        sub = turn.get('state_delta', {})
        for kind, key in (('character', 'characters'), ('trap_update', 'trap_updates'),
                          ('trap_trigger', 'trap_triggers'), ('trap_attack', 'trap_attacks'),
                          ('trap_disarm', 'trap_disarms')):
            add(kind, sub.get(key, []))
        add('ai_log', [{key: value for key, value in turn.items() if key != 'state_delta'}])
    add('gold', delta.get('gold_changes', []))
    add('loot', [delta.get('loot_discoveries', [])])
    for kind, key in (('trap_update', 'trap_updates'), ('trap_trigger', 'trap_triggers'),
                      ('trap_attack', 'trap_attacks'), ('trap_disarm', 'trap_disarms')):
        add(kind, delta.get(key, []))
    # The final scene/campaign/combat transition waits behind every earlier choice.
    add('finish', [{key: deepcopy(value) for key, value in data.items() if key != 'ai_turns'}])
    return steps


async def apply_exploration_consequences(applicator, session, data, characters, ar, *, actor_user_id,
                                         source_action_id, narrative_origin=None):
    row = ExplorationConsequences(id=source_action_id, steps=_steps(data), cursor=0,
        character_ids=[str(c.id) for c in characters], actor_user_id=actor_user_id, waiting_prompt_id='')
    origin = narrative_origin or {}
    if (origin.get('kind') == 'action' and origin.get('key') and origin.get('fingerprint')
            and origin.get('user_id') == actor_user_id):
        row.action_receipt = {key: origin[key] for key in ('key', 'fingerprint', 'user_id')}
    from services.exploration_reaction_service import feather_fall_expiration_pending, project_exploration_reaction_prompt
    if pending := feather_fall_expiration_pending(session):
        row.waiting_prompt_id = pending['id']
        _save(session, row)
        ar.exploration_reaction_prompt = project_exploration_reaction_prompt(
            pending, viewer_user_id=pending.get('reactor_user_id'))
        ar.player_choices = []
        ar.needs_check = {'required': False}
        return []
    completed_ai_turns = []
    await _run(applicator, session, row, characters, ar, completed_ai_turns=completed_ai_turns)
    return completed_ai_turns


def defer_narrative_exit(session, characters, ar, *, actor_user_id, source_action_id):
    """Keep the completed exit's choices behind its saved landing selection."""
    _save(session, ExplorationConsequences(
        id=source_action_id, steps=[{'kind': 'narrative_exit',
            'payload': {'player_choices': deepcopy(ar.player_choices)}}],
        cursor=0, character_ids=[str(character.id) for character in characters],
        actor_user_id=actor_user_id, waiting_prompt_id=ar.exploration_reaction_prompt['id'],
    ))
    ar.player_choices = []


def require_narrative_exit_consequences(session, *, action_id, prompt_id):
    row = read_gameplay_state(session).adjudication.exploration_consequences
    step = row.steps[0] if row and len(row.steps) == 1 else {}
    payload = step.get('payload')
    if (row is None or row.id != action_id or row.waiting_prompt_id != prompt_id or row.cursor != 0
            or step.get('kind') != 'narrative_exit' or not isinstance(payload, dict)
            or not isinstance(payload.get('player_choices'), list)):
        raise HTTPException(409, '原叙事停战的后续选择已改变，请刷新后恢复原选择。')


def _single_trap_target_id(payload):
    return str(payload.get('target_character_id') or payload.get('character_id')
        or payload.get('target_id') or payload.get('id') or '')


def _positioned_fall(session, payload):
    if not isinstance(payload, dict):
        return None
    if 'target_character_ids' in payload:
        return payload
    trap = payload.get('trap') if isinstance(payload.get('trap'), dict) else payload
    from services.feather_fall_service import is_fall_damage_event
    if session.combat_active or 'landing_z_ft' not in trap or not is_fall_damage_event(trap):
        return None
    scene = read_gameplay_state(session).world.physical_scene
    from services.weapon_bond_service import plane_of
    from services.world_state_service import current_location_id
    if scene is None or (scene.scene, scene.location_id, scene.plane) != (
            session.current_scene, current_location_id(session), plane_of(None, session)):
        return None
    return {**payload, 'target_character_ids': [_single_trap_target_id(payload)]}


def trap_absorb_source(session, payload, *, kind):
    if not isinstance(payload, dict) or 'target_character_ids' in payload:
        return None, ''
    trap = payload.get('trap') if isinstance(payload.get('trap'), dict) else payload
    if kind == 'trap_disarm':
        from services.exploration_rules_service import _trap_id

        actor_id = (payload.get('actor_character_id') or payload.get('character_id')
            or payload.get('actor_id') or payload.get('id'))
        recorded = ((session.game_state or {}).get('trap_states') or {}).get(_trap_id(trap)) or {}
        check = recorded.get('last_check') or {}
        if (not actor_id or recorded.get('last_actor_id') != str(actor_id) or recorded.get('disarmed') is not False
                or recorded.get('triggered') is not True or check.get('success') is not False):
            return None, ''
        target_id = payload.get('target_character_id') or payload.get('target_id') or actor_id
    elif kind in {'trap_trigger', 'trap_attack'}:
        target_id = _single_trap_target_id(payload)
    else:
        return None, ''
    return trap, str(target_id or '')


def require_trap_absorb_consequences(session, *, action_id, pending, waiting_prompt_id=None, source_kind=None):
    """Check the done-but-waiting step of the original exploration command."""
    row = read_gameplay_state(session).adjudication.exploration_consequences
    if (row is None or row.id != action_id or row.waiting_prompt_id != (waiting_prompt_id or pending.get('id'))
            or row.actor_user_id != pending.get('trigger_actor_user_id')
            or not 0 < row.cursor <= len(row.steps)):
        raise HTTPException(409, '原陷阱动作与当前反应不一致，请刷新。')
    step = row.steps[row.cursor - 1]
    from services.exploration_trap_absorb_service import PARENT

    kind = source_kind or pending.get(PARENT, {}).get('source_kind', 'trap_trigger')
    trap, target_id = trap_absorb_source(session, step.get('payload'), kind=kind)
    if (step.get('kind') != kind or trap is None
            or trap != pending.get('trap') or target_id != pending.get('target_character_id')):
        raise HTTPException(409, '原陷阱触发者或受伤角色已改变，请刷新。')
    if row.action_receipt:
        _require_action_receipt(session, row)


def require_trap_shield_consequences(session, *, action_id, pending, waiting_prompt_id=None):
    require_trap_absorb_consequences(session, action_id=action_id, pending=pending,
        waiting_prompt_id=waiting_prompt_id, source_kind='trap_attack')


def _require_action_receipt(session, row):
    from services.game_action_idempotency_service import _get_record

    origin = row.action_receipt
    if not origin:
        return None
    record = _get_record(session, origin.get('key')) or {}
    if (not origin.get('key') or not origin.get('fingerprint') or origin.get('user_id') != row.actor_user_id
            or record.get('status') != 'completed' or record.get('user_id') != origin.get('user_id')
            or record.get('fingerprint') != origin['fingerprint'] or not isinstance(record.get('response'), dict)):
        raise HTTPException(409, '原陷阱的行动回执已改变，请刷新后恢复原选择。')
    return record['response']


def trap_absorb_action_receipt(session, *, start, pending_id):
    row = read_gameplay_state(session).adjudication.exploration_consequences
    if row is None or not row.action_receipt or not (start or row.action_receipt.get('trap_absorb')):
        return None
    if row.waiting_prompt_id != pending_id:
        raise HTTPException(409, '当前反应与原陷阱行动不一致，请刷新。')
    response = _require_action_receipt(session, row)
    return row.action_receipt.copy(), response


def refresh_trap_absorb_action_receipt(session, receipt, *, dice, continued, next_prompt):
    if next_prompt:
        row = read_gameplay_state(session).adjudication.exploration_consequences
        if row is None or row.waiting_prompt_id != next_prompt['id'] or not row.action_receipt:
            raise HTTPException(409, '后续反应与原陷阱行动不一致，请刷新。')
        row.action_receipt['trap_absorb'] = True
        _save(session, row)
    refresh_exploration_action_receipt(session, receipt, dice=dice, continued=continued, next_prompt=next_prompt)


def refresh_exploration_action_receipt(session, receipt, *, dice, continued, next_prompt):
    from services.exploration_reaction_service import project_exploration_reaction_prompt
    from services.game_action_idempotency_service import mark_action_completed

    origin, original = receipt
    response = {**original, 'dice_display': [*(original.get('dice_display') or []), *dice],
        'exploration_reaction_prompt': project_exploration_reaction_prompt(next_prompt, viewer_user_id=origin['user_id'])}
    if continued:
        response.update(player_choices=continued.player_choices, needs_check=continued.needs_check,
            combat_triggered=continued.combat_triggered)
        if continued.skill_whispers:
            response['skill_whispers'] = continued.skill_whispers
    mark_action_completed(session, key=origin['key'], fingerprint=origin['fingerprint'], response=response)


async def continue_exploration_consequences(applicator, session, *, prompt_id, next_prompt):
    row = read_gameplay_state(session).adjudication.exploration_consequences
    if row is None:
        return None  # Old saves have no queued remainder to reconstruct.
    if row.waiting_prompt_id != prompt_id:
        raise HTTPException(409, '探索后果与原选择不一致，请刷新后恢复原选择')
    if next_prompt:
        row.waiting_prompt_id = next_prompt['id']
        _save(session, row)
        return None
    from services.character_roster import CharacterRoster
    from services.banishment_world_service import present_in_scene
    characters = [c for c in await CharacterRoster(applicator.db, session).party()
                  if str(c.id) in row.character_ids and present_in_scene(c, session)]
    ar = ApplyResult()
    await _run(applicator, session, row, characters, ar)
    from services.state_log_service import write_skill_whispers
    await write_skill_whispers(applicator.db, ar)
    # Keep the original root narrative and actor identity; update actionable UI.
    last = dict((session.game_state or {}).get('last_turn') or {})
    last['player_choices'] = ar.player_choices
    if ar.exploration_reaction_prompt:
        last['pending_exploration_reaction_id'] = ar.exploration_reaction_prompt['id']
    else:
        last.pop('pending_exploration_reaction_id', None)
    session.game_state = {**(session.game_state or {}), 'last_turn': last}
    flag_modified(session, 'game_state')
    return ar


def _save(session, row):
    state = read_gameplay_state(session)
    state.adjudication.exploration_consequences = row
    write_gameplay_state(session, state)


def _split_unpaid_damage(row):
    """Upgrade only unapplied steps, including a v1 queue saved by older code."""
    remaining = []
    for step in row.steps[row.cursor:]:
        if step['kind'] == 'character' and int(step['payload'].get('hp_change', 0)) < 0:
            payload = step['payload']
            remaining.append({'kind': 'character_damage', 'payload': {
                'id': payload.get('id'), 'damage': -int(payload['hp_change'])}})
            remaining.append({'kind': 'character', 'payload': {k: v for k, v in payload.items() if k != 'hp_change'}})
        else:
            remaining.append(step)
    row.steps = row.steps[:row.cursor] + remaining


async def _run(applicator, session, row, characters, ar, *, completed_ai_turns=None):
    from services.character_control_service import character_operator
    from services.exploration_concentration_service import end_incapacitated_concentration
    from services.state_log_service import write_game_logs
    char_map = {str(c.id): c for c in characters}
    applicator._reaction_operators = {str(c.id): await character_operator(applicator.db, session, c) for c in characters}
    _split_unpaid_damage(row)
    for index in range(row.cursor, len(row.steps)):
        step = row.steps[index]
        kind, payload = step['kind'], step['payload']
        damage_result = None
        if kind == 'character_damage':
            character = char_map.get(str(payload.get('id')))
            if character:
                from services.dnd_rules import apply_character_damage
                damage_result = {**apply_character_damage(character, payload['damage']), 'target_id': str(character.id)}
        elif kind == 'character':
            await applicator._apply_character_delta(payload, char_map, session)
        elif kind == 'trap_update':
            applicator._apply_trap_update_delta(payload, session)
        elif kind in {'trap_trigger', 'trap_disarm'}:
            trigger = (applicator._resolve_trap_disarm_trigger(payload, char_map, ar, session)
                       if kind == 'trap_disarm' else payload)
            if trigger is not None:
                if fall := _positioned_fall(session, trigger):
                    from services.exploration_fall_group_service import begin_feather_fall_group
                    await begin_feather_fall_group(applicator, session, fall, characters, ar,
                        actor_user_id=row.actor_user_id, allow_implicit_target='target_character_ids' not in trigger)
                else:
                    source_action_id = row.id if kind == 'trap_trigger' or 'target_character_ids' not in payload else None
                    damage_result = applicator._apply_trap_trigger_delta(trigger, char_map, ar, session,
                        actor_user_id=row.actor_user_id, source_action_id=source_action_id, source_kind=kind)
        elif kind == 'trap_attack':
            damage_result = applicator._apply_trap_attack_delta(payload, char_map, ar, session,
                actor_user_id=row.actor_user_id, source_action_id=row.id)
        elif kind == 'gold':
            await applicator._apply_gold_change(payload, char_map)
        elif kind == 'loot':
            if payload:
                parsed_module = await applicator._get_session_module_content(session)
                rewards = []
                for item in payload:
                    reward = applicator._apply_loot_discovery_delta(item, session, parsed_module)
                    if reward and reward not in rewards:
                        rewards.append(reward)
                if rewards:
                    ar.narrative += '\n\n【待领取奖励】' + '、'.join(rewards) + '。请在战利品中领取，领取后才计入背包。'
        elif kind == 'ai_log':
            ar.dice_display.extend(payload.get('dice_results', []))
            if completed_ai_turns is not None:
                completed_ai_turns.append(payload)
            else:
                await write_game_logs(applicator.db, session=session, ar=ApplyResult(), full_data={'ai_turns': [payload]})
        elif kind == 'narrative_exit':
            ar.player_choices = deepcopy(payload['player_choices'])
        elif kind == 'finish':
            ar.action_type = payload.get('action_type', 'unknown')
            ar.player_choices = deepcopy(payload.get('player_choices', []))
            ar.needs_check = deepcopy(payload.get('needs_check', {'required': False}))
            await applicator._finish_state_delta(session, payload, characters, None, ar)
            if not ar.needs_check.get('required'):
                await applicator._settle_skill_whispers(session, payload, characters, ar)
        else:
            raise HTTPException(409, '探索后果版本不受支持，请先修复存档')
        if kind in {'trap_trigger', 'trap_attack', 'trap_disarm'}:
            for character in characters:
                await end_incapacitated_concentration(applicator.db, session, character)
        if damage_result:
            from services.exploration_concentration_service import check_exploration_damage, concentration_dice
            character = char_map.get(str(damage_result['target_id']))
            # Use damage dealt before temporary/form HP absorption, not HP loss.
            damage = (damage_result.get('damage_application') or damage_result).get('damage', damage_result.get('final_damage', 0))
            if character is not None:
                from services.combat_control_damage_save_service import settle_control_damage_save

                if saved := await settle_control_damage_save(applicator.db, session, character, damage):
                    ar.dice_display.append(saved)
            prompt, log = await check_exploration_damage(applicator.db, session, character, damage,
                actor_user_id=row.actor_user_id)
            if log:
                applicator.db.add(log)
                ar.dice_display.append(concentration_dice(log))
            if prompt:
                ar.exploration_reaction_prompt = prompt
                ar.player_choices = []
                ar.needs_check = {'required': False}
        row.cursor = index + 1
        if ar.exploration_reaction_prompt:
            row.waiting_prompt_id = ar.exploration_reaction_prompt['id']
            _save(session, row)
            return
    _save(session, None)
