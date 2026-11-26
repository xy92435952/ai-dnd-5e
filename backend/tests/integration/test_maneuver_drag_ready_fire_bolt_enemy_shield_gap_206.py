"""Native Grapple and Maneuvering Attack drag a Shield caster past a held Fire Bolt."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import ReactionRequest, ReadyActionRequest
from models import Character
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_grapple_rules_service import grapple_sources
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, hit_to_movement, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_maneuver_drag_enemy_shield_counter_receipts_192 import summary
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slot', [1, 0], ids=['prepared-shield', 'no-slot-control'])
async def test_maneuver_drag_pauses_readied_fire_bolt_for_the_dragged_enemy_shield(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, slot):
    session, combat, hero, carrier, headers, attack, calls = maneuver_battle
    label = f'drag-fire-bolt-slot-{slot}'
    url = f'/game/combat/{session.id}'
    holder = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    holder.char_class, holder.subclass, holder.level = 'Wizard', None, 5
    holder.ability_scores, holder.derived = scores, calc_derived('Wizard', 5, scores)
    holder.known_spells, holder.prepared_spells, holder.cantrips, holder.spell_slots = [], [], ['Fire Bolt'], {}
    holder.equipment, holder.class_resources = {}, {}
    observer = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Counter observer',
        race='Human', char_class='Wizard', level=5, hp_current=30, ability_scores=scores, derived=calc_derived('Wizard', 5, scores),
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1}, equipment={}, is_player=False)
    db_session.add(observer)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], observer.id]}
    set_character_control(session, carrier, user_id=hero.user_id)
    set_character_control(session, observer, user_id=hero.user_id)
    carrier.derived = {**carrier.derived, 'base_speed': 60}
    carrier.equipment = {}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Dragged Shield Wizard', char_class='Wizard', level=5, ability_scores=scores, known_spells=['Shield'],
        prepared_spells=['Shield'], spell_slots={'1st': slot}, conditions=[], condition_durations={}, concentration=None,
        equipment={}, class_resources={}, size='Medium')
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order[:2], {'character_id': observer.id, 'name': observer.name},
        combat.turn_order[2], {'character_id': holder.id, 'name': holder.name, 'is_player': True}]
    combat.current_turn_index = 3
    combat.turn_states = {**combat.turn_states, carrier.id: {**combat.turn_states[carrier.id], 'action_used': False}}
    combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 6, 'y': 6},
        observer.id: {'x': 15, 'y': 18}, holder.id: {'x': 7, 'y': 5}}
    combat.grid_data = {}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 19, 10], damage=[3, 3, 3, 3, 4])
    before_release = [(20, 19), (20, 1), (20, 19), (6, 3), (6, 3), (10, 3)]
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': enemy_id})
    grabbed = await request(client, f'{label}-native-grapple', url+'/grapple-shove', headers, grapple)
    assert grabbed['condition_result']['condition'] == 'grappled' and grabbed['condition_result']['applied']
    await db_session.refresh(session)
    assert grapple_sources(session.game_state['enemies'][0]['condition_durations']) == [carrier.id]
    assert (await request(client, f'{label}-carrier-ends', url+'/end-turn', headers,
        await combat_turn_intent(session.id)))['next_turn_index'] == 4
    distance = resolve_counterspell_eligibility(reactor=observer, caster_id=holder.id, combat=combat)
    assert distance['distance_ft'] == 65 and not distance['can_counterspell']
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    ready = await request(client, f'{label}-native-ready-declaration', url+'/ready-action', headers, declaration)
    assert ready['turn_state']['action_used'] and not ready['turn_state']['reaction_used']
    assert (await request(client, f'{label}-ready-ends', url+'/end-turn', headers,
        await combat_turn_intent(session.id)))['next_turn_index'] == 0
    await db_session.refresh(combat)
    fixture = session, combat, hero, carrier, headers, {**attack, 'expected_turn_token': turn_token(combat)}, calls
    _, damage, move, main = await hit_to_movement(client, fixture)
    capture(f'{label}-primary-damage', main, status=200, request=damage)
    assert main['total_damage'] == 12 and main['target_state']['hp_current'] == 88
    preview = await request(client, f'{label}-original-preview', url+'/reaction-move-preview', headers, move)
    assert preview['cost_ft'] == 10 and preview['budget_ft'] == 15
    entered = await request(client, f'{label}-actual-maneuver-move', url+'/reaction', headers, move)
    prompt = entered['reaction_prompt']
    assert entered['pending_movement'] and prompt['trigger'] == 'readied_spell'
    assert prompt['reactor_character_id'] == holder.id and prompt['movement_owner_id'] == carrier.id
    assert prompt['target_id'] == enemy_id and rolls == before_release
    opening = await summary(db_session, maneuver_battle, observer, holder, enemy_id, rolls)
    assert opening['carrier_position'] == {'x': 4, 'y': 6} and opening['enemy_position'] == {'x': 5, 'y': 6}
    assert opening['hp'] == 88 and opening['enemy_slots'] == {'1st': slot} and opening['grapple_sources'] == [carrier.id]
    frame = movement_frame(combat, carrier.id, 0)
    assert frame['kind'] == 'reaction' and frame['source']['kind'] == 'maneuver' and frame['phase'] == 'ready'
    defender_view = resolve_counterspell_eligibility(reactor=observer, caster_id=enemy_id, combat=combat)
    assert defender_view['distance_ft'] == 60 and defender_view['can_counterspell']
    eligibility = enemy_shield_payment_choice(session, combat, session.game_state['enemies'][0],
        {'hit': True, 'd20': 10, 'attack_total': 16, 'target_ac': 15})
    assert eligibility == (('1st', 1) if slot else None)

    release = ready_choice(holder, combat, prompt, 'ready_spell')
    stage = await request(client, f'{label}-actual-ready-release', url+'/reaction', headers, release)
    current = await summary(db_session, maneuver_battle, observer, holder, enemy_id, rolls)
    moved = await request(client, f'{label}-original-move-replay', url+'/reaction', headers, move)
    effect = moved.get('reaction_movement_result') or moved['reaction_effect']
    bolt, = effect['ready_action_results']
    attack_result = bolt['attack_result']
    assert attack_result['d20'] == 10 and attack_result['attack_total'] == 16 and attack_result['target_ac'] == 15
    assert current['grapple_sources'] == [carrier.id] and current['superiority_dice'] == 2 and current['attacks_made'] == 1
    origins = [(f"damage:{damage['pending_attack_id']}", hero.id, damage),
        (f"ready:{declaration['request_id']}", holder.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        *[(f"reaction:{body['pending_reaction_id']}", actor.id, reaction_command_payload(ReactionRequest(**body)))
            for actor, body in ((carrier, move), (holder, release))]]
    fingerprints = {}
    for key, actor, payload in origins:
        receipt = combat_receipt(session, key)
        assert receipt and receipt.actor_character_id == actor and receipt.fingerprint == combat_command_fingerprint(payload)
        fingerprints[key] = receipt.fingerprint
    observed = {**current, 'carrier_id': carrier.id, 'dragged_enemy_id': enemy_id, 'shield_payment_eligible': eligibility,
        'pending_counterspell': bool(stage.get('pending_counterspell')), 'pending_movement': bool(stage.get('pending_movement')),
        'ready_damage': bolt['damage'], 'ready_attack': attack_result, 'move_cost_ft': effect['cost_ft'],
        'move_distance_ft': effect['distance_ft'], 'original_fingerprints': fingerprints}
    capture(f'{label}-observed', observed)
    if slot:
        assert observed['pending_counterspell'] and observed['pending_movement'], observed
        assert current['hp'] == 88 and current['enemy_slots'] == {'1st': 0}
        assert current['carrier_position'] == {'x': 4, 'y': 6} and current['enemy_position'] == {'x': 5, 'y': 6}
        assert bolt['damage'] == 0 and rolls == before_release + [(20, 10)]
    else:
        assert not observed['pending_counterspell'] and not observed['pending_movement']
        assert current['hp'] == 81 and current['enemy_slots'] == {'1st': 0}
        assert current['carrier_position'] == {'x': 3, 'y': 6} and current['enemy_position'] == {'x': 4, 'y': 6}
        assert bolt['damage'] == 7 and effect['distance_ft'] == effect['cost_ft'] == 10
        assert rolls == before_release + [(20, 10), (10, 3), (10, 4)]
