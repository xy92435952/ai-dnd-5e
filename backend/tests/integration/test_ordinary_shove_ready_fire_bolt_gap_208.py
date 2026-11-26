"""An ordinary five-foot Shove can meet a paid Ready spell trigger."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import GrappleShoveRequest, ReactionRequest, ReadyActionRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_fall_move_service import authored_drop_at
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.combat_turn_command_service import turn_command_key, turn_command_payload
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ('prepared-shield', 'exhausted-slot', 'occupied-square'))
async def test_ordinary_shove_launches_readied_fire_bolt_on_real_displacement(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, mode):
    session, combat, hero, shover, headers, _, _ = maneuver_battle
    label = f'ordinary-shove-{mode}'
    url = f'/game/combat/{session.id}'
    blocked = mode == 'occupied-square'
    slot = int(mode != 'exhausted-slot')
    holder = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    for character in (holder, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.ability_scores, character.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
        character.equipment, character.class_resources = {}, {}
    holder.known_spells, holder.prepared_spells, holder.cantrips, holder.spell_slots = [], [], ['Fire Bolt'], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    set_character_control(session, shover, user_id=hero.user_id)
    shover.equipment = {}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Shoved Shield Wizard', char_class='Wizard', level=5, ability_scores=scores,
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': slot}, conditions=[],
        condition_durations={}, concentration=None, equipment={}, class_resources={}, size='Medium')
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    start, destination = {'x': 8, 'y': 6}, {'x': 9, 'y': 6}
    combat.turn_order = [{'character_id': holder.id, 'name': holder.name, 'is_player': True},
        next(row for row in combat.turn_order if row['character_id'] == shover.id),
        *[row for row in combat.turn_order if row['character_id'] != shover.id],
        {'character_id': observer.id, 'name': observer.name, 'is_enemy': False}]
    combat.current_turn_index = 0
    combat.entity_positions = {hero.id: destination if blocked else {'x': 4, 'y': 3},
        shover.id: {'x': 7, 'y': 6}, enemy_id: start, holder.id: {'x': 11, 'y': 5},
        observer.id: {'x': 15, 'y': 18}}
    combat.grid_data = {}
    assert authored_drop_at(combat, destination) is None
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 10], damage=[3, 4])
    observer_to_holder = resolve_counterspell_eligibility(reactor=observer, caster_id=holder.id, combat=combat)
    assert observer_to_holder['distance_ft'] == 65 and not observer_to_holder['can_counterspell']
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    held = await request(client, f'{label}-ready', url+'/ready-action', headers, declaration)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used'] and not rolls
    ended = await request(client, f'{label}-end-holder', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 1

    shove = await combat_turn_intent(session.id, {'action_type': 'shove', 'shove_type': 'push', 'target_id': enemy_id})
    initial = await request(client, f'{label}-original-shove', url+'/grapple-shove', headers, shove)
    assert await request(client, f'{label}-exact-shove-replay', url+'/grapple-shove', headers, shove) == initial
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(holder)
    enemy = session.game_state['enemies'][0]
    hostile_position = combat.entity_positions[enemy_id]
    assert initial['success'] and initial['condition_result']['applied'] is not blocked
    assert hostile_position == (start if blocked else destination) and (not blocked or 'prone' not in enemy['conditions'])
    assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': slot}
    assert rolls == [(20, 19), (20, 1)] and combat.turn_states[shover.id]['attacks_made'] == 1
    assert not combat.turn_states[shover.id]['reaction_used'] and not combat.turn_states[holder.id]['reaction_used']
    assert not combat.turn_states.get(enemy_id, {}).get('movement_used', 0)
    assert holder.concentration and combat.turn_states[holder.id]['ready_action']['target_id'] == enemy_id
    cast_sight = resolve_counterspell_eligibility(reactor=observer, caster_id=enemy_id, combat=combat)
    assert cast_sight['distance_ft'] == 60 and cast_sight['can_counterspell']
    eligibility = enemy_shield_payment_choice(session, combat, enemy,
        {'hit': True, 'd20': 10, 'attack_total': 16, 'target_ac': 15})
    assert eligibility == (('1st', 1) if slot else None)

    original = GrappleShoveRequest(**shove)
    origins = [(turn_command_key(original), shover.id, turn_command_payload(original, 'grapple_shove')),
        (f"ready:{declaration['request_id']}", holder.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True))]
    fingerprints = {}
    for key, actor, payload in origins:
        record = combat_receipt(session, key)
        assert record and record.actor_character_id == actor and record.combat_id == combat.id
        assert record.fingerprint == combat_command_fingerprint(payload)
        fingerprints[key] = record.fingerprint

    prompt = initial.get('reaction_prompt') or {}
    combat_read = await request(client, f'{label}-combat-read', url, headers)
    holder_read = combat_read['turn_states'].get(holder.id) or {}
    capture(f'{label}-observed', {'from': start, 'destination': destination, 'position': hostile_position,
        'target': enemy_id, 'holder': holder.id, 'shover': shover.id, 'attacks': initial['turn_state']['attacks_made'],
        'holder_pending_ready': holder_read.get('pending_ready_trigger'), 'has_paid_ready': bool(holder.concentration),
        'public_prompt': prompt, 'enemy_hp': enemy['hp_current'], 'enemy_slots': enemy['spell_slots'], 'dice': rolls.copy(),
        'eligible_shield': eligibility, 'original_fingerprints': fingerprints})
    if blocked:
        assert not prompt and not holder_read.get('pending_ready_trigger') and not initial.get('pending_movement')
        assert await request(client, f'{label}-ready-replay', url+'/ready-action', headers, declaration) == held
        return

    assert prompt.get('trigger') == 'readied_spell' and initial.get('pending_movement'), (
        f"The paid shove genuinely entered {hostile_position}, but did not offer its matching Ready release.", prompt)
    assert prompt['target_id'] == enemy_id and prompt['reactor_character_id'] == holder.id
    release = ready_choice(holder, combat, prompt, 'ready_spell')
    stage = await request(client, f'{label}-actual-release', url+'/reaction', headers, release)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    release_key = f"reaction:{release['pending_reaction_id']}"
    release_record = combat_receipt(session, release_key)
    assert release_record and release_record.actor_character_id == holder.id and release_record.combat_id == combat.id
    assert release_record.fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**release)))
    refreshed = await request(client, f'{label}-refreshed-original-shove', url+'/grapple-shove', headers, shove)
    assert refreshed['attacker_roll'] == initial['attacker_roll'] and refreshed['target_roll'] == initial['target_roll']
    assert await request(client, f'{label}-exact-release-replay', url+'/reaction', headers, release) == stage
    enemy = session.game_state['enemies'][0]
    assert enemy['spell_slots'] == {'1st': 0}
    assert bool(stage.get('pending_counterspell')) is bool(slot)
    assert enemy['hp_current'] == (100 if slot else 93)
    assert rolls == [(20, 19), (20, 1), (20, 10)] + ([] if slot else [(10, 3), (10, 4)])
