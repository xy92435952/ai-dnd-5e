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
    prepare_combat_feather_fall, require_combat_feather_fall_payment,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.feather_fall_service import FeatherFallError
from services.move_feather_fall_counterspell_service import counter_prompt, finish_window


def _marker(window):
    cast = window.cast_state
    return {'counterspell_id': window.pending_spell_id,
        'fingerprint': combat_command_fingerprint({
            'caster_id': window.caster_id, 'request_id': (
                cast.get('movement_request_id') or cast.get('shove_request_id') or cast.get('return_event_id') or cast['attack_id']),
            'pending': window.pending_snapshot, 'snapshot': cast['fall_snapshot'], 'payment': cast['payment'],
        })}


def enemy_fall_window_matches(combat, window, event):
    if combat is None or not window.stack:
        return False
    cast, root = window.cast_state, window.stack[0]
    caster_id = window.caster_id
    try:
        snapshot = cast['fall_snapshot']
        return (window.engine == 'defense' and window.combat_id == str(combat.id)
            and window.turn_token == turn_token(combat) and snapshot['event'] == event and snapshot['version'] == 1
            and event['target_id'] == caster_id and event['combat_id'] == window.combat_id
            and event['turn_token'] == window.turn_token and root.caster_id == caster_id and root.side == 'enemy'
            and root.spell_name == '羽落术' and root.spell_level == cast['payment']['slot_level_number']
            and get_turn_state(combat, caster_id).get('pending_defense_cast') == _marker(window))
    except (KeyError, TypeError, ValueError):
        return False


def require_enemy_fall_payment(session, combat, window):
    cast = window.cast_state
    snapshot, owner = cast['fall_snapshot'], window.caster_id
    try:
        slip = require_combat_feather_fall_payment(
            session, combat, snapshot['fall_id'], owner, snapshot, [owner], cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if slip.get('outcome') is not None:
        raise HTTPException(409, '原敌方羽落术费用已结算，请刷新。')


async def begin_enemy_fall_window(db, session, combat, enemy, event, *, pending, parent):
    from services.instant_counterspell_service import save
    from services.spell_component_service import session_component_others

    caster_id = event['target_id']
    others = await session_component_others(db, session)
    try:
        snapshot = prepare_combat_feather_fall(session, combat, event, [enemy])
    except FeatherFallError:
        return None
    if not combat_feather_fall_option(session, combat, enemy, snapshot, target_entities=[enemy],
            component_others=others):
        return None
    if get_turn_state(combat, caster_id).get('pending_defense_cast'):
        raise HTTPException(409, '原敌方防御法术尚未结算，请刷新。')
    try:
        payment = begin_combat_feather_fall(session, combat, enemy, snapshot, [caster_id],
            cast_id=event['id'], target_entities=[enemy], component_others=others)
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=str(uuid4()), pending_snapshot=pending,
        cast_state={**parent, 'automatic_enemy': True, 'actor_name': enemy['name'],
            'fall_snapshot': snapshot, 'payment': payment},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy',
            spell_name='羽落术', spell_level=payment['slot_level_number'])])
    state = get_turn_state(combat, caster_id)
    state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, caster_id, state)
    save(session, window)
    return window


async def open_enemy_fall_counter(db, session, combat, enemy, window):
    from services.instant_counterspell_service import advance, save

    await advance(db, session, combat, window)
    public = await counter_prompt(db, session, combat, window) if window.reactor_id else None
    window.cast_state.pop('opening', None)
    if public:
        save(session, window)
        return None, public
    return finish_enemy_fall_spell(db, session, combat, window, enemy), None


def finish_enemy_fall_spell(db, session, combat, window, enemy):
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment
    from services.combat_movement_actor_service import refresh_movement_actor

    cast, owner = window.cast_state, window.caster_id
    snapshot, payment = cast['fall_snapshot'], cast['payment']
    try:
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, snapshot['fall_id'], owner, snapshot, [owner], payment)
            effect = {key: payment[key] for key in ('slot_level', 'slot_level_number', 'reaction_spent')}
        else:
            enemy = refresh_movement_actor(session, enemy)
            effect = finish_combat_feather_fall(session, combat, enemy, snapshot, [owner],
                cast_id=snapshot['fall_id'], target_entities=[enemy], payment=payment,
                countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    visible = {key: value for key, value in effect.items() if key not in {'spell_slots', 'material_cost'}}
    visible.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    narration = {'cancelled': '的羽落术已失效。', 'countered': '的羽落术被反制。'}.get(
        window.outcome, '施放羽落术，开始缓慢下降。')
    db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=cast['actor_name']+narration))
    return visible
