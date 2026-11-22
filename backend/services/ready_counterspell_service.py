"""Counter a Ready spell when declared; releasing held magic is not a new cast."""
from copy import deepcopy
from uuid import uuid4

from models import Character, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.concentration_identity_service import INSTANCE_KEY
from services.instant_counterspell_service import advance, save, matches, root_pending, project, prompt, record_resolution


def hold_matches(caster, window):
    return bool(caster and window.concentration_id
        and (caster.class_resources or {}).get(INSTANCE_KEY, {}).get('id') == window.concentration_id
        and caster.concentration == window.pending_snapshot['concentration_spell_name'])


async def stage(db, *, session, combat, caster, ready, receipt_key, payload, concentration_effect_updates):
    identity = str(uuid4())
    from services.combat_wild_magic_ready_service import capture_ready_wild_magic
    wild_snapshot = capture_ready_wild_magic(caster, ready)
    window = InstantCounterWindow(engine='ready', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=str(caster.id), pending_spell_id=identity, pending_snapshot=deepcopy(ready),
        concentration_id=(caster.class_resources or {}).get(INSTANCE_KEY, {}).get('id'),
        cast_state={'origin': {'receipt_key': receipt_key or f'ready-cast:{identity}', 'payload': payload},
            **({'wild_magic_declaration_snapshot': wild_snapshot} if wild_snapshot else {}),
            'actor_name': caster.name, 'concentration_effect_updates': deepcopy(concentration_effect_updates)},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(caster.id), side='party',
            spell_name=ready['spell_name'], spell_level=ready['spell_level'])])
    state = get_turn_state(combat, caster.id)
    state.pop('ready_action', None)
    state['pending_ready_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, caster.id, state)
    await advance(db, session, combat, window)
    return await continue_cast(db, session, combat, window)


async def continue_cast(db, session, combat, window):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_move_continuation_service import public_move_state
    from services.combat_ready_spell_concentration_service import build_ready_spell_actor_state
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    caster = await db.get(Character, window.caster_id)
    owned = caster is not None and str(caster.session_id) == str(session.id)
    ready = deepcopy(window.pending_snapshot)
    updates = deepcopy(window.cast_state.get('concentration_effect_updates', []))
    same_hold = owned and hold_matches(caster, window)
    valid = owned and matches(session, combat, window) and same_hold
    reaction = None
    waiting = bool(window.reactor_id)
    if waiting:
        reactor = await db.get(Character, window.reactor_id)
        reaction = await project(db, session, combat, reactor, prompt(window, reactor))
        narration = f"{window.cast_state['actor_name']}正在准备{ready['spell_name']}，等待反制法术选择。"
        dice = {'type': 'ready_spell_waiting', 'spell_name': ready['spell_name']}
    else:
        if window.outcome == 'resolved' and not valid:
            window.outcome = 'cancelled'
        save(session, window, remove=True)
        record_resolution(db, session, window)
        state = get_turn_state(combat, window.caster_id)
        if root_pending(combat, window):
            state.pop('pending_ready_cast', None)
            if window.outcome == 'resolved':
                state['ready_action'] = ready
            save_turn_state(combat, window.caster_id, state)
        if window.outcome != 'resolved' and same_hold:
            updates.extend(await set_concentration_with_cleanup(db, session, caster, None))
        narration = (f"{window.cast_state['actor_name']} 准备法术：{ready['condition_text']}。"
            if window.outcome == 'resolved' else ('准备法术被反制，未保留待释放法术；已付动作、法术位和材料保留。'
                if window.outcome == 'countered' else '本次准备施法已失效，结束等待并保留已付资源。'))
        dice = {'type': 'ready_action_declared' if window.outcome == 'resolved' else 'ready_action_failed',
            'counterspelled': window.outcome == 'countered', 'cancelled': window.outcome != 'resolved',
            'counterspell_events': deepcopy(window.events),
            **({'ready_action': ready} if window.outcome == 'resolved' else {})}
        if window.outcome == 'resolved':
            from services.combat_wild_magic_ready_service import begin_ready_wild_magic
            child = await begin_ready_wild_magic(db, session=session, combat=combat,
                caster=caster, ready=ready, window=window)
            if child is not None:
                return child
        db.add(GameLog(session_id=session.id, role='player', content=narration, log_type='combat', dice_result=dice))
    held = not waiting and window.outcome == 'resolved'
    actor_state = build_ready_spell_actor_state(caster) if owned else None
    if actor_state and updates:
        actor_state['concentration_effect_updates'] = updates
    dice.update(actor_state=actor_state, concentration_started=bool(waiting or held),
        concentration_spell_name=ready['concentration_spell_name'], concentration_effect_updates=updates)
    response = {'action': 'ready_action', 'actor_id': window.caster_id, 'actor_name': window.cast_state['actor_name'],
        'narration': narration, 'ready_action': ready if held else None,
        'pending_save': waiting, 'pending_counterspell': waiting, 'reaction_prompt': reaction,
        'remaining_slots': dict(caster.spell_slots or {}) if owned else {},
        'turn_state': public_move_state(get_turn_state(combat, window.caster_id)),
        'actor_state': actor_state, 'caster_state': actor_state,
        'concentration_started': bool(waiting or held), 'concentration_ended': bool(not waiting and not held and same_hold),
        'concentration_spell_name': ready['concentration_spell_name'], 'concentration_effect_updates': updates,
        'combat': await _build_combat_snapshot(db, session, combat, viewer_character_id=window.caster_id),
        'combat_over': not session.combat_active, 'outcome': None, 'dice_result': dice, 'special_action': dice}
    origin = window.cast_state['origin']
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    event = CombatUpdate(**{key: value for key, value in response.items() if key != 'combat'})
    return response, event
