"""Delayed AI areas use the battlefield on the completion turn."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, GameLog
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_slow_ai_spell_delay import post, turn
from tests.integration.test_slow_turn_budget_380 import slowed_fighter  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('slowed_fighter', ['knight'], indirect=True)
@pytest.mark.parametrize('mode', ['keep-center', 'new-center', 'handoff', 'cube', 'direction', 'clear-wall', 'cylinder', 'sleep', 'manual-center', 'manual-keep', 'manual-cube'])
async def test_delayed_allied_area_aim_uses_live_occupants(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, mode):
    session, caster, combat, headers, url, _ = slowed_fighter
    manual = mode.startswith('manual-')
    cube = mode in {'cube', 'manual-cube'}
    spell, level, slot, damage = {
        'manual-cube': ('Slow', 3, '3rd', 0),
        'cube': ('Slow', 3, '3rd', 0), 'direction': ('Thunderwave', 1, '1st', 6),
        'clear-wall': ('Fireball', 3, '3rd', 24), 'cylinder': ('Ice Storm', 4, '4th', 18),
        'sleep': ('Sleep', 1, '1st', 0),
    }.get(mode, ('Shatter', 2, '2nd', 9))
    caster.char_class, caster.subclass = 'Wizard', None
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = [spell]
    caster.spell_slots = {slot: 2}
    caster.equipment = {'gear': ['Component Pouch']}
    new_hp = 14 if mode == 'sleep' else 100
    new_target = {'id': 'new-target', 'name': 'New occupant', 'hp_current': new_hp,
        'ability_scores': {'con': 10, 'wis': 10, 'dex': 10}, 'derived': {'hp_max': 100, 'ac': 10}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], new_target]}
    start_target = {'x': 9 if cube or mode in {'clear-wall', 'cylinder'} else 7, 'y': 5}
    caster_x = {'keep-center': 4, 'manual-keep': 4, 'clear-wall': 3, 'cylinder': 3}.get(mode, 5)
    combat.entity_positions = {caster.id: {'x': caster_x, 'y': 5}, 'target': start_target,
        'new-target': {'x': 17, 'y': 10}}
    # Fireball initially stops short of the chosen point. The wall disappears before completion.
    if mode == 'clear-wall':
        combat.grid_data = {f'6_{y}': 'wall' for y in range(12)}
    await db_session.commit()
    center = '9_5:east' if cube else {'clear-wall': '9_5', 'cylinder': '9_5_40'}.get(mode, '7_5')
    decision = {'action_type': 'spell', 'action_name': spell, 'target_id': 'target',
        'spell_level': level, 'aoe_center': center, '_planned': True}
    decide = AsyncMock(return_value=decision)
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    ctrl = f'/game/sessions/{session.id}/characters/{caster.id}'
    combat_server_dice(d20=[11, 20], damage=[3])
    if mode == 'handoff':
        staged = await post(client, url, headers, 'spell-roll', {**turn(combat),
            'request_id': str(uuid4()), 'caster_id': caster.id, 'spell_name': spell,
            'spell_level': level, 'target_id': 'target', 'aoe_center': center})
        declaration = {'pending_spell_id': staged['pending_spell_id']}
        declaration_route = 'spell-confirm'
    else:
        await post(client, ctrl, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        declaration = turn(combat)
        declaration_route = 'ai-turn'
    delayed = await post(client, url, headers, declaration_route, declaration)
    assert (delayed.get('dice_detail') or delayed['spell_result']['dice'])['slow_spell_delayed']
    if manual:
        await post(client, ctrl, headers, 'controller', {'kind': 'human'})
    await db_session.refresh(combat)
    if mode == 'handoff':
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await post(client, ctrl, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        await db_session.refresh(combat)
    decide.return_value = {'action_type': 'end_turn', '_planned': True}
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    replacement = {'keep-center': (8, 5), 'manual-keep': (8, 5), 'direction': (3, 5),
        'clear-wall': (12, 5), 'cube': (4, 10), 'manual-cube': (4, 10),
        'cylinder': (5, 11), 'sleep': (4, 10)}.get(mode, (4, 8))
    position = dict(zip(('x', 'y'), replacement))
    if mode == 'cylinder':
        position['z'] = 40
    positions = {**combat.entity_positions, 'target': {'x': 18, 'y': 11}, 'new-target': position}
    if cube or mode in {'cylinder', 'sleep'}:
        positions.pop('target')  # The original creature no longer occupies the battlefield.
    combat.entity_positions = positions
    if mode == 'clear-wall':
        combat.grid_data = {}
    if mode == 'direction':
        combat.grid_data = {'6_5': 'wall'}
    await db_session.commit()
    if mode == 'clear-wall':
        snapshot = await client.get(url, headers=headers)
        assert snapshot.status_code == 200 and '_slow_area_aim' not in snapshot.text

    combat_server_dice(d20=[1, 1], damage=[3])
    completion, completion_route = turn(combat), 'ai-turn'
    if manual:
        snapshot = await client.get(url, headers=headers)
        [held] = snapshot.json()['turn_states'][caster.id]['slow_spell_completions']
        completion, completion_route = {'pending_spell_id': held['pending_spell_id']}, 'spell-confirm'
        if mode == 'manual-center':
            completion['completion_aoe_center'] = '4_8'
        if cube:
            completion.update(completion_aoe_center='4_10_0:east', completion_target_ids=['new-target'])
    result = await post(client, url, headers, completion_route, completion)
    if manual:
        assert held['aoe_center'] == center
        assert result['turn_state']['action_used']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert result['damage'] == damage, result
    assert caster.spell_slots == {slot: 1}
    old, new = session.game_state['enemies']
    assert old['hp_current'] == 100 and new['hp_current'] == new_hp - damage
    assert 'slowed' not in old.get('conditions', [])
    if cube:
        assert 'slowed' in new['conditions']
    if mode == 'sleep':
        assert 'unconscious' in new.get('conditions', []) and 'unconscious' not in old.get('conditions', [])
    if mode == 'direction':
        assert combat.entity_positions['new-target'] == {'x': 1, 'y': 5}
    if mode == 'clear-wall':
        assert result['spell_result']['dice']['area_center'] == {'x': 9, 'y': 5}
    if mode == 'cylinder':
        assert result['spell_result']['dice']['area_origin'] == {'x': 5, 'y': 11, 'z': 40}
    assert await post(client, url, headers, completion_route, completion) == result
    assert await post(client, url, headers, declaration_route, declaration) == delayed
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert [row.dice_result['total'] for row in logs if (row.dice_result or {}).get('slow_spell_delay_check')] == [11]


async def test_delayed_enemy_shatter_chooses_a_new_center_after_counterspell_is_declined(
        client, db_session, spell_battle, combat_server_dice, monkeypatch):
    session, hero, combat, headers, command = spell_battle
    hero.level = 7
    hero.known_spells = hero.prepared_spells = ['Slow', 'Counterspell']
    hero.spell_slots = {'3rd': 2}
    hero.derived = calc_derived('Wizard', 7, hero.ability_scores)
    hero.hp_current = 50
    ally = Character(id=str(uuid4()), session_id=session.id, name='Visible ally', char_class='Fighter',
        race='Human', level=5, is_player=False, ability_scores={'con': 10},
        derived={'hp_max': 100, 'ac': 10}, hp_current=100)
    db_session.add(ally)
    enemy = {**session.game_state['enemies'][0], 'char_class': 'Wizard', 'level': 7,
        'known_spells': ['Shatter'], 'spell_slots': {'2nd': 2}, 'equipment': {'gear': ['Component Pouch']},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'}}
    session.game_state = {**session.game_state, 'enemies': [enemy], 'companion_ids': [ally.id]}
    combat.entity_positions = {hero.id: {'x': 7, 'y': 5}, 'target': {'x': 5, 'y': 5}, ally.id: {'x': 4, 'y': 9}}
    await db_session.commit()
    decide = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Shatter', 'target_id': hero.id,
        'aoe_center': '7_5', 'spell_level': 2, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1])
    slow = await post(client, url, headers, 'spell', {**command, 'spell_name': 'Slow', 'spell_level': 3,
        'aoe_center': '4_5'})
    assert not slow['target_results'][0]['save']['success']
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    declaration = turn(combat)
    combat_server_dice(d20=[11, 20], damage=[3])
    pending = await post(client, url, headers, 'ai-turn', declaration)
    assert pending['pending_counterspell']
    reaction = await prompt(client, session, hero, headers)
    answer = choice(hero, combat, reaction, 'decline')
    declined = await react(client, session, headers, answer)
    assert await react(client, session, headers, answer) == declined
    original = await post(client, url, headers, 'ai-turn', declaration)
    assert original['spell_result']['dice']['slow_spell_delayed']
    await db_session.refresh(combat)
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    combat.grid_data = {'6_5': 'wall'}
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 4, 'y': 8}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    completion = turn(combat)
    final = await post(client, url, headers, 'ai-turn', completion)
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    await db_session.refresh(session)
    assert hero.hp_current == 50 and ally.hp_current == 91, final
    assert not final.get('pending_counterspell')
    assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': 1} and hero.spell_slots == {'3rd': 1}
    assert await post(client, url, headers, 'ai-turn', completion) == final
    assert await post(client, url, headers, 'ai-turn', declaration) == original
