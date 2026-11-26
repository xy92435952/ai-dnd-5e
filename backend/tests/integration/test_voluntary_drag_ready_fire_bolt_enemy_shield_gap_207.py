"""A voluntary carrier can drag a Shield caster past a real held Fire Bolt."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import GrappleShoveRequest, MoveRequest, ReactionRequest, ReadyActionRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_evasive_service import move_command_payload
from services.combat_grapple_rules_service import grapple_sources
from services.combat_movement_frame_service import movement_frame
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
@pytest.mark.parametrize('slot', [1, 0], ids=['prepared-shield', 'no-slot-control'])
async def test_voluntary_carrier_waits_for_shield_on_readied_fire_bolt_to_dragged_enemy(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, slot):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    label = f'ordinary-drag-fire-slot-{slot}'
    url = f'/game/combat/{session.id}'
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
    set_character_control(session, carrier, user_id=hero.user_id)
    carrier.equipment = {}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Voluntarily Dragged Shield Wizard', char_class='Wizard', level=5, ability_scores=scores,
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': slot}, conditions=[],
        condition_durations={}, concentration=None, equipment={}, class_resources={}, size='Medium')
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [{'character_id': holder.id, 'name': holder.name, 'is_player': True},
        next(row for row in combat.turn_order if row['character_id'] == carrier.id),
        *[row for row in combat.turn_order if row['character_id'] != carrier.id],
        {'character_id': observer.id, 'name': observer.name, 'is_enemy': False}]
    combat.current_turn_index = 0
    combat.entity_positions = {hero.id: {'x': 4, 'y': 3}, carrier.id: {'x': 8, 'y': 5}, enemy_id: {'x': 8, 'y': 6},
        holder.id: {'x': 10, 'y': 5}, observer.id: {'x': 15, 'y': 18}}
    combat.grid_data = {}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 10], damage=[3, 4])
    distance = resolve_counterspell_eligibility(reactor=observer, caster_id=holder.id, combat=combat)
    assert distance['distance_ft'] == 65 and not distance['can_counterspell']
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    held = await request(client, f'{label}-native-ready', url+'/ready-action', headers, declaration)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used'] and not rolls
    ended = await request(client, f'{label}-end-holder-turn', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 1
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': enemy_id})
    grabbed = await request(client, f'{label}-actual-grapple', url+'/grapple-shove', headers, grapple)
    assert grabbed['condition_result']['condition'] == 'grappled' and grabbed['condition_result']['applied']
    await db_session.refresh(session)
    assert grapple_sources(session.game_state['enemies'][0]['condition_durations']) == [carrier.id]
    assert rolls == [(20, 19), (20, 1)]

    move = await combat_turn_intent(session.id, {'entity_id': carrier.id, 'to_x': 6, 'to_y': 5})
    opening = await request(client, f'{label}-original-move', url+'/move', headers, move)
    assert opening['pending_movement'] and opening['movement_used'] == 2 and opening['x'] == 7
    prompt = opening['reaction_prompt']
    assert prompt['trigger'] == 'readied_spell' and prompt['reactor_character_id'] == holder.id
    assert prompt['target_id'] == enemy_id and prompt['movement_owner_id'] == carrier.id
    assert await request(client, f'{label}-waiting-move-replay', url+'/move', headers, move) == opening
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.entity_positions[carrier.id] == {'x': 7, 'y': 5} and combat.entity_positions[enemy_id] == {'x': 7, 'y': 6}
    assert session.game_state['enemies'][0]['hp_current'] == 100 and rolls == [(20, 19), (20, 1)]
    frame = movement_frame(combat, carrier.id, 0)
    assert frame.get('kind') is None and frame['phase'] == 'ready'
    assert frame['request']['entity_id'] == carrier.id and frame['request']['request_id'] == move['request_id']
    assert frame['ready_trigger_index'] == 1 and frame['ready_triggers'][1]['target_id'] == enemy_id
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id=enemy_id, combat=combat)
    assert sight['distance_ft'] == 60 and sight['can_counterspell']
    eligibility = enemy_shield_payment_choice(session, combat, session.game_state['enemies'][0],
        {'hit': True, 'd20': 10, 'attack_total': 16, 'target_ac': 15})
    assert eligibility == (('1st', 1) if slot else None)

    release = ready_choice(holder, combat, prompt, 'ready_spell')
    stage = await request(client, f'{label}-actual-ready-release', url+'/reaction', headers, release)
    final = await request(client, f'{label}-exact-original-move-after-release', url+'/move', headers, move)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    enemy = session.game_state['enemies'][0]
    bolt, = final['ready_action_results']
    attack = bolt['attack_result']
    assert attack['d20'] == 10 and attack['attack_total'] == 16 and attack['target_ac'] == 15
    actual_grapple = GrappleShoveRequest(**grapple)
    origins = [(f"move:{move['request_id']}", carrier.id, move_command_payload(MoveRequest(**move))),
        (f"ready:{declaration['request_id']}", holder.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        (f"reaction:{release['pending_reaction_id']}", holder.id, reaction_command_payload(ReactionRequest(**release))),
        (turn_command_key(actual_grapple), carrier.id, turn_command_payload(actual_grapple, 'grapple_shove'))]
    fingerprints = {}
    for key, actor, payload in origins:
        receipt = combat_receipt(session, key)
        assert receipt and receipt.actor_character_id == actor and receipt.combat_id == combat.id
        assert receipt.fingerprint == combat_command_fingerprint(payload)
        fingerprints[key] = receipt.fingerprint
    observed = {'carrier_id': carrier.id, 'dragged_enemy_id': enemy_id, 'hp': enemy['hp_current'],
        'enemy_slots': enemy['spell_slots'], 'enemy_reaction_used': bool(combat.turn_states.get(enemy_id, {}).get('reaction_used')),
        'carrier_position': combat.entity_positions[carrier.id], 'enemy_position': combat.entity_positions[enemy_id],
        'grapple_sources': grapple_sources(enemy.get('condition_durations')), 'carrier_movement_used': final['movement_used'],
        'carrier_reaction_used': combat.turn_states[carrier.id]['reaction_used'], 'ready_damage': bolt['damage'],
        'pending_counterspell': bool(stage.get('pending_counterspell')), 'pending_movement': bool(stage.get('pending_movement')),
        'eligible_shield': eligibility, 'attack': attack, 'dice': rolls.copy(), 'original_fingerprints': fingerprints}
    capture(f'{label}-observed', observed)
    assert observed['grapple_sources'] == [carrier.id] and not observed['carrier_reaction_used']
    assert not final['opportunity_attacks'] and combat.turn_states[holder.id]['reaction_used']
    if slot:
        assert observed['pending_counterspell'] and observed['pending_movement'], observed
        assert observed['hp'] == 100 and observed['enemy_slots'] == {'1st': 0}
        assert observed['carrier_position'] == {'x': 7, 'y': 5} and observed['enemy_position'] == {'x': 7, 'y': 6}
        assert observed['carrier_movement_used'] == 2 and observed['ready_damage'] == 0
        assert rolls == [(20, 19), (20, 1), (20, 10)]
    else:
        assert not observed['pending_counterspell'] and not observed['pending_movement']
        assert observed['hp'] == 93 and observed['enemy_slots'] == {'1st': 0}
        assert observed['carrier_position'] == {'x': 6, 'y': 5} and observed['enemy_position'] == {'x': 6, 'y': 6}
        assert observed['carrier_movement_used'] == 4 and observed['ready_damage'] == 7
        assert rolls == [(20, 19), (20, 1), (20, 10), (10, 3), (10, 4)]
        assert await request(client, f'{label}-terminal-move-replay', url+'/move', headers, move) == final
        assert await request(client, f'{label}-terminal-release-replay', url+'/reaction', headers, release) == stage
        assert await request(client, f'{label}-declaration-replay', url+'/ready-action', headers, declaration) == held
        assert await request(client, f'{label}-grapple-replay', url+'/grapple-shove', headers, grapple) == grabbed
