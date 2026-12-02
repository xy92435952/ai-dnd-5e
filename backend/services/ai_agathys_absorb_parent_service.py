"""Keep the original paid NPC hit across its Armor of Agathys retaliation."""
from copy import deepcopy

from fastapi import HTTPException

from services.ai_counterspell_service import identity
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state

FLAG = 'enemy_agathys_absorb_counterspell'
_MISMATCH = '原艾嘉西斯之铠的攻击或反制回执已改变，请刷新。'


def _origin(combat_id, token):
    return {'combat_id': combat_id, 'expected_turn_token': token}


def _frame(combat, attacker_id):
    state = get_turn_state(combat, attacker_id)
    return state, state.get('ai_attack_continuation') or {}


def _checks(summary, settled):
    check = settled.get('concentration_check')
    if check and check not in summary['concentration_checks']:
        summary['concentration_checks'].append(deepcopy(check))


def _settle_summary(summary, settled):
    if not summary.get('paid_hit'):
        damage = settled['damage']
        summary['damage'] += damage
        summary['narrations'].append(f"{summary['actor_name']}的已付攻击造成{damage}点伤害。")
        summary['paid_hit'] = True
    target = settled['target_state']
    summary['target_state'] = deepcopy(target)
    summary['target_new_hp'] = target['hp_current']
    _checks(summary, settled)


def agathys_wait_fields(prompt):
    return ({'pending_counterspell': True, 'pending_defense': True, 'pending_damage': True}
        if (prompt or {}).get(FLAG) else {})


def _root_wait(root, prompt):
    from services.combat_ai_weapon_control_save_service import is_weapon_control_prompt
    weapon_save = is_weapon_control_prompt(prompt)
    root.update(reaction_prompt=deepcopy(prompt), player_can_react=bool(prompt),
        pending_counterspell=bool((prompt or {}).get('instant_spell_id')),
        pending_defense=bool((prompt or {}).get(FLAG)),
        pending_damage=bool((prompt or {}).get(FLAG)),
        pending_save=weapon_save or (prompt or {}).get('trigger') == 'failed_saving_throw')
    if weapon_save or 'pending_after_damage' in root:
        root['pending_after_damage'] = weapon_save


def _parent_summary_response(combat, summary, *, prior=None):
    if prior:
        result = deepcopy(prior)
    else:
        from services.rebuke_counterspell_service import _public_attack

        result = _public_attack(combat, summary)
    result.update({field: deepcopy(summary[field]) for field in (
        'actor_id', 'target_id', 'target_new_hp', 'damage', 'attack_result', 'target_state', 'concentration_checks')})
    result['concentration_check'] = next(reversed(result['concentration_checks']), None)
    return result


def _binding(frame, snapshot, spell_id):
    return {'spell_id': spell_id, 'attack_id': snapshot['attack_id'],
        'attacks_completed': frame['attacks_completed'], 'total_attacks': frame['total_attacks'],
        'summary_fingerprint': combat_command_fingerprint(frame['incoming_summary'])}


def bind_paid_agathys_parent(session, combat, prompt, *, settled=None, continuation_origin=None):
    """Attach the paid attack and optional defender decision after both are stored."""
    prompt = prompt or {}
    if not prompt.get(FLAG):
        # Automatic resistance still needs the same paid attack when a before-hit
        # defense was decided by a different request.
        retaliation = ((settled or {}).get('target_state') or {}).get('retaliation') or {}
        if not (continuation_origin and retaliation.get('enemy_absorption')):
            return
        attacker_id, defender_id = str(retaliation['target_id']), str(retaliation['defender_id'])
        token = turn_token(combat)
        actor, frame = _frame(combat, attacker_id)
        summary = frame.get('incoming_summary')
        if (not summary or str(frame.get('target_id')) != defender_id
                or actor.get('ai_start_token') != token or not token.endswith(f':{attacker_id}')):
            raise HTTPException(409, _MISMATCH)
        _settle_summary(summary, settled)
        frame['return_summary'] = deepcopy(summary)
        frame['agathys_after_damage'] = {'defender_id': defender_id, 'child': deepcopy(continuation_origin)}
        save_turn_state(combat, attacker_id, actor)
        _remember_root(session, combat, attacker_id, token, summary, prompt)
        return

    from services.instant_counterspell_service import windows

    window = windows(session).get(prompt.get('instant_spell_id'))
    if window is None:
        raise HTTPException(409, _MISMATCH)
    snapshot = window.pending_snapshot
    attacker_id, defender_id, token = window.caster_id, snapshot['defender_id'], window.turn_token
    actor, frame = _frame(combat, attacker_id)
    summary = frame.get('incoming_summary')
    if (not summary or str(frame.get('target_id')) != defender_id
            or actor.get('ai_start_token') != token or turn_token(combat) != token
            or continuation_origin != snapshot['continuation_origin']):
        raise HTTPException(409, _MISMATCH)
    if settled:
        _settle_summary(summary, settled)
    frame['agathys_absorb'] = _binding(frame, snapshot, window.pending_spell_id)
    save_turn_state(combat, attacker_id, actor)
    _remember_root(session, combat, attacker_id, token, summary, prompt)


