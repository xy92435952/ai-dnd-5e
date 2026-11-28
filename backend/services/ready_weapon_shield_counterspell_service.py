"""Bind a paid Shield to the original weapon roll and paused movement."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_movement_precision_service import FRAME
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.movement_rebuke_parent_service import chain, snapshot


KIND = 'ready_weapon_hit'
FLAG = 'ready_weapon_shield_counterspell'


def opportunity_ai_origin(combat, owner_id):
    from services.combat_death_save_service import turn_token

    combat_id, token = str(combat.id), turn_token(combat)
    return {'key': f'ai-enemy-opportunity-shield-origin:{combat_id}:{token}', 'actor_id': owner_id,
        'payload': {'combat_id': combat_id, 'expected_turn_token': token}}


def require_opportunity_ai_receipt(session, combat, owner_id):
    origin = opportunity_ai_origin(combat, owner_id)
    _require_movement_receipts(session, str(combat.id), [origin])


def _opportunity_origin(combat, actor_id, attack, target_id):
    from api.combat.schemas import ReactionRequest
    from services.combat_reaction_command_service import reaction_command_payload

    context = attack['context']
    origin = context.get('opportunity_origin')
    if context.get('opportunity_automatic') is True and origin is None:
        return None
    try:
        request = ReactionRequest.model_validate((origin or {}).get('payload'))
    except ValueError as exc:
        raise HTTPException(409, '借机攻击缺少真人的原接受回执，请刷新。') from exc
    event_id = request.pending_reaction_id or ''
    if (origin.get('actor_id') != actor_id or request.character_id != actor_id
            or request.combat_id != str(combat.id) or request.reaction_type != 'opportunity_attack'
            or request.target_id not in (None, str(target_id)) or not event_id.startswith('opportunity-trigger:')
            or origin.get('key') != f'reaction:{event_id}' or origin['payload'] != reaction_command_payload(request)):
        raise HTTPException(409, '借机攻击的原接受回执已改变，请刷新。')
    return deepcopy(origin)


def capture_parent(session, combat, actor_id, attack, target_id, *, bind_attack_receipts=False, sweep=False):
    from api.combat.schemas import MoveRequest
    from services.combat_evasive_service import move_command_payload

    owner, depth = attack['movement_owner_id'], attack.get('movement_depth', 0)
    parent = movement_frame(combat, owner) or {}
    opportunity = attack.get('source') == 'opportunity'
    phase = 'opportunity' if opportunity else 'ready'
    entries = ([row['result'] for row in parent.get('opportunities', [])] if opportunity
        else parent.get('ready_actions') or [])
    if (parent.get('depth', 0) != depth or parent.get('phase') != phase
            or not entries or bool(entries[-1].get('awaiting_attack')) == sweep
            or str(entries[-1].get('actor_id')) != actor_id or str(entries[-1].get('target_id')) != str(target_id)):
        raise HTTPException(409, '原移动攻击的等待已改变，请刷新。')
    origins = {}
    if opportunity:
        if owner != str(target_id) or depth != 0 or parent.get('kind') is not None:
            raise HTTPException(409, '本次借机攻击的原移动已改变，请刷新。')
        direct_origin = _opportunity_origin(combat, actor_id, attack, target_id)
        if direct_origin is not None:
            _require_movement_receipts(session, str(combat.id), [direct_origin])
            origins[direct_origin['key']] = direct_origin
    for movement_owner, movement in chain(combat, owner, depth):
        source = movement.get('source') or {}
        if movement.get('kind') == 'shove':
            from services.combat_shove_ready_service import shove_ready_origin

            origin = shove_ready_origin(session, combat, movement)
            origins[origin['key']] = origin
        if bind_attack_receipts and movement.get('kind') == 'pushing' and source.get('kind') == 'pushing':
            from services.combat_active_aftermath_service import FRAME as AFTERMATH

            attack_id = source['pending_attack_id']
            key = f'damage:{attack_id}'
            origins[key] = {'key': key, 'actor_id': source['owner_id'], 'payload': {'pending_attack_id': attack_id}}
            aftermath = get_turn_state(combat, source['owner_id']).get(AFTERMATH) or {}
            for origin in aftermath.get('receipts', []):
                origins[origin['key']] = deepcopy(origin)
        if (bind_attack_receipts and movement.get('kind') == 'reaction' and source.get('kind') == 'maneuver'
                and not (source.get('prompt') or {}).get('ai_attack_followup')):
            for origin in _maneuver_parent_receipts(combat, movement_owner, movement):
                origins[origin['key']] = origin
        if (bind_attack_receipts and movement.get('kind') == 'area_push' and source.get('family') == 'area'
                and (movement.get('pending') or {}).get('area_roll_origin')):
            for origin in _area_weapon_parent_receipts(combat, movement_owner, movement):
                origins[origin['key']] = origin
        if movement.get('kind') is None:
            move = MoveRequest(**movement['request'])
            if move.request_id:
                key = f'move:{move.request_id}'
                origins[key] = {'key': key, 'actor_id': movement_owner, 'payload': move_command_payload(move)}
            elif opportunity:
                raise HTTPException(409, '借机攻击缺少原移动回执，请刷新。')
        for origin in [*movement.get('child_receipts', []), *movement.get('protection_receipts', []),
                *movement.get('bound_parent_receipts', [])]:
            origins[origin['key']] = deepcopy(origin)
    saved = {'parent_id': actor_id, 'parent_frame': deepcopy(attack),
        'movement_owner_id': owner, 'movement_depth': depth,
        'movement_parent': snapshot(combat, owner, depth), 'movement_receipts': list(origins.values())}
    _require_movement_receipts(session, str(combat.id), saved['movement_receipts'])
    return saved


def _require_movement_receipts(session, combat_id, origins):
    for origin in origins:
        receipt = combat_receipt(session, origin['key'])
        if (receipt is None or receipt.response is None or receipt.combat_id != combat_id
                or receipt.actor_character_id != str(origin['actor_id'])
                or receipt.fingerprint != combat_command_fingerprint(origin['payload'])):
            raise HTTPException(409, '原准备攻击或移动回执已改变，请刷新。')


def _maneuver_parent_receipts(combat, owner, frame, *, ai=False):
    from pydantic import ValidationError
    from api.combat.schemas import ReactionRequest
    from services.combat_death_save_service import turn_token
    from services.combat_reaction_command_service import reaction_command_payload

    source = frame.get('source') or {}
    prompt = source.get('prompt') or {}
    try:
        request = ReactionRequest.model_validate(source.get('request'))
    except ValidationError as exc:
        raise HTTPException(409, '机动攻击的原移动请求已改变，请刷新。') from exc
    attack_id = prompt.get('pending_attack_id')
    choice_id = f'maneuver_move_{attack_id}'
    if (not attack_id or not prompt.get('source_id') or bool(prompt.get('ai_attack_followup')) != ai
            or prompt.get('movement_owner_id') is not None or frame.get('protected_target_id') != prompt.get('target_id')
            or str(owner) != request.character_id or str(owner) != prompt.get('reactor_character_id')
            or prompt.get('combat_id') != str(combat.id) or request.combat_id != str(combat.id)
            or prompt.get('session_id') != str(combat.session_id) or prompt.get('turn_token') != turn_token(combat)
            or request.reaction_type != 'maneuver_move' or request.pending_reaction_id != choice_id
            or prompt.get('pending_reaction_id') != choice_id or request.target_id not in {None, prompt.get('target_id')}):
        raise HTTPException(409, '机动攻击的原伤害或移动已经改变，请刷新。')
    return [
        {'key': f'damage:{attack_id}', 'actor_id': prompt['source_id'], 'payload': {'pending_attack_id': attack_id}},
        {'key': f'reaction:{choice_id}', 'actor_id': str(owner), 'payload': reaction_command_payload(request)},
    ]


def require_maneuver_parent_receipts(session, combat, owner, frame):
    _require_movement_receipts(session, str(combat.id), _maneuver_parent_receipts(combat, owner, frame))


def _area_weapon_roll_origin(combat, caster_id, pending):
    from services.combat_death_save_service import turn_token

    from services.combat_pending_spell_service import spell_proposal_turn_token

    origin = pending.get('area_roll_origin') or {}
    payload = origin.get('payload') or {}
    request_id = payload.get('request_id')
    if (not request_id or origin.get('key') != f'spell-roll:{request_id}'
            or payload.get('caster_id') != caster_id or payload.get('combat_id') != str(combat.id)
            or payload.get('expected_turn_token') != spell_proposal_turn_token(pending)
            or pending.get('combat_id') != str(combat.id) or pending.get('turn_token') != turn_token(combat)
            or (pending.get('area_plan') or {}).get('kind') != 'thunderwave'
            or not pending.get('pending_spell_id')):
        raise HTTPException(409, '雷鸣波的原准备施法请求已改变，请刷新。')
    return {'key': origin['key'], 'actor_id': caster_id, 'payload': deepcopy(payload)}


def require_area_weapon_roll_receipt(session, combat, caster_id, pending):
    from services.combat_pending_spell_service import spell_proposal_id

    origin = _area_weapon_roll_origin(combat, caster_id, pending)
    _require_movement_receipts(session, str(combat.id), [origin])
    receipt = combat_receipt(session, origin['key'])
    if (receipt.response.get('action') != 'spell_roll'
            or receipt.response.get('pending_spell_id') != spell_proposal_id(pending)):
        raise HTTPException(409, '雷鸣波的原准备施法回执已改变，请刷新。')
    return origin


def _area_weapon_parent_receipts(combat, owner, frame):
    from services.movement_rebuke_parent_service import area_spell_snapshot

    area_spell_snapshot(combat, owner, frame)
    pending = frame['pending']
    caster_id = frame['source']['caster_id']
    confirm = frame['cast_state'].get('origin') or {}
    spell_id = pending['pending_spell_id']
    key = f'spell-confirm:{spell_id}'
    payload = confirm.get('payload') or {}
    if (confirm.get('source') != 'spell_confirm' or confirm.get('receipt_key') != key
            or confirm.get('pending_spell_id') != spell_id or payload.get('pending_spell_id') != spell_id
            or payload != pending.get('confirmation_payload')):
        raise HTTPException(409, '雷鸣波的原确认施法请求已改变，请刷新。')
    return [_area_weapon_roll_origin(combat, caster_id, pending),
        {'key': key, 'actor_id': caster_id, 'payload': deepcopy(payload)}]


def require_area_weapon_parent_receipts(session, combat, owner, frame):
    origins = _area_weapon_parent_receipts(combat, owner, frame)
    _require_movement_receipts(session, str(combat.id), [*origins, *frame.get('bound_parent_receipts', [])])
    from services.combat_pending_spell_service import spell_proposal_id

    roll, confirm = (combat_receipt(session, origin['key']).response for origin in origins)
    if (roll.get('action') != 'spell_roll' or roll.get('pending_spell_id') != spell_proposal_id(frame['pending'])
            or not confirm.get('pending_movement')):
        raise HTTPException(409, '雷鸣波的原施法或推离回执已改变，请刷新。')


def require_parent_receipts(session, window):
    _require_movement_receipts(session, window.combat_id, window.cast_state['movement_receipts'])


def parent_matches(combat, window):
    return _matches(combat, window)


def _matches(combat, window, *, absent=()):
    context, incoming = window.cast_state, window.pending_snapshot
    actor_id, owner = context.get('parent_id'), context.get('movement_owner_id')
    if (not actor_id or not owner or incoming.get('movement_hit_confirmation') != actor_id
            or incoming.get('movement_owner_id') != owner
            or get_turn_state(combat, actor_id).get(FRAME) != context.get('parent_frame')):
        return False
    return movement_matches(combat, context, absent=absent)


def movement_matches(combat, context, *, absent=()):
    owner, depth = context['movement_owner_id'], context['movement_depth']
    parent = movement_frame(combat, owner)
    if not parent or parent.get('depth', 0) != depth:
        return False
    saved = context['movement_parent']
    try:
        current = snapshot(combat, owner, depth)
    except (HTTPException, KeyError):
        return False
    # A paid cancellation can keep the exact route even when Banishment has
    # removed an original participant's grid position.
    previous_positions = {(frame['owner_id'], frame['depth']): frame['position'] for frame in saved['frames']}
    for frame in current['frames']:
        if frame['owner_id'] in absent and frame['position'] is None:
            frame['position'] = previous_positions.get((frame['owner_id'], frame['depth']))
    return current == saved


async def owns_defense_request(db, session, combat, state, req):
    incoming = state.get('pending_attack_reaction') or {}
    if (incoming.get('movement_hit_confirmation') and incoming.get('pending_reaction_id') == req.pending_reaction_id
            and req.reaction_type == 'shield'):
        from services.combat_incoming_attack_service import incoming_attack_absent
        defender = await db.get(Character, req.character_id)
        return bool(defender and not await incoming_attack_absent(db, session, defender, incoming, combat=combat))
    from services.instant_counterspell_service import windows
    counter = state.get('pending_spell_reaction') or {}
    window = windows(session).get(counter.get('instant_spell_id'))
    return bool(window and counter.get('pending_reaction_id') == req.pending_reaction_id
        and window.cast_state.get('parent_kind') == KIND)


def _response(combat, window, *, prompt, effect, waiting):
    return {'action': 'reaction', 'actor_id': window.caster_id,
        'reaction_type': 'shield', 'pending_reaction_id': window.pending_snapshot['pending_reaction_id'],
        'reaction_resolved': not waiting, 'pending_movement': waiting,
        'pending_counterspell': waiting, 'pending_defense': waiting,
        'reaction_prompt': prompt, 'reaction_effect': effect, 'combat_id': str(combat.id),
        'narration': ('护盾术已支付，等待反制。准备攻击与原移动仍暂停。' if waiting else
            '原准备攻击或移动已改变，结束护盾术反制等待，保留已付资源。')}


async def _resume_parent(db, session, combat, window, callback):
    from api.combat.schemas import ReactionRequest
    from services.combat_move_continuation_service import finish_movement_reaction

    context = window.cast_state
    origin = context['origin']
    request = ReactionRequest(**origin['payload'])
    response = await finish_movement_reaction(db, session_id=str(session.id), req=request,
        user_id=session.host_user_id or session.user_id, resolve_reaction=callback,
        saved_defense_owner=context['movement_owner_id'])
    # Use the unprojected saved response for the actual current user's boundary.
    record = combat_receipt(session, origin['receipt_key'])
    return deepcopy(record.response) if record and record.response is not None else response


def _choice_origins(window):
    return [{'key': f'reaction:{choice["event_id"]}', 'actor_id': choice['actor_id'],
        'payload': choice['payload']} for choice in window.choices]


def _track_counter_choices(combat, window):
    context = window.cast_state
    owner = context['movement_owner_id']
    frame = movement_frame(combat, owner, context['movement_depth'])
    if frame and window.choices:
        origins = [*frame.get('child_receipts', []), *_choice_origins(window)]
        frame['child_receipts'] = list({origin['key']: origin for origin in origins}.values())
        save_movement_frame(combat, owner, frame)


async def wait_ready_weapon_shield(db, session, combat, window, *, prompt, effect):
    response = _response(combat, window, prompt=prompt, effect=effect, waiting=True)

    async def waiting(_session_id, _request, _db, _user_id):
        return deepcopy(response)

    saved = await _resume_parent(db, session, combat, window, waiting)
    saved.update(pending_counterspell=True, pending_defense=True, pending_movement=True, reaction_prompt=prompt)
    _track_counter_choices(combat, window)
    return saved, CombatUpdate(**saved)


async def _recover_departed_parent(db, session, combat, window):
    from services.combat_banishment_service import is_banished

    context = window.cast_state
    actors = [await db.get(Character, actor_id) for actor_id in (window.caster_id, context['parent_id'])]
    if any(actor is None or str(actor.session_id) != str(session.id) for actor in actors):
        return False
    absent = {str(actor.id) for actor in actors if is_banished(actor)}
    if not absent or not _matches(combat, window, absent=absent):
        return False
    require_parent_receipts(session, window)
    owner = context['movement_owner_id']
    if owner in absent and (combat.entity_positions or {}).get(owner) is None:
        frame = movement_frame(combat, owner, context['movement_depth'])
        frame['banished_during_ready'] = True
        save_movement_frame(combat, owner, frame)
    return True


def _close_parent(db, session, combat, window, *, sweeping=None):
    from services.combat_movement_frame_service import take_movement_frame
    from services.combat_ready_trigger_service import clear_ready_trigger
    from services.state_revision_service import combat_revision_after_commit

    context = window.cast_state
    actor_id = context['parent_id']
    clear_ready_trigger(combat, actor_id)
    state = get_turn_state(combat, actor_id)
    state.pop(FRAME, None)
    state.pop('ready_action', None)
    save_turn_state(combat, actor_id, state)
    take_movement_frame(combat, context['movement_owner_id'], context['movement_depth'])

    revision = combat_revision_after_commit(db, session)
    ended = {'pending_movement': False, 'awaiting_attack': False, 'reaction_prompt': None,
        'pending_counterspell': False, 'pending_defense': False, 'pending_damage': False,
        'pending_save': False, 'combat': None, 'combat_over': True, 'combat_revision': revision}
    origins = [*context['movement_receipts'], *_choice_origins(window)]
    for origin in origins:
        record = combat_receipt(session, origin['key'])
        if (not record or not record.response or record.combat_id != window.combat_id
                or record.actor_character_id != str(origin['actor_id'])
                or record.fingerprint != combat_command_fingerprint(origin['payload'])
                or not record.response.get('pending_movement')):
            continue
        response = {**deepcopy(record.response), **ended}
        movement = response.get('movement_result')
        if isinstance(movement, dict):
            movement.update(ended)
        for view in (response, movement or {}):
            attacks = view.get('ready_action_results') or []
            if sweeping is not None:
                for attack in [*attacks, *(view.get('opportunity_attacks') or [])]:
                    saved = attack.get('sweeping_attack') or {}
                    if (attack.get('actor_id') == context['parent_id'] and saved.get('awaiting_damage')
                            and saved.get('target_id') == sweeping['target_id']
                            and saved.get('damage_roll') == sweeping['damage_roll']):
                        attack['sweeping_attack'] = deepcopy(sweeping)
            for attack in attacks:
                if attack.get('awaiting_attack') and attack.get('actor_id') == context['parent_id']:
                    attack.update(awaiting_attack=False, cancelled=True, damage=0, cancellation_reason='combat_closed')
                    attack.pop('reaction_prompt', None)
                    if isinstance(attack.get('attack_result'), dict):
                        attack['attack_result'].update(hit=False, cancelled=True)
        remember_combat_response(session, key=origin['key'], combat_id=window.combat_id,
            actor_id=origin['actor_id'], payload=origin['payload'], response=response,
            follow_spell_receipt=record.follow_spell_receipt)


async def continue_ready_weapon_shield(db, session, combat, window, *, paid_defense, valid):
    closing = bool(window.cast_state.get('closing_combat') or not session.combat_active)
    if not valid and (closing or not await _recover_departed_parent(db, session, combat, window)):
        effect = paid_defense['effect']
        if closing and parent_matches(combat, window):
            _close_parent(db, session, combat, window)
            effect = {**effect, 'cancellation_reason': 'combat_closed'}
        response = _response(combat, window, prompt=None, effect=effect, waiting=False)
        response.update(combat_over=closing)
        return response, CombatUpdate(**response)

    async def resume_paid(_session_id, request, _db, _user_id):
        from services.combat_ready_hit_maneuver_service import resolve_ready_hit_confirmation
        defender = await db.get(Character, window.caster_id)
        state = get_turn_state(combat, window.caster_id)
        state['pending_attack_reaction'] = deepcopy(window.pending_snapshot)
        save_turn_state(combat, window.caster_id, state)
        return await resolve_ready_hit_confirmation(db, session=session, combat=combat,
            character=defender, req=request, paid_defense=paid_defense)

    response = await _resume_parent(db, session, combat, window, resume_paid)
    movement = response.get('movement_result') or {}
    response.update(pending_counterspell=bool(movement.get('pending_counterspell')),
        pending_defense=bool(movement.get('pending_defense')))
    if response.get('pending_movement'):
        _track_counter_choices(combat, window)
    return response, CombatUpdate(**response)
