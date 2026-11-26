"""A delegated Ready holder releases Fire Bolt on a genuine paid area push."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_spell_hit_service import FRAME
from services.gameplay_domain import read_gameplay_state
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import saved, wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('watching', [False, True], ids=['shield-resolves', 'counterspell-offered'])
async def test_thunderwave_delegated_fire_bolt_uses_only_real_parent_receipts(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, watching):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    label = 'watched' if watching else 'immediate'
    url = f'/game/combat/{session.id}'
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for character in (hold, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    hold.name = 'Delegated Fire Wizard'
    hold.known_spells, hold.prepared_spells, hold.cantrips, hold.spell_slots = [], [], ['Fire Bolt'], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if watching else []
    observer.spell_slots = {'3rd': 1} if watching else {}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(char_class='Wizard', level=5, size='Medium', equipment={}, class_resources={},
        conditions=[], condition_durations={}, ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6},
        'target': {'x': 3, 'y': 5}, hold.id: {'x': 6, 'y': 4}, observer.id: {'x': 15, 'y': 17}}
    combat.turn_order = [*combat.turn_order, {'character_id': observer.id, 'name': observer.name},
        {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order)-1
    await db_session.commit()

    declare = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell', 'target_id': 'target',
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    await request(client, f'{label}-ready-declaration', url+'/ready-action', headers, declare)
    ended = await request(client, f'{label}-end-holder-turn', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    control = await request(client, f'{label}-actual-controller', f'/game/sessions/{session.id}/characters/{hold.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    assert control['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    rng, rolls = recorded_dice
    rng(d20=[20, 1, 10], damage=[5, 7, 3, 4])
    raw = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()), 'area_face_offset_ft': 5}
    prep = await request(client, f'{label}-spell-roll', url+'/spell-roll', headers, raw)
    confirm = {'pending_spell_id': prep['pending_spell_id']}
    first = await request(client, f'{label}-original-confirm', url+'/spell-confirm', headers, confirm)
    await db_session.refresh(combat)
    await db_session.refresh(hold)
    assert hold.concentration is None and not combat.turn_states[hold.id].get('pending_ready_trigger')
    assert combat.turn_states[hold.id]['reaction_used']
    assert rolls == [(20, 20), (20, 1), (8, 5), (8, 7), (20, 10)]
    if watching:
        assert first['pending_counterspell'] and first['pending_movement'] and first['pending_defense']
        assert combat.entity_positions['target'] == {'x': 4, 'y': 5}
        frozen = combat.turn_states[hold.id][FRAME]
        assert frozen['ready_action']['_ready_automatic_release'] is True
        assert '_ready_release_origin' not in frozen['ready_action']
        current = await saved(db_session, push_battle)
        assert current['game']['enemies'][0]['hp_current'] == 88
        assert await request(client, f'{label}-waiting-confirm-replay', url+'/spell-confirm', headers, confirm) == first
        decline = counter_choice(observer, combat, first['reaction_prompt'], 'decline')
        child = await request(client, f'{label}-actual-decline', url+'/reaction', headers, decline)
        assert not child.get('pending_counterspell') and not child.get('pending_movement')
        assert await request(client, f'{label}-exact-decline-replay', url+'/reaction', headers, decline) == child
    else:
        assert not first.get('pending_counterspell') and not first.get('pending_movement')

    final = await request(client, f'{label}-final-confirm', url+'/spell-confirm', headers, confirm)
    assert await request(client, f'{label}-exact-confirm-replay', url+'/spell-confirm', headers, confirm) == final
    target = wave_facts(final, sentinel)
    push = target['forced_movement']
    ready, = push['ready_action_results']
    assert target['damage'] == 12 and push['path'] == [{'x': 4, 'y': 5}, {'x': 5, 'y': 5}]
    assert ready['actor_id'] == hold.id and ready['target_id'] == 'target' and ready['damage'] == 0
    assert ready['attack_result']['d20'] == 10 and ready['attack_result']['target_ac'] == 20
    assert ready['reaction_effect']['hit_blocked']
    end = await saved(db_session, push_battle)
    assert end['positions']['target'] == {'x': 5, 'y': 5} and end['sentinel_hp'] == 94
    assert end['game']['enemies'][0]['hp_current'] == 88 and end['game']['enemies'][0]['spell_slots'] == {'1st': 0}
    assert end['caster_slots'] == {'1st': 2} and rolls == [(20, 20), (20, 1), (8, 5), (8, 7), (20, 10)]
    assert not any(key.startswith('reaction:ready-trigger:') and row.actor_character_id == hold.id
        for key, row in read_gameplay_state(session).adjudication.combat_commands.items())
