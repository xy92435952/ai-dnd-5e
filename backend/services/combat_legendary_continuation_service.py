"""Resume a paid legendary or lair attack through Protection and its children.

The boss window owns the action and dice. Each player owns their choice receipt.
All receipts advance together, so a retry can never replay an intermediate hit.
"""
from copy import deepcopy
from contextlib import nullcontext

from fastapi import HTTPException
from sqlalchemy import select

from models import Character, CombatState
from services.combat_boss_command_service import boss_command_key, boss_command_payload
from services.combat_command_service import combat_receipt, remember_combat_response, replay_for_current_operator
from services.combat_death_save_service import turn_token
from services.combat_protection_service import offer_protection
from services.combat_reaction_command_service import project_pending_reactions, reaction_command_payload
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, combat_revision_after_commit, commit_revisioned

FRAME = 'pending_legendary_resolution'
# Retain this persisted private key for old saves; kind defaults to legendary.
CHILD_KEYS = ('pending_protection', 'pending_attack_reaction', 'pending_spell_reaction', 'pending_indomitable',
    'pending_reaction_save', 'pending_riposte', 'pending_weapon_dice')


async def _prompts(db, combat):
    states = await project_pending_reactions(db, combat)
    return [state[key] for state in states.values() for key in CHILD_KEYS if state.get(key)]


def _save_frame(combat, actor_id, frame):
    state = get_turn_state(combat, actor_id)
    if frame:
        state[FRAME] = deepcopy(frame)
    else:
        state.pop(FRAME, None)
    save_turn_state(combat, actor_id, state)


async def prepare_legendary_attack(db, *, session, combat, actor, req, spent, target_ids, kind='legendary'):
    from api.combat.legendary_actions import _is_attack_legendary_action, _is_save_legendary_action
    action = spent['action']
    if not target_ids or _is_save_legendary_action(action) or not _is_attack_legendary_action(action):
        return None
    target = await db.get(Character, target_ids[0])
    if not target or str(target.session_id) != str(session.id) or target.hp_current <= 0:
        return None  # The ordinary resolver performs the authoritative target validation.
    context = {'parent_kind': 'legendary', 'attack_index': 0}
    # A top-level environmental lair source is not an attacking creature.
    creature = kind != 'lair' or any(str(enemy.get('id')) == str(actor['id'])
        for enemy in (session.game_state or {}).get('enemies', []))
    prompt = await offer_protection(db, session, combat, actor, target, context) if creature else None
    frame = {'kind': kind, 'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'request': req.model_dump(), 'spent': deepcopy(spent), 'target_id': str(target.id),
        'protection': context, 'phase': 'before_attack' if prompt else 'effects', 'receipts': []}
    _save_frame(combat, actor['id'], frame)
    if not prompt:
        return None
    return {'target_id': str(target.id), 'target_name': target.name, 'hp_before': target.hp_current,
        'target_new_hp': target.hp_current, 'target_state': build_character_target_state(target),
        'dice_result': {'resolution': 'before_attack', 'awaiting_reaction': True},
        'response': {'resolution': 'before_attack', 'awaiting_reaction': True, 'pending_save': True,
            'player_can_react': True, 'reaction_prompt': prompt}}


async def track_legendary_effect(db, combat, actor_id, effect):
    frame = deepcopy(get_turn_state(combat, actor_id).get(FRAME))
    if not frame:
        return
    prompts = await _prompts(db, combat)
    frame['children'] = [item['pending_reaction_id'] for item in prompts]
    effect['response'].update(pending_save=bool(prompts), awaiting_reaction=bool(prompts))
    _save_frame(combat, actor_id, frame if prompts else None)


