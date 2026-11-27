"""The pending lower-ring check belongs to the paid observer in world return damage."""
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_mending_targets import companion, scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_world_absorb_counter_165 import begin_absorb, public_only, world_counter  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('use', [True, False], ids=['use', 'keep'])
async def test_paid_world_absorb_counter_can_wait_for_an_existing_bardic_die(client, db_session, world_counter, use):
    session, hero, peer, headers, _, queues, rolls, _ = world_counter
    second = await companion(db_session, session, hero)
    second.name, second.is_player, second.user_id = 'Other return observer', True, session.user_id
    second.char_class, second.level = 'Wizard', 7
    second.known_spells = second.prepared_spells = ['Counterspell']
    for actor in (peer, second):
        actor.ability_scores = {**actor.ability_scores, 'int': 16}
        actor.derived = calc_derived('Wizard', 7, actor.ability_scores)
        actor.spell_slots = {'3rd': 1, '4th': 1}
        actor.class_resources = {'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1,
            'source_character_id': 'prior-bard', 'source_character_name': 'Prior bard'}}
    session.game_state = {**session.game_state, 'companion_ids': [peer.id, second.id]}
    point = read_gameplay_state(session).world.physical_scene.positions[hero.id]
    scene(session, hero, {hero.id: point.model_dump(),
        peer.id: {'x': point.x+1, 'y': point.y}, second.id: {'x': point.x, 'y': point.y+1}})
    await db_session.commit()
    queues[20].append(9)
    if use:
        queues[6].append(2)
    url, parent, absorb, opened = await begin_absorb(client, world_counter)
    child = url+'/exploration-reaction'
    first = opened.json()['exploration_reaction_prompt']
    body = {'prompt_id': first['id'], 'character_id': first['reactor_character_id'],
            'reaction_type': 'counterspell', 'spell_slot_level': 4}
    next_step = await request(client, f'{use}-earth-first', child, headers, body)
    original = next_step['exploration_reaction_prompt']
    assert original['spell_level'] == 4
    lower = {'prompt_id': original['id'], 'character_id': original['reactor_character_id'],
             'reaction_type': 'counterspell', 'spell_slot_level': 3}
    waiting = await request(client, f'{use}-earth-lower', child, headers, lower)
    saved = waiting['exploration_reaction_prompt']
    await db_session.refresh(hero)
    assert hero.hp_current == 100
    assert saved and saved['type'] == 'bardic_counterspell_check'
    assert saved['check_roll'] == {'d20': 9, 'rolls': [9], 'modifier': 3, 'feature_bonus': 0, 'total': 12}
    assert saved['target_id'] == body['character_id']
    assert 'success' not in saved and 'dc' not in saved['check_roll']
    public_only(saved)
    board = await request(client, f'{use}-earth-refresh', url, headers)
    assert board['game_state']['pending_exploration_reaction']['id'] == saved['id']
    assert await request(client, f'{use}-earth-exact-lower', child, headers, lower) == waiting
    choice = {'prompt_id': saved['id'], 'character_id': lower['character_id'], 'target_id': saved['target_id'],
        'reaction_type': 'bardic_counterspell_check' if use else 'decline'}
    frozen = deepcopy(rolls)
    await request(client, f'{use}-earth-wrong-target', child, headers, {**choice, 'target_id': hero.id}, status=409)
    assert rolls == frozen
    terminal = await request(client, f'{use}-earth-check-choice', child, headers, choice)
    assert terminal['exploration_reaction_prompt'] is None
    assert await request(client, f'{use}-earth-exact-check', child, headers, choice) == terminal
    done = await request(client, f'{use}-earth-restored-source', url+'/banishment-returns', headers, parent)
    assert done['damage'] == (6 if use else 12)
    await db_session.refresh(hero)
    assert hero.hp_current == (94 if use else 88)
    reactor, other = (peer, second) if peer.id == choice['character_id'] else (second, peer)
    await db_session.refresh(reactor)
    await db_session.refresh(other)
    assert reactor.class_resources['bardic_inspiration']['uses_remaining'] == (0 if use else 1)
    assert reactor.spell_slots == {'3rd': 0, '4th': 1} and other.spell_slots == {'3rd': 1, '4th': 0}
    assert rolls == frozen + ([(6,2)] if use else [])
    capture(f'{use}-earth-final', {'dice':rolls,'hp':hero.hp_current,'slots':reactor.spell_slots})