def bind_automatic_agathys_tail(combat, attacker_id):
    state, frame = _frame(combat, attacker_id)
    defender_id = frame.get('target_id')
    if defender_id and frame.get('incoming_summary'):
        frame['agathys_after_damage'] = {'defender_id': str(defender_id), 'child': None}
        frame['return_summary'] = deepcopy(frame['incoming_summary'])
        save_turn_state(combat, attacker_id, state)


def parent_matches(combat, window):
    try:
        snapshot = window.pending_snapshot
        state, frame = _frame(combat, window.caster_id)
        return (turn_token(combat) == window.turn_token and state.get('ai_start_token') == window.turn_token
            and str(frame.get('target_id')) == snapshot['defender_id']
            and frame['incoming_summary'].get('paid_hit') is True
            and frame['agathys_absorb'] == _binding(frame, snapshot, window.pending_spell_id))
    except (KeyError, TypeError, IndexError, AttributeError):
        return False


def _receipt(session, *, key, combat_id, actor_id, payload):
    record = combat_receipt(session, key)
    if (not record or record.combat_id != combat_id or record.actor_character_id != actor_id
            or record.fingerprint != combat_command_fingerprint(payload) or record.response is None):
        raise HTTPException(409, _MISMATCH)
    return record


def require_origin_receipt(session, combat, window):
    if not parent_matches(combat, window):
        raise HTTPException(409, _MISMATCH)
    snap = window.pending_snapshot
    _, frame = _frame(combat, window.caster_id)
    summary = frame['incoming_summary']
    root = _receipt(session, key=identity(window.combat_id, window.turn_token),
        combat_id=window.combat_id, actor_id=window.caster_id, payload=_origin(window.combat_id, window.turn_token)).response
    prompt = root.get('reaction_prompt') or {}
    if (not prompt.get(FLAG) or prompt.get('instant_spell_id') != window.pending_spell_id
            or any(root.get(field) != summary.get(field) for field in (
                'actor_id', 'target_id', 'target_new_hp', 'damage', 'attack_result', 'target_state'))):
        raise HTTPException(409, _MISMATCH)
    if origin := snap['continuation_origin']:
        child = _receipt(session, key=origin['key'], combat_id=window.combat_id,
            actor_id=snap['defender_id'], payload=origin['payload']).response
        injury = (child.get('reaction_effect') or {}).get('incoming_attack') or {}
        child_prompt = child.get('reaction_prompt') or {}
        if (injury.get('damage') != snap['settled']['damage'] or injury.get('target_state') != summary['target_state']
                or child_prompt.get('instant_spell_id') != window.pending_spell_id):
            raise HTTPException(409, _MISMATCH)


def _remember_root(session, combat, attacker_id, token, summary, prompt, *, over=False, outcome=None):
    combat_id = str(combat.id)
    key = identity(combat_id, token)
    old = combat_receipt(session, key)
    result = _parent_summary_response(combat, summary, prior=old.response if old else None)
    _root_wait(result, prompt)
    result.update(combat_over=over, outcome=outcome, ai_counter_complete=over,
        ai_turn_continues=not (prompt or over))
    remember_combat_response(session, key=key, combat_id=combat_id, actor_id=attacker_id,
        payload=_origin(combat_id, token), response=result)
    return result


