"""Persist a weapon maneuver's nonmagical save before applying its hit effects."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.armor_proficiency_service import armor_roll_context
from services.bardic_inspiration_service import (
    get_bardic_inspiration_die, spend_bardic_inspiration,
    apply_bardic_inspiration_to_saving_throw,
)
from services.character_control_service import is_ai_controlled
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_condition_immunity_service import is_condition_immune
from services.combat_death_save_service import turn_token
from services.combat_grapple_rules_service import entity_size
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import get_effective_derived, normalize_conditions, roll_dice, roll_saving_throw
from services.indomitable_service import (
    PENDING_INDOMITABLE, build_indomitable_prompt, can_reroll_save, maybe_auto_reroll_save,
)
from services.state_revision_service import commit_revisioned, combat_revision_after_commit

PENDING_MANEUVER_SAVE = 'pending_maneuver_save'
SAVE_MANEUVERS = {'trip': ('绊摔攻击', 'str'), 'goading': ('挑衅攻击', 'wis'), 'menacing': ('威吓攻击', 'wis'), 'pushing': ('推离攻击', 'str'), 'disarm': ('缴械攻击', 'str')}


async def maneuver_target(db, session, target_id):
    enemy = next((e for e in (session.game_state or {}).get('enemies', []) if str(e.get('id')) == str(target_id)), None)
    target = enemy if enemy is not None else await db.get(Character, target_id)
    if target is None:
        raise HTTPException(409, '战技目标已不存在，请刷新战场。')
    return target, enemy is not None


def public_save_prompt(prompt):
    return {key: value for key, value in prompt.items() if key != 'continuation'} if prompt else None


def _store_prompt(combat, target, key, prompt):
    state = get_turn_state(combat, target.id)
    state[key] = prompt
    save_turn_state(combat, target.id, state)


def _continuation(character, combat, pending):
    return {'kind': 'maneuver_save', 'turn_token': turn_token(combat),
        'attacker_id': str(character.id), 'target_id': str(pending['target_id']),
        'pending_attack_id': pending['pending_attack_id'], 'origin': deepcopy(pending['attack_origin']),
        **({key: pending['attack_origin'][key] for key in ('movement_owner_id', 'movement_depth')}
           if pending['attack_origin'].get('kind') == 'movement_attack' else {})}


async def start_maneuver_save(db, *, session, combat, character, pending):
    target, enemy = await maneuver_target(db, session, pending['target_id'])
    maneuver = pending['maneuver']
    # Large is index 3. Huge/Gargantuan still take the extra weapon damage.
    reason = ('size' if entity_size(target) > 3 else 'condition_immunity' if is_condition_immune(target, 'prone') else None) if maneuver['name'] == 'trip' else None
    if maneuver['name'] == 'pushing' and entity_size(target) > 3:
        reason = 'size'
    if maneuver['name'] == 'menacing' and is_condition_immune(target, 'frightened'):
        reason = 'condition_immunity'
    if reason:
        maneuver['save_result'] = {'skipped': True, 'reason': reason, 'success': True}
        return None
    derived = get_effective_derived(character)
    mods = derived.get('ability_modifiers') or {}
    maneuver['save_dc'] = 8 + int(derived.get('proficiency_bonus', 2)) + max(int(mods.get('str', 0)), int(mods.get('dex', 0)))
    continuation = _continuation(character, combat, pending)
    return _roll_save(session, combat, target, enemy, pending, continuation, offer_bardic=True)


def _roll_save(session, combat, target, enemy, pending, continuation, *, use_bardic=False, offer_bardic=False):
    maneuver = pending['maneuver']
    label, ability = SAVE_MANEUVERS[maneuver['name']]
    ability_label = '力量' if ability == 'str' else '感知'
    data = target if enemy else {**armor_roll_context(target), 'derived': get_effective_derived(target),
        'conditions': list(target.conditions or []), 'condition_durations': dict(target.condition_durations or {})}
    # This is not a spell: do not consume Eldritch Strike or spell resistance.
    conditions = set(normalize_conditions(data.get('conditions', [])))
    resources = (target.get('class_resources') if enemy else target.class_resources) or {}
    save = deepcopy(maneuver.get('save_result'))
    if save is None:
        save = roll_saving_throw(data, ability, maneuver['save_dc'],
            advantage=ability == 'str' and bool(resources.get('raging') or conditions & {'raging', 'rage'}))
    if (offer_bardic and not save.get('auto_fail') and not enemy
            and not is_ai_controlled(session, target) and get_bardic_inspiration_die(target)):
        prompt = {'pending_reaction_id': f'maneuver_save_{uuid4().hex}', 'combat_id': str(combat.id),
            'trigger': 'maneuver_saving_throw', 'resolution_stage': 'before_save_result', 'can_react': True,
            'reactor_character_id': str(target.id), 'reactor_name': target.name, 'target_id': str(target.id),
            'context': f'{label}{ability_label}豁免：d20={save["d20"]}，当前总值{save["total"]}。公布成败前，可使用已有的吟游激励，不消耗反应。',
            'options': [{'type': 'bardic_maneuver_save', 'label': '使用吟游激励', 'character_id': str(target.id),
                'cost': f'消耗已有的1枚{get_bardic_inspiration_die(target)}激励骰；不消耗动作或反应'}],
            'continuation': continuation}
        maneuver.update(save_pending=True, save_result=save)
        _store_prompt(combat, target, PENDING_MANEUVER_SAVE, prompt)
        return prompt
    if use_bardic:
        die = get_bardic_inspiration_die(target)
        if not die:
            raise HTTPException(409, '吟游激励已不可用，请刷新后选择普通豁免。')
        bardic = spend_bardic_inspiration(target, bardic_roll=roll_dice(f'1{die}')['total'], context='maneuver_save')
        save = apply_bardic_inspiration_to_saving_throw(save, bardic_inspiration=bardic, dc=maneuver['save_dc'])
        if save.get('auto_fail'):
            save['success'] = False
    save = maybe_auto_reroll_save(target, save, is_enemy=enemy, session=session)
    if enemy:
        from services.combat_legendary_resistance_service import maybe_use_legendary_resistance
        save = maybe_use_legendary_resistance(target, save, reason='maneuver_save')
        session.game_state = {**session.game_state, 'enemies': list(session.game_state.get('enemies', []))}
        flag_modified(session, 'game_state')
    maneuver['save_result'], maneuver['save_pending'] = save, False
    if not enemy and not is_ai_controlled(session, target) and can_reroll_save(target, save):
        prompt = build_indomitable_prompt(target, combat, save, context=f'{label}{ability_label}豁免', continuation=continuation)
        maneuver['save_pending'] = True
        _store_prompt(combat, target, PENDING_INDOMITABLE, prompt)
        return prompt
    return None


def _find_continuation(combat, character, continuation, *, absent=(False, False)):
    state = get_turn_state(combat, continuation['attacker_id'])
    pending = deepcopy(state.get('pending_attack') or {})
    if continuation['origin'].get('kind') == 'movement_attack':
        from services.combat_movement_precision_service import FRAME
        from services.combat_movement_frame_service import movement_frame
        frame = state.get(FRAME) or {}
        positions = combat.entity_positions or {}
        changed = any(frame.get(field) != positions.get(identity) and not (away and positions.get(identity) is None)
            for field, identity, away in (('actor_position', continuation['attacker_id'], absent[0]),
                ('target_position', str(character.id), absent[1])))
        if (not movement_frame(combat, continuation['movement_owner_id'], continuation['movement_depth'])
                or frame.get('movement_owner_id') != continuation['movement_owner_id']
                or frame.get('movement_depth', 0) != continuation['movement_depth']
                or frame.get('source') not in {'ready', 'opportunity'} or frame.get('maneuver_stage') != 'hit'
                or frame.get('turn_token') != continuation['turn_token'] or changed):
            raise HTTPException(409, '战技豁免所属移动已经改变，请刷新。')
        pending = deepcopy(frame.get('hit_pending') or {})
    if (continuation['turn_token'] != turn_token(combat) or str(character.id) != continuation['target_id']
            or pending.get('pending_attack_id') != continuation['pending_attack_id']
            or str(pending.get('target_id')) != str(character.id)
            or (pending.get('maneuver') or {}).get('name') not in SAVE_MANEUVERS
            or not pending['maneuver'].get('save_pending')):
        raise HTTPException(409, '战技豁免所属攻击已经改变，请刷新。')
    return pending


async def movement_save_absence(db, session, combat, character, prompt):
    continuation = prompt.get('continuation') or {}
    if continuation.get('kind') != 'maneuver_save' or (continuation.get('origin') or {}).get('kind') != 'movement_attack':
        return False, False
    from services.combat_banishment_service import is_banished
    from services.combat_incoming_attack_service import incoming_damage_source
    actor = await incoming_damage_source(db, session, continuation['attacker_id'])
    return is_banished(actor), is_banished(character)


async def cancel_absent_movement_save(db, *, session, combat, character, req, prompt):
    absent = await movement_save_absence(db, session, combat, character, prompt)
    if not any(absent):
        return None
    if req.target_id not in {None, str(character.id)} or req.pending_spell_id:
        raise HTTPException(409, '战技豁免目标不匹配，请刷新。')
    continuation = prompt['continuation']
    pending = _find_continuation(combat, character, continuation, absent=absent)
    save = pending['maneuver']['save_result']
    if req.reaction_type == 'indomitable':
        from services.indomitable_service import validate_reroll_die
        validate_reroll_die(save, req.indomitable_die)
    from services.combat_movement_precision_service import FRAME
    from services.combat_movement_attack_absence_service import cancel_absent_movement_attack
    from services.combat_move_continuation_service import public_move_state
    frame = get_turn_state(combat, continuation['attacker_id'])[FRAME]
    state = get_turn_state(combat, character.id)
    key = PENDING_MANEUVER_SAVE if prompt.get('trigger') == 'maneuver_saving_throw' else PENDING_INDOMITABLE
    state.pop(key, None)
    save_turn_state(combat, character.id, state)
    cancelled = cancel_absent_movement_attack(combat, actor_id=continuation['attacker_id'],
        target_id=character.id, owner_id=frame['movement_owner_id'], source=frame['source'],
        depth=frame.get('movement_depth', 0), rolled=True, attack_roll=frame['attack_roll'])
    effect = {'cancelled': True, 'cancellation_reason': 'participant_absent', 'save': deepcopy(save),
        'attack_result': cancelled['attack_result'], 'maneuver': deepcopy(pending['maneuver']),
        'original_damage_roll': deepcopy(frame['rolled_attack']['damage_roll'])}
    result = {'action': 'saving_throw', 'actor_id': str(character.id), 'attack_save_resolved': True,
        'pending_save': False, 'reaction_resolved': True, 'reaction_prompt': None,
        'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id,
        'reaction_effect': effect, 'dice_result': {'type': 'movement_attack_cancelled', **effect},
        'narration': cancelled['narration'], 'turn_state': public_move_state(get_turn_state(combat, character.id)),
        'class_resources': dict(character.class_resources or {})}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=result['narration'], dice_result=result['dice_result']))
    return result  # The original movement owns the cancellation and receipt transaction.


async def resolve_maneuver_bardic_choice(db, *, session, combat, character, req):
    state = get_turn_state(combat, character.id)
    prompt = state.get(PENDING_MANEUVER_SAVE) or {}
    if (prompt.get('pending_reaction_id') != req.pending_reaction_id or req.combat_id != str(combat.id)
            or req.target_id not in {None, str(character.id)} or req.pending_spell_id
            or req.reaction_type not in {'bardic_maneuver_save', 'decline'}):
        raise HTTPException(409, '战技豁免选择已经改变，请刷新。')
    continuation = prompt['continuation']
    cancelled = await cancel_absent_movement_save(db, session=session, combat=combat, character=character, req=req, prompt=prompt)
    if cancelled is not None:
        return cancelled
    pending = _find_continuation(combat, character, continuation)
    state.pop(PENDING_MANEUVER_SAVE, None)
    save_turn_state(combat, character.id, state)
    next_prompt = _roll_save(session, combat, character, False, pending, continuation,
        use_bardic=req.reaction_type == 'bardic_maneuver_save')
    return await _finish_choice(db, session, combat, character, req, continuation, pending, next_prompt)


async def resume_maneuver_save(db, *, session, combat, character, req, continuation, save):
    if req.target_id not in {None, str(character.id)} or req.pending_spell_id:
        raise HTTPException(409, '战技豁免目标不匹配，请刷新。')
    pending = _find_continuation(combat, character, continuation)
    pending['maneuver'].update(save_result=save, save_pending=False)
    return await _finish_choice(db, session, combat, character, req, continuation, pending, None)


async def _finish_choice(db, session, combat, character, req, continuation, pending, next_prompt):
    attacker_id = continuation['attacker_id']
    state = get_turn_state(combat, attacker_id)
    movement = continuation['origin'].get('kind') == 'movement_attack'
    if movement:
        from services.combat_movement_precision_service import FRAME
        state[FRAME] = {**state[FRAME], 'hit_pending': pending}
    else:
        state['pending_attack'] = pending
    save_turn_state(combat, attacker_id, state)
    save = pending['maneuver']['save_result']
    label, ability = SAVE_MANEUVERS[pending['maneuver']['name']]
    narration = f'{character.name}的{label}豁免' + ('等待不屈选择。' if next_prompt else ('成功' if save['success'] else '失败') + '，等待原攻击伤害结算。')
    from services.combat_temporary_hp_service import build_character_target_state
    result = {'action': 'saving_throw', 'attack_save_resolved': True, 'pending_save': bool(next_prompt),
        'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'reaction_prompt': public_save_prompt(next_prompt), 'narration': narration,
        'target_id': str(character.id), 'target_name': character.name,
        'target_state': {**build_character_target_state(character), 'save': deepcopy(save)},
        'turn_state': get_turn_state(combat, character.id), 'class_resources': dict(character.class_resources or {}),
        'dice_result': {'type': 'maneuver_save', 'save': deepcopy(save)}}
    if save.get('indomitable'):
        dice = save['indomitable']
        result['dice_roll'] = {'faces': 20, 'count': 1, 'rolls': dice['rolls'], 'result': dice['rolled_result'], 'label': f'不屈：{label}豁免'}
    else:
        result['dice_roll'] = {'faces': 20, 'count': 2 if save.get('other_roll') is not None else 1,
            'rolls': [save['d20']] + ([save['other_roll']] if save.get('other_roll') is not None else []),
            'result': save['d20'], 'label': f'{label}：{"力量" if ability == "str" else "感知"}豁免'}
    origin = continuation['origin']
    if movement:
        from services.combat_move_continuation_service import public_move_state
        result['turn_state'] = public_move_state(get_turn_state(combat, character.id))
        remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
            actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
        db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=result['dice_result']))
        return result
    record = combat_receipt(session, origin['key'])
    if not record or record.response is None:
        raise HTTPException(409, '缺少原攻击回执，请刷新战斗状态。')
    updated = {**deepcopy(record.response), 'pending_attack': deepcopy(pending), 'turn_state': deepcopy(state),
        'pending_save': bool(next_prompt), 'combat_revision': result['combat_revision'], 'reaction_prompt': None,
        'maneuver': deepcopy(pending['maneuver']), 'narration': narration}
    updated['dice_result'] = {**(updated.get('dice_result') or {}), 'maneuver': deepcopy(pending['maneuver'])}
    remember_combat_response(session, key=origin['key'], combat_id=str(combat.id), actor_id=attacker_id,
        payload=origin['payload'], response=updated)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=result['dice_result']))
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='saving_throw', actor_id=str(character.id),
        actor_name=character.name, narration=narration, target_state=result['target_state'],
        reaction_prompt=result['reaction_prompt'], dice_result=result['dice_result']), db=db)
    return result


async def apply_maneuver_condition(db, *, session, combat, pending, enemies, target_state, defer_pushing=False):
    maneuver = pending.get('maneuver') or {}
    if maneuver.get('name') == 'distracting':
        from services.combat_distracting_service import apply_distracting_hit
        return await apply_distracting_hit(db, session=session, combat=combat, pending=pending, enemies=enemies, target_state=target_state)
    if maneuver.get('name') not in SAVE_MANEUVERS:
        return None
    save = maneuver.get('save_result')
    if not save or maneuver.get('save_pending'):
        raise HTTPException(409, '请先完成本次战技的豁免选择。')
    if target_state is not None:
        target_state['save'] = deepcopy(save)
    target = next((e for e in enemies if str(e.get('id')) == str(pending['target_id'])), None)
    enemy = target is not None
    if not enemy:
        target = await db.get(Character, pending['target_id'])
    if maneuver['name'] == 'disarm':
        from services.combat_disarm_service import apply_disarm
        return await apply_disarm(db, session=session, combat=combat, pending=pending, enemies=enemies)
    if maneuver['name'] == 'pushing':
        if (pending.get('attack_origin') or {}).get('kind') == 'movement_attack':
            # Movement owns this displacement after damage and its defenses.
            return None
        from services.combat_pushing_service import apply_pushing
        return await apply_pushing(db, session=session, combat=combat, pending=pending, enemies=enemies,
            target_state=target_state, defer_for_control_save=defer_pushing)
    if maneuver['name'] in {'goading', 'menacing'}:
        applied = not save['success']
        condition = 'goaded' if maneuver['name'] == 'goading' else 'frightened'
        label = '挑衅' if maneuver['name'] == 'goading' else '威吓'
        if applied:
            from services.combat_source_maneuver_service import apply_goading, apply_menacing
            apply = apply_goading if maneuver['name'] == 'goading' else apply_menacing
            apply(target, source_id=maneuver['source_id'], combat=combat)
            if target_state is not None:
                target_state.update(conditions=target.get('conditions', []) if enemy else target.conditions,
                    condition_durations=target.get('condition_durations', {}) if enemy else target.condition_durations)
        explanation = '攻击施加者以外目标时具有劣势' if condition == 'goaded' else '恐惧施加者，无法主动靠近；看得见来源时攻击与属性检定具有劣势'
        return {'name': maneuver['name'], 'save': deepcopy(save), 'condition': condition if applied else None,
            'narration': f'{label}生效：{explanation}，持续至施加者下一回合结束。' if applied else f'目标抵抗了{label}；优势骰伤害仍然生效。'}
    applied = not save['success'] and not is_condition_immune(target, 'prone')
    if applied:
        conditions = list(target.get('conditions', []) if enemy else target.conditions or [])
        if 'prone' not in normalize_conditions(conditions):
            conditions.append('prone')
        if enemy:
            target['conditions'] = conditions
        else:
            target.conditions = conditions
            flag_modified(target, 'conditions')
        if target_state is not None:
            target_state['conditions'] = conditions
    return {'name': 'trip', 'save': deepcopy(save), 'condition': 'prone' if applied else None,
        'narration': '绊摔使目标倒地。' if applied else '绊摔未使目标倒地；优势骰伤害仍然生效。'}
