"""Saved world-arrival damage uses existing saves, resistance and concentration."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.state_revision_service import commit_revisioned
from services.world_banishment_return_service import journal, save_event, save_target
from services.exploration_reaction_service import (
    pending_exploration_reaction, persist_pending_exploration_reaction,
    clear_pending_exploration_reaction, project_saved_exploration_response,
)

PARENT = '_world_banishment_return'


def _bind_prompt(session, event):
    prompt = pending_exploration_reaction(session)
    if not prompt:
        raise HTTPException(409, '返场后果的原选择缺失，请保留存档。')
    prompt = {**prompt, PARENT: event['id']}
    persist_pending_exploration_reaction(session, prompt)
    event.update(phase='awaiting_choice', waiting_prompt_id=prompt['id'])
    save_event(session, event)


async def start_return_hazard(db, session, event, target):
    hazard = event['hazard']
    if not hazard:
        event['phase'] = 'completed'
        save_event(session, event)
        db.add(GameLog(session_id=session.id, role='system', log_type='narrative',
            content=f'{target.get("name", "目标") if isinstance(target, dict) else target.name}已返回原地点。'))
        return
    from services.combat_hazard_service import resolve_hazard_entity_save
    from services.indomitable_service import can_reroll_save, build_indomitable_prompt
    from services.character_control_service import is_ai_controlled, character_operator
    if isinstance(target, dict):
        await _apply(db, session, event, target)
        return
    event['save'] = resolve_hazard_entity_save(target, hazard, session=session)
    if event['save'] and not is_ai_controlled(session, target) and can_reroll_save(target, event['save']):
        common = build_indomitable_prompt(target, SimpleNamespace(id='exploration'), event['save'],
            context=f'返场：{hazard["label"]}', continuation='world_banishment_return')
        prompt = {key: value for key, value in common.items() if key not in {'combat_id', 'pending_reaction_id'}}
        prompt.update(id=f'explore:world-return:{uuid4()}', type='indomitable',
            save_kind='world_banishment_hazard', reactor_user_id=await character_operator(db, session, target),
            reactor_character_name=target.name, target_character_id=str(target.id), target_character_name=target.name,
            trigger_actor_user_id=event['trigger_user_id'], can_decline=True, **{PARENT: event['id']})
        persist_pending_exploration_reaction(session, prompt)
        _bind_prompt(session, event)
        return
    await _apply(db, session, event, target)


async def _apply(db, session, event, target):
    from services.combat_hazard_service import apply_hazard_damage_to_character, apply_hazard_damage_to_enemy
    from services.combat_banishment_return_hazard_service import public_return_hazard
    if event.get('result'):
        raise HTTPException(409, '这次返场伤害已有结果，不能再次执行。')
    if not isinstance(target, dict) and not event.get('absorb_resolved'):
        from services.world_banishment_return_absorb import offer_world_return_absorb
        prompt = await offer_world_return_absorb(db, session, event, target)
        if prompt:
            persist_pending_exploration_reaction(session, prompt)
            _bind_prompt(session, event)
            return
    if isinstance(target, dict):
        result = apply_hazard_damage_to_enemy(target, event['hazard'])
    else:
        result = apply_hazard_damage_to_character(target, event['hazard'], saving_throw=event.get('save'), session=session)
    if event.get('landed_position') and result['final_damage'] and not result.get('dead'):
        conditions = list(target.get('conditions') or []) if isinstance(target, dict) else list(target.conditions or [])
        if 'prone' not in conditions:
            conditions.append('prone')
        if isinstance(target, dict):
            target['conditions'] = conditions
        else:
            target.conditions = conditions
        result['conditions'] = conditions
    if event.get('absorb_elements'):
        result['absorb_elements'] = deepcopy(event['absorb_elements'])
    event['result'] = public_return_hazard(result)
    if event.get('absorb_elements') and event['result'].get('absorb_elements'):
        event['result']['absorb_elements'].update({key: deepcopy(event['absorb_elements'][key])
            for key in ('outcome', 'counterspelled', 'cancelled') if key in event['absorb_elements']})
    event['phase'] = 'applying'
    save_event(session, event)
    save_target(session, event['key'], event['target_id'], target)
    if isinstance(target, dict):
        from services.combat_enemy_damage_service import apply_enemy_injury
        await apply_enemy_injury(db, session=session, enemy=target,
            enemies=list((session.game_state or {}).get('enemies') or []),
            damage=result['damage_result']['damage'], injury=result['damage_result'], roll_damage_save_for_injury=True)
        prompt = None
    else:
        from services.exploration_concentration_service import check_exploration_damage
        prompt, log = await check_exploration_damage(db, session, target, result['final_damage'],
            actor_user_id=event['trigger_user_id'])
        if log:
            db.add(log)
    save_target(session, event['key'], event['target_id'], target)
    if prompt:
        _bind_prompt(session, event)
    else:
        event['phase'] = 'completed'
        event.pop('waiting_prompt_id', None)
        save_event(session, event)
    name = target.get('name', '目标') if isinstance(target, dict) else target.name
    absorption = event.get('absorb_elements') or {}
    absorption_text = f'（吸收元素 · {absorption["slot_level"]}环）' if absorption.get('slot_level') else ''
    if absorption.get('counterspelled'):
        absorption_text = absorption_text[:-1] + '，已被反制）'
    db.add(GameLog(session_id=session.id, role='system', log_type='narrative',
        content=f'{name}已返回原地点，返场危险造成{result["final_damage"]}点伤害{absorption_text}。',
        dice_result={key: value for key, value in event['result'].items() if key not in {'cell', 'position'}}))


def _response(session, event, target, *, kind, action):
    from api.deps import char_brief
    prompt = deepcopy(pending_exploration_reaction(session))
    response = {'type': 'exploration_reaction',
        'narrative': '原返场后果已保存。' if prompt else '原返场后果已结算。',
        'reaction_type': kind, 'action': action, 'exploration_reaction_prompt': prompt,
        'target_state': None if isinstance(target, dict) else char_brief(target),
        'player_choices': [], 'needs_check': {'required': False},
        'pending_damage': bool(prompt and not event.get('result')),
        'pending_counterspell': bool(prompt and (prompt.get('_world_absorb_counterspell')
            or prompt.get('_exploration_feather_fall_counterspell'))),
        'pending_concentration': bool(prompt and prompt.get('save_kind') == 'concentration')}
    if kind == 'absorb_elements':
        response['reaction_effect'] = deepcopy(event.get('absorb_elements') or {})
    return response


def _sync_receipts(session, event, response):
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    state = read_gameplay_state(session)
    for identity in event.get('reaction_ids') or []:
        receipt = state.adjudication.reactions.get(identity)
        if receipt:
            for field in ('narrative', 'target_state', 'exploration_reaction_prompt',
                          'pending_damage', 'pending_counterspell', 'pending_concentration'):
                receipt['response'][field] = deepcopy(response[field])
            if receipt.get('reaction_type') == 'absorb_elements':
                receipt['response']['reaction_effect'] = deepcopy(event.get('absorb_elements') or {})
            if effect := (event.get('fall_effects') or {}).get(identity):
                receipt['response']['reaction_effect'] = deepcopy(effect)
    for takeover in state.adjudication.takeovers.values():
        if takeover.get('pending_reaction_id') in (event.get('reaction_ids') or []):
            prompt = response['exploration_reaction_prompt']
            takeover.update(phase='pending' if prompt else 'completed', response=deepcopy(response),
                pending_reaction_id=prompt['id'] if prompt else None)
    write_gameplay_state(session, state)


async def finish_world_return_absorption(db, session, event, target, *, outcome, user_id):
    """Finish the paid child inside its caller's transaction, never commit here."""
    from services.world_banishment_return_absorb import settle_world_return_absorb
    if event.get('absorb_resolved') or event.get('result'):
        raise HTTPException(409, '原返场伤害已结算，请恢复原命令回执。')
    effect = settle_world_return_absorb(session, event, target, outcome=outcome)
    event.update(absorb_resolved=True, absorb_elements=effect)
    clear_pending_exploration_reaction(session)
    await _apply(db, session, event, target)
    response = _response(session, event, target, kind='absorb_elements', action='absorb_elements')
    _sync_receipts(session, event, response)
    return response


