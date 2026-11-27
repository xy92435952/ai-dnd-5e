"""Stage and settle a trusted enemy's paid Feather Fall."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from models import GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.combat_command_service import combat_command_fingerprint
from services.combat_death_save_service import turn_token
from services.combat_feather_fall_service import (
    begin_combat_feather_fall, combat_feather_fall_option, finish_combat_feather_fall,
    prepare_combat_feather_fall, prepare_combat_feather_fall_group, require_combat_feather_fall_payment,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.feather_fall_service import FeatherFallError
from services.move_feather_fall_counterspell_service import counter_prompt, finish_window


def _marker(window):
    cast = window.cast_state
    return {'counterspell_id': window.pending_spell_id,
        'fingerprint': combat_command_fingerprint({
            'caster_id': window.caster_id, 'request_id': (
                cast.get('movement_request_id') or cast.get('shove_request_id') or cast.get('return_event_id')
                or cast.get('boss_action_id') or cast['attack_id']),
            'pending': window.pending_snapshot, 'snapshot': cast['fall_snapshot'], 'payment': cast['payment'],
            **{key: cast[key] for key in ('ally_caster_position', 'ally_slot_remaining',
                'ready_fall_receipt_keys', 'ready_fall_move_stamp', 'boss_receipt_key', 'boss_stamp') if key in cast},
        })}


def _enemy_turn_ids(combat):
    return [str(row.get('character_id')) for row in combat.turn_order or [] if row.get('is_enemy')]


def _fall_selection(snapshot, payment):
    if snapshot['version'] == 2:
        return snapshot['cast_id'], payment['target_ids']
    return snapshot['fall_id'], [snapshot['event']['target_id']]


def enemy_fall_window_matches(combat, window, event, *, allow_ally=False, events=None):
    if combat is None or not window.stack:
        return False
    cast, root = window.cast_state, window.stack[0]
    caster_id = window.caster_id
    try:
        snapshot = cast['fall_snapshot']
        target_id = event['target_id']
        group = events is not None
        boss = 'boss_action_id' in cast
        enemy_ids = set(_enemy_turn_ids(combat))
        if snapshot['version'] != (2 if group else 1):
            return False
        if group:
            _, selected = _fall_selection(snapshot, cast['payment'])
            if (not events or events[0] != event or snapshot['events'] != list(events)
                    or snapshot['cast_id'] != f"{snapshot['fall_id']}:{window.pending_spell_id}"
                    or not 1 <= len(selected) <= 5 or len(set(selected)) != len(selected)
                    or set(selected) - (enemy_ids & {fall['target_id'] for fall in events})):
                return False
        elif boss and target_id not in enemy_ids:
            return False
        ally = target_id != caster_id
        if ally and not allow_ally:
            return False
        if (ally or group or boss) and (not cast.get('ally_caster_position')
                or (combat.entity_positions or {}).get(caster_id) != cast['ally_caster_position']
                or caster_id not in enemy_ids):
            return False
        return (window.engine == 'defense' and window.combat_id == str(combat.id)
            and window.turn_token == turn_token(combat) and snapshot['event'] == event
            and event['combat_id'] == window.combat_id
            and event['turn_token'] == window.turn_token and root.caster_id == caster_id and root.side == 'enemy'
            and root.spell_name == '羽落术' and root.spell_level == cast['payment']['slot_level_number']
            and get_turn_state(combat, caster_id).get('pending_defense_cast') == _marker(window))
    except (KeyError, TypeError, ValueError):
        return False


def require_enemy_fall_payment(session, combat, window):
    cast = window.cast_state
    snapshot, owner = cast['fall_snapshot'], window.caster_id
    bound_cost = snapshot['version'] == 2 or 'boss_action_id' in cast
    if bound_cost or snapshot['event']['target_id'] != owner:
        from services.enemy_shield_service import _saved_enemy

        caster = _saved_enemy(session, combat, owner)
        if caster is None:
            raise HTTPException(409, '原敌方羽落术施法者已离场。')
        if bound_cost or 'ally_slot_remaining' in cast:
            remaining = (caster.get('spell_slots') or {}).get(cast['payment']['slot_level'])
            if (type(remaining) is not int or remaining != cast.get('ally_slot_remaining')
                    or get_turn_state(combat, owner).get('reaction_used') is not True):
                raise HTTPException(409, '原敌方羽落术的法术位或反应费用已改变，请刷新。')
    try:
        cast_id, selected = _fall_selection(snapshot, cast['payment'])
        slip = require_combat_feather_fall_payment(session, combat, cast_id, owner, snapshot, selected, cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if slip.get('outcome') is not None:
        raise HTTPException(409, '原敌方羽落术费用已结算，请刷新。')


def _eligible_casters(session, combat, falling, *, allow_ally):
    yield from falling
    if not allow_ally:
        return
    falling_ids = {str(target['id']) for target in falling}
    enemies = {str(row.get('id')): row for row in (session.game_state or {}).get('enemies', [])}
    for identity in _enemy_turn_ids(combat):
        if identity not in falling_ids and identity in enemies:
            yield enemies[identity]


def enemy_fall_caster(session, window):
    return next((enemy for enemy in (session.game_state or {}).get('enemies', [])
        if str(enemy.get('id')) == window.caster_id), None)


async def begin_enemy_fall_window(db, session, combat, enemy, event, *,
        pending, parent, allow_ally=False, excluded_caster_id=None,
        group_id=None, events=None, targets=None, declined=()):
    from services.instant_counterspell_service import save
    from services.spell_component_service import session_component_others

    target_id = event['target_id']
    pending_spell_id = None
    falling = [enemy]
    try:
        if group_id is None:
            if 'boss_action_id' in parent and (not isinstance(enemy, dict) or target_id not in _enemy_turn_ids(combat)):
                return None
            snapshot = prepare_combat_feather_fall(session, combat, event, falling)
            cast_id = snapshot['fall_id']
        else:
            targets = list(targets or [])
            events = list(events or [])
            if not events or events[0] != event:
                return None
            pending_spell_id = str(uuid4())
            cast_id = f'{group_id}:{pending_spell_id}'
            snapshot = prepare_combat_feather_fall_group(session, combat, events, targets,
                group_id=group_id, cast_id=cast_id)
            hostile_ids = set(_enemy_turn_ids(combat))
            hostile_targets = {str(actor['id']): actor for actor in targets
                if isinstance(actor, dict) and str(actor.get('id')) in hostile_ids}
            falling = [hostile_targets[fall['target_id']] for fall in events if fall['target_id'] in hostile_targets]
    except FeatherFallError:
        return None
    if not falling:
        return None
    others = await session_component_others(db, session)
    excluded = {*declined, excluded_caster_id}
    for caster in _eligible_casters(session, combat, falling, allow_ally=allow_ally):
        caster_id = str(caster['id'])
        if caster_id in excluded:
            continue
        option = combat_feather_fall_option(session, combat, caster, snapshot, target_entities=falling,
            component_others=others)
        if option:
            available = option['target_ids']
            selected = available[:option['max_targets']]
            if caster_id in available and caster_id not in selected:
                # The falling caster keeps its own protection when more than five targets are available.
                selected[-1] = caster_id
            break
    else:
        return None
    if get_turn_state(combat, caster_id).get('pending_defense_cast'):
        raise HTTPException(409, '原敌方防御法术尚未结算，请刷新。')
    try:
        payment = begin_combat_feather_fall(session, combat, caster, snapshot, selected,
            cast_id=cast_id, target_entities=falling, component_others=others)
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=pending_spell_id or str(uuid4()), pending_snapshot=pending,
        cast_state={**parent, 'automatic_enemy': True, 'actor_name': caster['name'],
            'fall_snapshot': snapshot, 'payment': payment},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy',
            spell_name='羽落术', spell_level=payment['slot_level_number'])])
    if caster_id != target_id or group_id is not None or 'boss_action_id' in parent:
        window.cast_state['ally_caster_position'] = deepcopy(combat.entity_positions[caster_id])
        paid_caster = enemy_fall_caster(session, window)
        window.cast_state['ally_slot_remaining'] = paid_caster['spell_slots'][payment['slot_level']]
    state = get_turn_state(combat, caster_id)
    state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, caster_id, state)
    save(session, window)
    return window


async def open_enemy_fall_counter(db, session, combat, enemy, window, *, targets=None):
    from services.instant_counterspell_service import advance, save

    await advance(db, session, combat, window)
    public = await counter_prompt(db, session, combat, window) if window.reactor_id else None
    window.cast_state.pop('opening', None)
    if public:
        save(session, window)
        return None, public
    return finish_enemy_fall_spell(db, session, combat, window, enemy, targets=targets), None


def finish_enemy_fall_spell(db, session, combat, window, enemy, *, targets=None):
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment
    from services.combat_movement_actor_service import refresh_movement_actor

    cast, owner = window.cast_state, window.caster_id
    snapshot, payment = cast['fall_snapshot'], cast['payment']
    target_id = snapshot['event']['target_id']
    cast_id, selected = _fall_selection(snapshot, payment)
    group = snapshot['version'] == 2
    try:
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, cast_id, owner, snapshot, selected, payment)
            effect = {key: payment[key] for key in ('slot_level', 'slot_level_number', 'reaction_spent')}
            if group or owner != target_id:
                effect.update(caster_id=owner, target_ids=selected)
        else:
            caster = enemy_fall_caster(session, window)
            if caster is None:
                raise FeatherFallError('原敌方羽落术施法者已离场。')
            current_targets = [refresh_movement_actor(session, target)
                for target in ((targets or []) if group else [enemy])]
            effect = finish_combat_feather_fall(session, combat, caster, snapshot, selected,
                cast_id=cast_id, target_entities=current_targets, payment=payment,
                countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    visible = {key: value for key, value in effect.items() if key not in {'spell_slots', 'material_cost'}}
    visible.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    narration = {'cancelled': '的羽落术已失效。', 'countered': '的羽落术被反制。'}.get(
        window.outcome, '施放羽落术，开始缓慢下降。')
    if window.outcome == 'resolved' and group:
        names = '、'.join(row['name'] for row in snapshot['targets'] if row['target_id'] in selected)
        narration = f'对{names}施放羽落术，目标开始缓慢下降。'
    elif window.outcome == 'resolved' and owner != target_id:
        target_name = snapshot['targets'][0]['name']
        narration = f'对{target_name}施放羽落术，{target_name}开始缓慢下降。'
    db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=cast['actor_name']+narration))
    return visible
