"""A delegated holder releases fixed rays during the same paid area displacement."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import saved, wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('watching', [False, True], ids=['immediate', 'counterspell-declined'])
async def test_delegated_planned_ready_ray_uses_the_actual_thunderwave_parent(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, watching):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    label = 'watched' if watching else 'immediate'
    url = f'/game/combat/{session.id}'
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for character in (hold, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.ability_scores = {**character.ability_scores, 'int': 16}
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    hold.known_spells = hold.prepared_spells = ['Scorching Ray']
    hold.cantrips, hold.spell_slots = [], {'2nd': 1}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if watching else []
    observer.spell_slots = {'3rd': 1} if watching else {}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy.update(char_class='Wizard', level=5, size='Medium', equipment={}, class_resources={}, concentration=None,
        conditions=[], condition_durations={}, ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6},
        'target': {'x': 3, 'y': 5}, hold.id: {'x': 6, 'y': 4}, observer.id: {'x': 15, 'y': 17}}
    combat.turn_order = [*combat.turn_order, {'character_id': observer.id, 'name': observer.name},
        {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    declaration = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        'ray_targeting': 'planned'})
    ready = await request(client, f'{label}-real-declaration', url+'/ready-action', headers, declaration)
    assert ready['turn_state']['action_used'] and not ready['turn_state']['reaction_used']
    await db_session.refresh(hold)
    assert hold.spell_slots == {'2nd': 0} and hold.concentration is not None
    ended = await request(client, f'{label}-end-holder-turn', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    controlled = await request(client, f'{label}-real-controller', f'/game/sessions/{session.id}/characters/{hold.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    assert controlled['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    rng, rolls = recorded_dice
    rng(d20=[20, 1, 10, 1, 1], damage=[5, 7, 3, 4])
    first_rolls = [(20, 20), (20, 1), (8, 5), (8, 7), (20, 10)]
    raw = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()), 'area_face_offset_ft': 5}
    proposal = await request(client, f'{label}-proposal', url+'/spell-roll', headers, raw)
    confirm = {'pending_spell_id': proposal['pending_spell_id']}
    first = await request(client, f'{label}-actual-confirm', url+'/spell-confirm', headers, confirm)
    opening = await saved(db_session, push_battle)
    await db_session.refresh(hold)
    assert hold.spell_slots == {'2nd': 0} and hold.concentration is None
    assert combat.turn_states[hold.id]['reaction_used'] and not combat.turn_states[hold.id].get('pending_ready_trigger')
    capture(f'{label}-autofocus-observed', {'hp': opening['game']['enemies'][0]['hp_current'],
        'position': opening['positions']['target'], 'enemy_slots': opening['game']['enemies'][0]['spell_slots'],
        'pending_counterspell': first.get('pending_counterspell'), 'dice': rolls.copy()})
    assert opening['game']['enemies'][0]['hp_current'] == 88 and opening['game']['enemies'][0]['spell_slots'] == {'1st': 0}
    if watching:
        assert first['pending_counterspell'] and first['pending_movement'] and first['pending_defense']
        assert opening['positions']['target'] == {'x': 4, 'y': 5} and rolls == first_rolls
        frozen = combat.turn_states[hold.id][FRAME]
        assert frozen['ready_action']['_ready_automatic_release'] is True
        assert '_ready_release_origin' not in frozen['ready_action']
        assert frozen['context']['pending']['ray_sequence']['index'] == 0
        assert await request(client, f'{label}-exact-waiting-confirm', url+'/spell-confirm', headers, confirm) == first
        decline = counter_choice(observer, combat, first['reaction_prompt'], 'decline')
        reply = await request(client, f'{label}-actual-decline', url+'/reaction', headers, decline)
        assert not reply.get('pending_movement') and reply['reaction_effect']['hit_blocked']
        assert await request(client, f'{label}-exact-decline', url+'/reaction', headers, decline) == reply
    else:
        assert not first.get('pending_counterspell') and not first.get('pending_movement')

    final = await request(client, f'{label}-final-confirm', url+'/spell-confirm', headers, confirm)
    assert await request(client, f'{label}-exact-final-confirm', url+'/spell-confirm', headers, confirm) == final
    assert await request(client, f'{label}-exact-proposal', url+'/spell-roll', headers, raw) == proposal
    wave = wave_facts(final, sentinel)
    forced = wave['forced_movement']
    assert wave['damage'] == 12 and forced['path'] == [{'x': 4, 'y': 5}, {'x': 5, 'y': 5}]
    finished, = forced['ready_action_results']
    beams = finished['dice_detail']['rays']
    assert [(beam['target_id'], beam['damage']) for beam in beams] == [('target', 0)] * 3
    assert beams[0]['attack_roll']['d20'] == 10 and beams[0]['attack_roll']['target_ac'] == 20
    assert finished['actor_id'] == hold.id and finished['reaction_effect']['hit_blocked']
    last = await saved(db_session, push_battle)
    assert last['positions']['target'] == {'x': 5, 'y': 5} and last['sentinel_hp'] == 94
    assert last['game']['enemies'][0]['hp_current'] == 88 and last['caster_slots'] == {'1st': 2}
    assert rolls == first_rolls + [(20, 1), (20, 1)]
    assert not any(key.startswith('reaction:ready-trigger:') and row.actor_character_id == hold.id
        for key, row in read_gameplay_state(session).adjudication.combat_commands.items())