def _refresh_defender_receipt(session, combat, defender_id, origin, summary, settled, prompt, *, over, outcome):
    if not origin:
        return
    combat_id = str(combat.id)
    original = _receipt(session, key=origin['key'], combat_id=combat_id,
        actor_id=defender_id, payload=origin['payload'])
    response = deepcopy(original.response)
    _root_wait(response, prompt)
    response.update(target_state=deepcopy(summary['target_state']), actor_state=deepcopy(summary['target_state']),
        concentration_check=summary['concentration_checks'][-1] if summary['concentration_checks'] else None,
        combat_over=over, outcome=outcome)
    for field in ('reaction_effect', 'dice_result', 'special_action'):
        if 'incoming_attack' in (response.get(field) or {}):
            injury = response[field]['incoming_attack']
            if settled is not None:
                injury.update({key: deepcopy(value) for key, value in settled.items() if key != 'reaction_prompt'})
            injury['target_state'] = deepcopy(summary['target_state'])
            injury['concentration_check'] = deepcopy(response['concentration_check'])
    remember_combat_response(session, key=origin['key'], combat_id=combat_id, actor_id=defender_id,
        payload=origin['payload'], response=response, follow_spell_receipt=original.follow_spell_receipt)


async def resume_paid_after_agathys(db, session, combat, window, *, settled, prompt):
    """Publish the paid retaliation while preserving the saved attack cursor."""
    from services.combat_banishment_return_ai_service import check_ai_outcome

    snap = window.pending_snapshot
    actor, frame = _frame(combat, window.caster_id)
    summary = frame['incoming_summary']
    origin = snap['continuation_origin']
    closing = bool(window.cast_state.get('closing_combat'))
    absorb_wait = bool((prompt or {}).get(FLAG))
    if settled is not None and not absorb_wait:
        _settle_summary(summary, settled)
    over, outcome = closing, None
    if settled is not None and not prompt and not closing:
        over, outcome = await check_ai_outcome(db, session, combat)
    if settled is not None and not (absorb_wait or over):
        frame.pop('agathys_absorb', None)
        frame['return_summary'] = deepcopy(summary)
        frame['agathys_after_damage'] = {'defender_id': snap['defender_id'], 'child': deepcopy(origin)}
        save_turn_state(combat, window.caster_id, actor)
    public = _remember_root(session, combat, window.caster_id, window.turn_token, summary, prompt,
        over=over, outcome=outcome)
    _refresh_defender_receipt(session, combat, snap['defender_id'], origin, summary, settled,
        prompt, over=over, outcome=outcome)
    retaliation = summary['target_state']['retaliation']
    return {**public, 'action': 'reaction',
        'reaction_effect': {'retaliation': deepcopy(retaliation), 'absorb_elements': deepcopy(retaliation.get('enemy_absorption'))}}


def refresh_paid_agathys_after_hit(session, combat, pending, defender_id, response):
    """Move an Agathys turn receipt past a later concentration or damage choice."""
    attacker_id = pending.get('attacker_id')
    state, frame = _frame(combat, attacker_id)
    aftermath = frame.get('incoming_after_damage') or frame.get('agathys_after_damage') or {}
    if aftermath.get('defender_id') != str(defender_id):
        return
    summary = frame['incoming_summary']
    target = response.get('target_state') or {}
    if str(target.get('target_id')) == str(defender_id):
        summary['target_state'].update(deepcopy(target))
        summary['target_new_hp'] = summary['target_state']['hp_current']
    _checks(summary, response)
    frame['return_summary'] = deepcopy(summary)
    save_turn_state(combat, attacker_id, state)
    _remember_root(session, combat, attacker_id, state['ai_start_token'], summary, response.get('reaction_prompt'),
        over=response.get('combat_over', False), outcome=response.get('outcome'))
    _refresh_defender_receipt(session, combat, str(defender_id), aftermath['child'], summary,
        None, response.get('reaction_prompt'), over=response.get('combat_over', False), outcome=response.get('outcome'))
