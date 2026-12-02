"""Counter a Ready spell when declared; releasing held magic is not a new cast."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_core_spell_service import field
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.concentration_identity_service import INSTANCE_KEY
from services.instant_counterspell_service import advance, save, matches, root_pending, project, prompt, record_resolution

READY_METAMAGIC = ('subtle', 'extended', 'distant', 'twinned')


def hold_matches(caster, window):
    return bool(caster and window.concentration_id
        and (field(caster, 'class_resources') or {}).get(INSTANCE_KEY, {}).get('id') == window.concentration_id
        and field(caster, 'concentration') == window.pending_snapshot['concentration_spell_name'])


def require_ready_metamagic_receipt(session, combat, caster_id, ready, *, window=None):
    """Verify the original metamagic choice before a counter choice or release."""
    origin = ready.get('ready_declaration_origin')
    origin = origin if isinstance(origin, dict) else {}
    payload = origin.get('payload')
    payload = payload if isinstance(payload, dict) else {}
    metamagic = payload.get('metamagic')
    if (ready.get('metamagic') is None and 'sorcery_points_paid' not in ready and metamagic is None
            and (window is None or not any(f'ready_{mode}_fingerprint' in window.cast_state for mode in READY_METAMAGIC))):
        return
    key = origin.get('key')
    record = combat_receipt(session, key) if isinstance(key, str) and key else None
    response = (record.response or {}) if record else {}
    level = ready.get('spell_level')
    paid_cost = level if metamagic == 'twinned' else 1
    valid = (metamagic in READY_METAMAGIC and ready.get('metamagic') == metamagic
        and type(ready.get('sorcery_points_paid')) is int and ready['sorcery_points_paid'] == paid_cost
        and (metamagic != 'twinned' or (type(level) is int and 1 <= level <= 9 and level == (payload.get('spell_level') or 1)
            and ready.get('ready_twinned_cast')))
        and bool(payload.get('request_id')) and key == f"ready:{payload['request_id']}"
        and ready.get('action_type') == payload.get('action_type') == 'spell'
        and ready.get('actor_id') == payload.get('entity_id') == str(caster_id)
        and ready.get('target_id') == payload.get('target_id')
        and record is not None and record.actor_character_id == str(caster_id)
        and record.combat_id == payload.get('combat_id') == str(combat.id)
        and record.fingerprint == combat_command_fingerprint(payload))
    if valid and window is not None:
        prompt = response.get('reaction_prompt') or {}
        valid = (window.cast_state.get('origin') == {'receipt_key': key, 'payload': payload}
            and window.cast_state.get(f'ready_{metamagic}_fingerprint') == combat_command_fingerprint(ready)
            and matches(session, combat, window) and response.get('pending_counterspell') is True
            and prompt.get('instant_spell_id') == window.pending_spell_id
            and prompt.get('pending_reaction_id') == window.reaction_id
            and prompt.get('reactor_character_id') == window.reactor_id)
    elif valid:
        declared = response.get('ready_action') or {}
        valid = bool(declared and all(ready.get(field) == value for field, value in declared.items()))
    if not valid:
        label = {'extended': '延时', 'distant': '远程', 'twinned': '孪生'}.get(metamagic, '精妙')
        raise HTTPException(409, f'原{label}准备法术的声明或费用已改变，请刷新。')


async def stage(db, *, session, combat, caster, ready, spell, receipt_key, payload, concentration_effect_updates,
        ai_turn=False):
    identity = str(uuid4())
    caster_id = str(field(caster, 'id'))
    caster_name = field(caster, 'name') or caster_id
    enemy = isinstance(caster, dict)
    from services.combat_wild_magic_ready_service import capture_ready_wild_magic
    wild_snapshot = None if enemy else capture_ready_wild_magic(caster, ready)
    metamagic = ready.get('metamagic')
    window = InstantCounterWindow(engine='ready', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=identity, pending_snapshot=deepcopy(ready),
        concentration_id=(field(caster, 'class_resources') or {}).get(INSTANCE_KEY, {}).get('id'),
        cast_state={'origin': {'receipt_key': receipt_key or f'ready-cast:{identity}', 'payload': payload},
            **({'ai_ready_turn': True} if ai_turn else {}),
            **({'enemy_ready_caster': True} if enemy else {}),
            **({'wild_magic_declaration_snapshot': wild_snapshot} if wild_snapshot else {}),
            **({f'ready_{metamagic}_fingerprint': combat_command_fingerprint(ready)} if metamagic else {}),
            'actor_name': caster_name, 'concentration_effect_updates': deepcopy(concentration_effect_updates)},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy' if enemy else 'party',
            spell_name=ready['spell_name'], spell_level=ready['spell_level'])])
    state = get_turn_state(combat, caster_id)
    state.pop('ready_action', None)
    state['pending_ready_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, caster_id, state)
    from services.spell_component_service import subtle_spell_components
    from services.monster_spellcasting_service import grant_cast_is_observable
    if (ready.get('metamagic') == 'subtle' and not subtle_spell_components(spell)
            or not grant_cast_is_observable(spell, ready.get('_monster_spell_grant'))):
        window.outcome = 'resolved'
    else:
        await advance(db, session, combat, window)
    return await continue_cast(db, session, combat, window)


async def continue_cast(db, session, combat, window):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_move_continuation_service import public_move_state
    from services.combat_ready_spell_concentration_service import build_ready_spell_actor_state
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    enemy = bool(window.cast_state.get('enemy_ready_caster'))
    enemies = list((session.game_state or {}).get('enemies') or ()) if enemy else None
    if enemy:
        caster = next((row for row in enemies if str(row['id']) == window.caster_id), None)
        owned = caster is not None
    else:
        caster = await db.get(Character, window.caster_id)
        owned = caster is not None and str(caster.session_id) == str(session.id)
    ready = deepcopy(window.pending_snapshot)
    updates = deepcopy(window.cast_state.get('concentration_effect_updates', []))
    same_hold = owned and hold_matches(caster, window)
    owns_turn = owned and matches(session, combat, window)
    valid = owns_turn and same_hold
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
            updates.extend(await set_concentration_with_cleanup(db, session, caster, None, enemies=enemies))
            if enemy:
                from services.combat_ai_ready_illusion_service import persist_enemy_ready_costs
                persist_enemy_ready_costs(session, caster)
        from services.artificer_initiate_service import READY_PAYMENT
        resource_text = '施法资源' if READY_PAYMENT in ready or ready.get('_monster_spell_grant') else '法术位和材料'
        narration = (f"{window.cast_state['actor_name']} 准备法术：{ready['condition_text']}。"
            if window.outcome == 'resolved' else (f'准备法术被反制，未保留待释放法术；已付动作、{resource_text}保留。'
                if window.outcome == 'countered' else '本次准备施法已失效，结束等待并保留已付资源。'))
        if window.outcome == 'resolved' and (ready.get('trigger_square') is not None or ready.get('trigger') == 'target_dodges'):
            narration = f"{window.cast_state['actor_name']}准备了一道法术。"
        dice = {'type': 'ready_action_declared' if window.outcome == 'resolved' else 'ready_action_failed',
            'counterspelled': window.outcome == 'countered', 'cancelled': window.outcome != 'resolved',
            'counterspell_events': deepcopy(window.events),
            **({'ready_action': ready} if window.outcome == 'resolved' else {})}
        if window.outcome == 'resolved' and not enemy:
            from services.combat_wild_magic_ready_service import begin_ready_wild_magic
            child = await begin_ready_wild_magic(db, session=session, combat=combat,
                caster=caster, ready=ready, window=window)
            if child is not None:
                return child
        role = 'enemy' if enemy else f"companion_{caster.name}" if owned and window.cast_state.get('ai_ready_turn') else 'player'
        db.add(GameLog(session_id=session.id, role=role, content=narration, log_type='combat', dice_result=dice))
    held = not waiting and window.outcome == 'resolved'
    actor_state = build_ready_spell_actor_state(caster) if owned else None
    if actor_state and updates:
        actor_state['concentration_effect_updates'] = updates
    dice.update(actor_state=actor_state, concentration_started=bool(waiting or held),
        concentration_spell_name=ready['concentration_spell_name'], concentration_effect_updates=updates)
    response = {'action': 'ready_action', 'actor_id': window.caster_id, 'actor_name': window.cast_state['actor_name'],
        'narration': narration, 'ready_action': ready if held else None,
        'pending_save': waiting, 'pending_counterspell': waiting, 'reaction_prompt': reaction,
        'remaining_slots': dict(caster.spell_slots or {}) if owned and not enemy else {},
        'turn_state': public_move_state(get_turn_state(combat, window.caster_id)),
        'actor_state': actor_state, 'caster_state': actor_state,
        'concentration_started': bool(waiting or held), 'concentration_ended': bool(not waiting and not held and same_hold),
        'concentration_spell_name': ready['concentration_spell_name'], 'concentration_effect_updates': updates,
        'combat_over': not session.combat_active, 'outcome': None, 'dice_result': dice, 'special_action': dice}
    if not window.cast_state.get('ai_ready_turn'):
        response['combat'] = await _build_combat_snapshot(db, session, combat, viewer_character_id=window.caster_id)
    origin = window.cast_state['origin']
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    if window.cast_state.get('ai_ready_turn'):
        from services.combat_ai_ready_illusion_service import finish_ai_ready_declaration
        response = await finish_ai_ready_declaration(db, session, combat, caster, response,
            actor_id=window.caster_id, token=window.turn_token,
            advance=owns_turn and not waiting and not window.cast_state.get('closing_combat'),
            closing=bool(window.cast_state.get('closing_combat')))
    event = CombatUpdate(**{key: value for key, value in response.items() if key != 'combat'})
    return response, event
