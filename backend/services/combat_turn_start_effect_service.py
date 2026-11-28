"""One turn-start effect sequence, retained while arrival/hazard choices pause."""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state

LEDGER_KEY = '_turn_start_effects'


def turn_start_effects(combat):
    saved = (combat.grid_data or {}).get(LEDGER_KEY) or {}
    return deepcopy(saved) if saved.get('turn_token') == turn_token(combat) else {'turn_token': turn_token(combat)}


def save_turn_start_effects(combat, **updates):
    saved = {**turn_start_effects(combat), **deepcopy(updates)}
    combat.grid_data = {**(combat.grid_data or {}), LEDGER_KEY: saved}
    flag_modified(combat, 'grid_data')


def waiting_confusion_hit(combat, prompt):
    frame = turn_start_effects(combat).get('confusion_hit')
    event = prompt or {}
    return bool(frame and frame['reaction_id'] in (event.get('pending_reaction_id'), event.get('instant_spell_id')))


async def resolve_turn_start_confusion(db, *, session, combat, entity_id, after):
    from services.combat_action_rules_service import action_blocking_reasons
    from services.combat_core_spell_service import field
    from services.combat_confusion_service import (
        apply_confusion_turn_start, resolve_confusion_random_melee_attack,
        build_confusion_turn_log, build_confusion_attack_log,
    )
    started = turn_start_effects(combat)
    if started.get('confusion_complete'):
        return None
    if started.get('confusion_hit'):
        from services.combat_confusion_shield_service import current_confusion_prompt

        return await current_confusion_prompt(db, session, combat, started['confusion_hit'])
    from services.combat_confusion_contact_service import CONTACT, advance_confusion_contacts

    actor = await db.get(Character, entity_id)
    if actor is None:
        actor = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
            if str(enemy.get('id')) == entity_id), None)
    if started.get(CONTACT):
        return await advance_confusion_contacts(db, session, combat, entity_id, actor, after)
    # Arrivals can kill, incapacitate or remove the actor before its forced action.
    if actor is None or field(actor, 'hp_current', 0) <= 0 or action_blocking_reasons(actor):
        save_turn_start_effects(combat, confusion_complete=True)
        return None
    previous = get_turn_state(combat, entity_id).get('confusion_turn')
    result = apply_confusion_turn_start(combat, entity_id, actor, session=session, defer_movement=True)
    if result and result['outcome'] == 'random_move':
        return await advance_confusion_contacts(db, session, combat, entity_id, actor, after)
    if result:
        name = field(actor, 'name', entity_id)
        if not previous or previous.get('turn_token') != result['turn_token']:
            db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                content=build_confusion_turn_log(name, result), dice_result={'confusion': deepcopy(result)}))
        had_attack = bool(result.get('attack'))
        attack = await resolve_confusion_random_melee_attack(db, session=session, combat=combat,
            entity_id=entity_id, actor=actor, enemies=list((session.game_state or {}).get('enemies', [])),
            confusion_turn=result, shield_parent=after)
        if attack and attack.get('reaction_prompt'):
            return attack['reaction_prompt']
        if attack and not had_attack:
            db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                content=build_confusion_attack_log(name, attack), dice_result={'confusion_attack': attack}))
    save_turn_start_effects(combat, confusion_complete=True)
    return None
