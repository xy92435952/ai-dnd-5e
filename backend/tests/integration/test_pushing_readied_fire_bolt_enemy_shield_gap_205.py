"""Native active Pushing Attack permits a blockable readied Fire Bolt Shield."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import ReactionRequest, ReadyActionRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_pushing_enemy_ready_shield_counters_191 import stored
from tests.integration.test_pushing_indomitable_hazards import battle, pushing_battle, trip_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slot', [1, 0], ids=['prepared-shield', 'no-slot-control'])
async def test_active_paid_pushing_waits_for_shield_on_readied_fire_bolt(
        client, db_session, pushing_battle, combat_turn_intent, recorded_dice, slot):
    session, combat, hero, observer, headers, url, attack_body = pushing_battle
    label = f'fire-bolt-slot-{slot}'
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(name='Pushed Shield Wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': slot}, size='Medium',
        conditions=[], condition_durations={}, concentration=None)
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for character in (hold, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.ability_scores = {**character.ability_scores, 'int': 16}
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    hold.known_spells, hold.prepared_spells, hold.cantrips, hold.spell_slots = [], [], ['Fire Bolt'], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    target_id = wizard['id']
    combat.entity_positions = {**combat.entity_positions, target_id: {'x': 5, 'y': 6},
        observer.id: {'x': 15, 'y': 19}, hold.id: {'x': 7, 'y': 6}}
    combat.grid_data = {}
    combat.turn_order = [*combat.turn_order, {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    original_distance = resolve_counterspell_eligibility(reactor=observer, caster_id=hold.id, combat=combat)
    assert original_distance['distance_ft'] == 65 and not original_distance['can_counterspell']
    declaration = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell',
        'target_id': target_id, 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    prepared = await request(client, f'{label}-declare', url+'/ready-action', headers, declaration)
    assert prepared['turn_state']['action_used'] and not prepared['turn_state']['reaction_used']
    ended = await request(client, f'{label}-end-declaring-turn', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    await db_session.refresh(combat)

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 10], damage=[3, 3, 3, 3, 4])
    initial_rolls = [(20, 19), (20, 1), (6, 3), (6, 3), (10, 3)]
    attack_request = {**attack_body, 'target_id': target_id, 'expected_turn_token': turn_token(combat)}
    armed = await request(client, f'{label}-active-hit', url+'/attack-roll', headers, attack_request)
    assert armed['pending_maneuver'] and not armed.get('pending_counterspell')
    maneuver = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': target_id, 'maneuver_distance_ft': 15,
        'pending_reaction_id': armed['reaction_prompt']['pending_reaction_id']}
    selected = await request(client, f'{label}-real-push-selection', url+'/reaction', headers, maneuver)
    assert selected['maneuver']['save_result']['d20'] == 1
    damage_request = {'pending_attack_id': armed['pending_attack_id']}
    root = await request(client, f'{label}-original-damage', url+'/damage-roll', headers, damage_request)
    prompt = root['reaction_prompt']
    assert root['pending_pushing'] and root['pending_movement'] and prompt['trigger'] == 'readied_spell'
    assert root['total_damage'] == 12 and prompt['reactor_character_id'] == hold.id
    assert rolls == initial_rolls
    opening = await stored(db_session, pushing_battle)
    pushing = movement_frame(combat, target_id, 0)
    assert pushing['kind'] == 'pushing' and pushing['source']['owner_id'] == hero.id
    assert pushing['source']['pending_attack_id'] == damage_request['pending_attack_id']
    assert opening['positions'][target_id] == {'x': 5, 'y': 7}
    assert opening['state']['enemies'][0]['hp_current'] == 88 and opening['state']['enemies'][0]['spell_slots'] == {'1st': slot}
    current_distance = resolve_counterspell_eligibility(reactor=observer, caster_id=target_id, combat=combat)
    assert current_distance['distance_ft'] == 60 and current_distance['can_counterspell']
    eligibility = enemy_shield_payment_choice(session, combat, opening['state']['enemies'][0],
        {'hit': True, 'd20': 10, 'target_ac': 15, 'attack_total': 16})
    assert eligibility == (('1st', 1) if slot else None)

    release = ready_choice(hold, combat, prompt, 'ready_spell')
    stage = await request(client, f'{label}-real-ready-release', url+'/reaction', headers, release)
    current = await stored(db_session, pushing_battle)
    snapped = await request(client, f'{label}-read-original-damage', url+'/damage-roll', headers, damage_request)
    ready, = snapped['maneuver_effect']['ready_action_results']
    attack = ready['attack_result']
    assert attack['d20'] == 10 and attack['attack_total'] == 16 and attack['target_ac'] == 15
    assert snapped['total_damage'] == 12 and current['hero_resources']['superiority_dice_remaining'] == 2
    origins = [
        (f"ready:{declaration['request_id']}", hold.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        (f"damage:{damage_request['pending_attack_id']}", hero.id, damage_request),
        (f"reaction:{maneuver['pending_reaction_id']}", hero.id, reaction_command_payload(ReactionRequest(**maneuver))),
        (f"reaction:{release['pending_reaction_id']}", hold.id, reaction_command_payload(ReactionRequest(**release))),
    ]
    fingerprints = {}
    for key, actor, payload in origins:
        receipt = combat_receipt(session, key)
        assert receipt.actor_character_id == actor and receipt.fingerprint == combat_command_fingerprint(payload)
        fingerprints[key] = receipt.fingerprint

    wizard = current['state']['enemies'][0]
    observed = {'enemy_hp': wizard['hp_current'], 'enemy_slots': wizard['spell_slots'], 'eligibility': eligibility,
        'position': current['positions'][target_id], 'distance_ft': snapped['maneuver_effect']['distance_ft'],
        'weapon_damage': snapped['total_damage'], 'ready_damage': ready['damage'], 'ready_attack': attack,
        'pending_counterspell': bool(stage.get('pending_counterspell')), 'pending_pushing': bool(stage.get('pending_pushing')),
        'pending_movement': bool(stage.get('pending_movement')), 'held_reaction_paid': current['turns'][hold.id]['reaction_used'],
        'caster_slots': current['caster_slots'], 'dice': rolls.copy(), 'original_fingerprints': fingerprints}
    capture(f'{label}-observed', observed)
    assert observed['held_reaction_paid'] and observed['caster_slots'] == {'3rd': 1}
    if slot:
        assert observed['pending_counterspell'] and observed['pending_pushing'] and observed['pending_movement'], observed
        assert observed['enemy_hp'] == 88 and observed['enemy_slots'] == {'1st': 0}
        assert observed['position'] == {'x': 5, 'y': 7} and observed['distance_ft'] == 5
        assert observed['ready_damage'] == 0 and rolls == initial_rolls + [(20, 10)]
    else:
        assert not observed['pending_counterspell'] and not observed['pending_pushing'] and not observed['pending_movement']
        assert observed['enemy_hp'] == 81 and observed['enemy_slots'] == {'1st': 0}
        assert observed['position'] == {'x': 5, 'y': 9} and observed['distance_ft'] == 15
        assert observed['ready_damage'] == 7 and rolls == initial_rolls + [(20, 10), (10, 3), (10, 4)]