async def resolve_world_return_reaction(db, session, target, pending, req, user_id, *,
                                        before_commit=None, reactor=None, automatic=False):
    from services.world_banishment_return_fall import FALL_PARENT, advance_world_return_fall_choice
    if pending.get(FALL_PARENT):
        if reactor is None:
            raise HTTPException(409, '原返场羽落窗缺少实际施法者。')
        event, kind = await advance_world_return_fall_choice(
            db, session, target, reactor, pending, req, automatic=automatic)
        return await _finish_world_return_receipt(db, session, event, target, reactor, pending, req,
            user_id, kind=kind, before_commit=before_commit, world_fall=True, automatic=automatic)
    event = journal(session)['events'].get(pending[PARENT])
    is_absorption = pending.get('type') == 'absorb_elements'
    choices = {'absorb_elements', 'decline'} if is_absorption else {'indomitable', 'decline'}
    if (not event or event['phase'] != 'awaiting_choice' or event.get('waiting_prompt_id') != pending['id']
            or event['target_id'] != str(target.id) or req.prompt_id != pending['id']
            or req.reaction_type not in choices):
        raise HTTPException(409, '请恢复原返场选择，不能更改其来源或目标。')
    if is_absorption:
        from services.world_banishment_return_absorb import resolve_world_return_absorb
        effect = await resolve_world_return_absorb(db, session, event, target, pending, req)
        event['absorb_elements'] = deepcopy(effect)
        clear_pending_exploration_reaction(session)
        if req.reaction_type == 'absorb_elements':
            from services.world_banishment_absorb_counterspell import stage_world_return_absorption
            save_event(session, event)
            prompt = await stage_world_return_absorption(db, session, event, target, user_id=user_id)
            if prompt:
                persist_pending_exploration_reaction(session, prompt)
                _bind_prompt(session, event)
            else:
                await finish_world_return_absorption(db, session, event, target,
                    outcome=event['absorb_counter_outcome'], user_id=user_id)
        else:
            event['absorb_resolved'] = True
            await _apply(db, session, event, target)
    elif pending.get('save_kind') == 'concentration':
        from services.exploration_concentration_service import resolve_exploration_concentration
        log = await resolve_exploration_concentration(db, session, target, pending, req)
        db.add(log)
        event.update(phase='completed')
        event.pop('waiting_prompt_id', None)
        save_target(session, event['key'], event['target_id'], target)
        save_event(session, event)
    else:
        if req.reaction_type == 'indomitable':
            from services.indomitable_service import reroll_failed_save
            event['save'] = reroll_failed_save(target, event['save'], reroll_die=req.indomitable_die)
        clear_pending_exploration_reaction(session)
        await _apply(db, session, event, target)
    return await _finish_world_return_receipt(db, session, event, target, target, pending, req,
        user_id, kind='absorb_elements' if is_absorption else 'indomitable', before_commit=before_commit)