async def finish_legendary_reaction(db, *, session_id, req, user_id, resolve_reaction, saved_defense=False):
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _broadcast_combat, _build_combat_snapshot, _project_combat_event_for_user
    from api.combat.legendary_actions import LegendaryActionRequest, _resolve_legendary_attack, _finish_legendary_action, _enemy_target_state
    from services.combat_active_aftermath_service import public_state
    from services.combat_commanders_service import finish_commanders_reaction
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_public_projection_service import public_combat_payload
    from services.combat_service import CombatService
    from schemas.ws_events import CombatUpdate

    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    from services.legendary_defense_counterspell_service import owns_defense_request
    if not saved_defense and await owns_defense_request(db, session, combat,
            get_turn_state(combat, req.character_id) if combat else {}, req):
        return await resolve_reaction(session_id, req, db, user_id)
    frames = [(actor_id, state[FRAME]) for actor_id, state in (combat.turn_states or {}).items()
        if state.get(FRAME)] if combat else []
    if not frames:
        return await finish_commanders_reaction(db, session_id=session_id, req=req,
            user_id=user_id, resolve_reaction=resolve_reaction)
    payload, key = reaction_command_payload(req), f'reaction:{req.pending_reaction_id}'
    replay = None if saved_defense else await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return replay
    actor_id, frame = frames[0]
    if (req.combat_id != frame['combat_id'] or frame['turn_token'] != turn_token(combat)
            or (not saved_defense and req.pending_reaction_id not in frame.get('children', []))):
        raise HTTPException(409, '请先完成当前传奇／巢穴攻击的反应选择。')
    kind = frame.get('kind', 'legendary')
    label = '巢穴' if kind == 'lair' else '传奇'
    from api.combat.lair_actions import LairActionRequest, _finish_lair_action
    original = (LairActionRequest if kind == 'lair' else LegendaryActionRequest)(**frame['request'])
    root_key = boss_command_key(original, kind)

    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response = await resolve_reaction(session_id, req, db, user_id)
        frame = deepcopy(get_turn_state(combat, actor_id).get(FRAME) or frame)
        if not any(origin['key'] == key for origin in frame['receipts']):
            frame['receipts'].append({'key': key, 'actor_id': req.character_id, 'payload': payload})
        resumed = False
        if frame['phase'] == 'before_attack' and frame['protection'].get('resolved'):
            resumed = True
            enemies = list((session.game_state or {}).get('enemies', []))
            actor = next((enemy for enemy in enemies if str(enemy.get('id')) == actor_id), None)
            target = await db.get(Character, frame['target_id'])
            from services.combat_banishment_service import is_banished
            if (not actor or int(actor.get('hp_current', 0)) <= 0 or not target
                    or str(target.session_id) != str(session.id) or target.hp_current <= 0
                    or is_banished(actor) or is_banished(target)):
                effect = {'dice_result': {'resolution': 'interrupted'},
                    'response': {'resolution': 'interrupted', 'reaction_prompt': None}}
                # Preserve the paid source identity even if a legacy edit removed it.
                actor = actor or {'id': actor_id, 'name': 'Enemy'}
            else:
                effect = await _resolve_legendary_attack(db, session=session, session_id=session_id,
                    combat=combat, actor=actor, enemies=enemies, action=frame['spent']['action'], target_id=frame['target_id'])
            frame['phase'] = 'effects'
            finish = _finish_lair_action if kind == 'lair' else _finish_legendary_action
            await finish(db, session=session, combat=combat, req=original,
                actor=actor, spent=frame['spent'], effect=effect, user_id=user_id, defer_returns=True)

        prompts = await _prompts(db, combat)
        prompt = next((item for item in prompts if str(item.get('reactor_character_id')) == req.character_id), None)
        prompt = prompt or next(iter(prompts), None)
        frame['children'] = [item['pending_reaction_id'] for item in prompts]
        _save_frame(combat, actor_id, frame if prompts else None)
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session_id,
            enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=CombatService().check_combat_over)
        start = {}
        if kind == 'legendary' and not (over or prompts):
            from services.combat_banishment_return_hazard_service import has_unfinished_returns
            if not has_unfinished_returns(combat):
                from services.combat_legendary_turn_boundary_service import finish_legendary_turn_boundary
                start = await finish_legendary_turn_boundary(db, session, combat, original.window_id)
                if start:
                    over, outcome = start['combat_over'], start['outcome']
                    prompt = start.get('reaction_prompt')
        stamp = combat_revision_after_commit(db, session)
        snapshot = await _build_combat_snapshot(db, session, combat, viewer_character_id=set()) if not over else None
        if snapshot:
            snapshot['combat_revision'] = stamp
        waiting = {'reaction_prompt': prompt, 'pending_save': bool(prompts), 'awaiting_reaction': bool(prompts),
            'pending_counterspell': any(p.get('instant_spell_id') for p in prompts),
            'player_can_react': bool(prompts), 'combat_over': over, 'outcome': outcome,
            'combat_id': str(combat.id), 'combat_revision': stamp, 'combat': snapshot, **start}
        record = combat_receipt(session, root_key)
        root = deepcopy(record.response)
        from services.enemy_riposte_weapon_absorb_service import FLAG, SHIELD_FLAG
        riposte_absorb_wait = any(p.get(FLAG) for p in prompts)
        riposte_defense_wait = riposte_absorb_wait or any(p.get(SHIELD_FLAG) for p in prompts)
        if riposte_defense_wait or root.get('pending_defense') or root.get('pending_damage'):
            waiting.update(pending_damage=riposte_absorb_wait, pending_defense=riposte_defense_wait)
        target = await db.get(Character, frame['target_id'])
        reaction_effect = response.get('reaction_effect') or {}
        settled = reaction_effect.get('incoming_attack')
        if settled and (settled.get('target_state') or {}).get('target_id') == frame['target_id']:
            root.update(damage=settled['damage'], total_damage=settled['damage'], incoming_attack=deepcopy(settled))
            root['target_state'] = deepcopy(settled['target_state'])
            root['concentration_check'] = deepcopy(settled.get('concentration_check'))
            root['dice_result']['total_damage'] = settled['damage']
            if type(reaction_effect.get('new_ac')) is int and root.get('attack') and not settled.get('cancelled'):
                attack = {**root['attack'], 'target_ac': reaction_effect['new_ac']}
                if settled.get('hit_blocked'):
                    attack.update(hit=False, is_crit=False)
                root.update(attack=attack, is_crit=attack['is_crit'])
                root['dice_result']['attack'] = deepcopy(attack)
            if settled.get('hit_blocked'):
                root['hit'] = False
                root['dice_result']['hit_blocked'] = True
            if settled.get('cancelled'):
                root.update(resolution='interrupted', narration=f'攻击者或目标已离场，本次{label}攻击取消；保留已消耗的{label}动作次数。')
                root['log_msg'] = root['narration']
                root['dice_result'].update(resolution='interrupted', cancelled=True)
        check = response.get('concentration_check')
        if check and req.character_id == frame['target_id']:
            root['concentration_check'] = deepcopy(check)
        if target and str(target.session_id) == str(session.id):
            root.update(target_state={**(root.get('target_state') or {}), **build_character_target_state(target)},
                target_new_hp=target.hp_current)
            if root.get('incoming_attack'):
                root['incoming_attack'].update(target_state=deepcopy(root['target_state']),
                    concentration_check=deepcopy(root.get('concentration_check')))
        actor = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
            if str(enemy.get('id')) == actor_id), None)
        if actor:
            root['actor_state'] = {**(root.get('actor_state') or {}), **_enemy_target_state(actor)}
        root.update(waiting)
        root['dice_result']['awaiting_reaction'] = bool(prompts)
        root[f'{kind}_action'] = deepcopy(root['dice_result'])
        root['special_action'] = deepcopy(root['dice_result'])
        if not prompts and root.get('resolution') == 'attack':
            root['narration'] = root['log_msg'] = (f'{root["actor_name"]}的{label}攻击已结算，'
                f'对{root.get("target_name", "目标")}造成{root.get("total_damage", 0)}点伤害。')
        remember_combat_response(session, key=root_key, combat_id=str(combat.id), actor_id=actor_id,
            payload=boss_command_payload(original, kind=kind, skip=False), response=root)
        # Earlier choices are still valid receipts, but must no longer offer an expired child.
        for origin in frame['receipts']:
            child_record = combat_receipt(session, origin['key'])
            child = deepcopy(child_record.response) if child_record else deepcopy(response)
            child.update(waiting, **{f'{kind}_action': deepcopy(root['dice_result'])})
            child['turn_state'] = public_combat_payload(public_state(combat, origin['actor_id']))
            if (child.get('target_state') or {}).get('target_id') == frame['target_id']:
                child['target_state'] = deepcopy(root.get('target_state'))
            if origin['key'] == key:
                if resumed:
                    child['narration'] = f'{child.get("narration", "")} {root["narration"]}'.strip()
                    attack = root.get('attack')
                    if attack:
                        child['dice_result'] = {**(child.get('dice_result') or {}), 'attack': deepcopy(attack)}
                        rolls = [attack['d20']] + ([attack['other_roll']] if attack.get('other_roll') is not None else [])
                        child['dice_roll'] = {'faces': 20, 'result': attack['d20'], 'rolls': rolls,
                            'count': len(rolls), 'label': f'{label}攻击'}
                response = child
            remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
                actor_id=origin['actor_id'], payload=origin['payload'], response=child)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(action='reaction',
        actor_id=req.character_id, narration=response.get('narration'), reaction_type=req.reaction_type,
        reaction_prompt=prompt, reaction_effect=response.get('reaction_effect'), dice_result=response.get('dice_result'),
        **{f'{kind}_action': root['dice_result']}, combat=snapshot, combat_over=over, outcome=outcome,
        target_state=root.get('target_state'),
        **{field: start[field] for field in ('next_turn_index', 'round_number', 'turn_start_hazard',
            'turn_start_recovery', 'turn_start_hazard_log', 'expired_ready_action', 'ready_action_expired_log',
            'confusion_turn', 'pending_save', 'awaiting_attack', 'pending_damage', 'pending_defense') if field in start}), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)
