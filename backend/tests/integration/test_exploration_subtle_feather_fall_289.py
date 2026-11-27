"""Exploration Feather Fall keeps the material and its visible counterspell trigger."""
from copy import deepcopy

import pytest

from schemas.gameplay import WorldEntity
from services.character_control_service import set_character_control
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from services.world_state_service import current_location_id
from tests.integration.test_feather_fall_group_166 import authored_group, snapshot  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_mending_targets import scene

pytestmark = pytest.mark.integration


def subtle_sorcerer(session, caster):
    caster.char_class, caster.level, caster.subclass = 'Sorcerer', 5, 'Draconic Bloodline'
    caster.conditions = ['silenced']
    caster.known_spells, caster.prepared_spells = ['Feather Fall'], []
    caster.class_resources = {'metamagic_known': ['subtle', 'quickened'], 'sorcery_points': 5}
    caster.equipment = {'gear': ['Small Feather']}
    set_character_control(session, caster, user_id=session.user_id)


def install_countering_enemy(session, caster, positions):
    enemy = {'id': '!npc-feather-counter', 'source_monster_id': 'feather-observer', 'name': 'Feather observer',
        'hp_current': 25, 'char_class': 'Wizard', 'known_spells': ['Counterspell'],
        'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1},
        'derived': {'spell_ability': 'int', 'ability_modifiers': {'int': 3}},
        'conditions': [], 'equipment': {}, 'class_resources': {}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    state = read_gameplay_state(session)
    state.world.entities['feather-observer'] = WorldEntity(id='feather-observer', kind='npc', name=enemy['name'],
        location_id=current_location_id(session))
    write_gameplay_state(session, state)
    scene(session, caster, {**positions, 'feather-observer': {'x': 8, 'y': 5, 'z': 20}})


@pytest.mark.parametrize('counter_reply', ['decline', 'counterspell'])
async def test_exploration_fall_group_waits_for_visible_material_counterspell(client, db_session,
        authored_group, counter_reply):
    session, caster, first, second, headers, url, root, queues, rolls, dm = authored_group
    subtle_sorcerer(session, caster)
    first.char_class, first.level = 'Wizard', 5
    first.known_spells = first.prepared_spells = ['Counterspell']
    first.spell_slots = {'3rd': 1}
    first.conditions, first.class_resources, first.equipment = [], {}, {}
    install_countering_enemy(session, caster, {actor.id: {'x': 5 + offset, 'y': 5, 'z': 20}
        for offset, actor in enumerate((caster, first, second))})
    await db_session.commit()
    started = await client.post('/game/action', headers=headers, json=root)
    assert started.status_code == 200, started.text
    offered = started.json()['exploration_reaction_prompt']
    assert offered['reactor_character_id'] == caster.id
    assert [option.get('metamagic') for option in offered['options']] == ['subtle']
    assert {row['id'] for row in offered['falling_targets']} == {first.id, second.id}
    frozen = list(rolls)
    path = url + '/exploration-reaction'
    choice = {'prompt_id': offered['id'], 'character_id': caster.id, 'reaction_type': 'feather_fall',
        'target_ids': [second.id], 'metamagic': 'subtle'}
    waiting = await client.post(path, headers=headers, json=choice)
    assert waiting.status_code == 200 and waiting.json()['pending_damage'], waiting.text
    counter = waiting.json()['exploration_reaction_prompt']
    assert counter['caster_id'] == '!npc-feather-counter' and counter['reactor_character_id'] == first.id
    assert '_exploration_feather_fall_counterspell' not in str(waiting.json())
    await snapshot(db_session, session, [caster, first, second])
    assert first.hp_current == second.hp_current == 30
    assert caster.spell_slots == {'1st': 1} and caster.class_resources['sorcery_points'] == 4
    assert caster.equipment == {'gear': ['Small Feather']}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    exact_wait = await client.post(path, headers=headers, json=choice)
    assert exact_wait.status_code == 200 and exact_wait.json() == waiting.json()
    # The already-paid spell must finish even if its caster puts the material away.
    caster.equipment = {}
    await db_session.commit()
    answer = {'prompt_id': counter['id'], 'character_id': first.id, 'reaction_type': counter_reply,
        **({'spell_slot_level': 3} if counter_reply == 'counterspell' else {})}
    done = await client.post(path, headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_damage'], done.text
    assert not done.json()['exploration_reaction_prompt']
    terminal = await snapshot(db_session, session, [caster, first, second])
    rescued = counter_reply == 'counterspell'
    assert first.hp_current == 24 and second.hp_current == (30 if rescued else 22)
    assert first.spell_slots == {'3rd': int(not rescued)} and not windows(session)
    assert rolls == frozen and not any(queues.values())
    protected = [row['target_id'] for row in done.json()['target_results'] if row.get('protected')]
    assert protected == ([second.id] if rescued else [])
    reread = await client.post(path, headers=headers, json=choice)
    assert reread.status_code == 200 and not reread.json()['pending_damage']
    assert reread.json()['reaction_effect']['metamagic'] == 'subtle'
    assert bool(reread.json()['reaction_effect'].get('counterspelled')) == (not rescued)
    assert (await client.post(path, headers=headers, json=answer)).json() == done.json()
    assert (await client.post(path, headers=headers, json={**choice, 'target_ids': [first.id]})).status_code == 409
    assert (await client.post(path, headers=headers, json={**choice, 'metamagic': None})).status_code == 409
    original = await client.post('/game/action', headers=headers, json=root)
    assert original.status_code == 200 and not original.json()['exploration_reaction_prompt']
    assert await snapshot(db_session, session, [caster, first, second]) == terminal
    dm.assert_awaited_once()


async def test_saved_single_fall_cannot_hide_subtle_feather_from_visible_enemy(client, db_session, falling):
    session, caster, target, headers, url, body = falling
    subtle_sorcerer(session, caster)
    install_countering_enemy(session, caster, {caster.id: {'x': 5, 'y': 5, 'z': 20},
        target.id: {'x': 6, 'y': 5, 'z': 20}})
    original_hp = target.hp_current
    await db_session.commit()
    fresh = await client.get(url, headers=headers)
    options = fresh.json()['game_state']['pending_exploration_reaction']['options']
    assert [row.get('metamagic') for row in options] == ['subtle']
    selected = {**body, 'metamagic': 'subtle'}
    path = url + '/exploration-reaction'
    response = await client.post(path, headers=headers, json=selected)
    assert response.status_code == 200 and not response.json()['exploration_reaction_prompt'], response.text
    assert response.json()['reaction_effect']['counterspelled']
    for item in (caster, target, session):
        await db_session.refresh(item)
    assert target.hp_current == original_hp - 6
    assert caster.spell_slots == {'1st': 0} and caster.class_resources['sorcery_points'] == 4
    assert caster.equipment == {'gear': ['Small Feather']}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert not windows(session)
    assert (await client.post(path, headers=headers, json=selected)).json() == response.json()
    assert (await client.post(path, headers=headers, json=body)).status_code == 409