async def _finish_world_return_receipt(db, session, event, target, reactor, pending, req, user_id,
                                       *, kind, before_commit, world_fall=False, automatic=False):
    # The private receipt stores canonical ancestry before viewer projection.
    from api.deps import broadcast_to_session
    response = _response(session, event, target, kind=kind, action=req.reaction_type)
    if effect := (event.get('fall_effects') or {}).get(pending['id']):
        response['reaction_effect'] = deepcopy(effect)
    previous_choices = list(event.get('reaction_ids') or [])
    event['reaction_ids'] = [*previous_choices, pending['id']]
    save_event(session, event)
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    state = read_gameplay_state(session)
    state.adjudication.reactions[pending['id']] = {'character_id': str(reactor.id),
        'reaction_type': req.reaction_type, 'indomitable_die': req.indomitable_die,
        'spell_slot_level': getattr(req, 'spell_slot_level', None), 'response': deepcopy(response),
        **({'choice_payload': req.model_dump()} if world_fall or getattr(req, 'metamagic', None)
            or getattr(req, 'absorb_elements_source', None) else {}),
        **({'target_ids': deepcopy(req.target_ids)} if world_fall else {}),
        **({'automatic_counterspell': True} if automatic
            and pending.get('_exploration_feather_fall_counterspell') else {})}
    write_gameplay_state(session, state)
    _sync_receipts(session, event, response)
    projected = project_saved_exploration_response(session, response, viewer_user_id=user_id)
    if before_commit:
        await before_commit(projected)
    if automatic:
        return projected
    await commit_revisioned(db, session, session_changed=True, combat_changed=False)
    from schemas.ws_events import GameplayUpdated
    await broadcast_to_session(session, GameplayUpdated(reason='world_banishment_return').with_revisions(
        session_revision=session.session_revision, combat_revision=session.combat_revision))
    return projected
