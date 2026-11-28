"""Paid AI spells acquire legal live targets when Slow delays completion."""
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
@pytest.mark.parametrize(('origin', 'spell', 'level', 'slot', 'damage'), [
    ('ai', 'Magic Missile', 1, '1st', 12),
    ('ai', 'Scorching Ray', 2, '2nd', 18),
    ('manual', 'Scorching Ray', 2, '2nd', 18),
    ('ai', 'Ray of Frost', 0, None, 6),
    ('player', 'Magic Missile', 1, '1st', 12),
])
async def test_automatic_ally_retargets_a_paid_spell_at_completion(
        client, db_session, slowed_fighter, combat_server_dice, monkeypatch, origin, spell, level, slot, damage):
    session, caster, combat, headers, url, _ = slowed_fighter
    caster.cantrips = [spell] if not level else []
    caster.known_spells = caster.prepared_spells = [spell] if level else []
    caster.spell_slots = {slot: 2} if slot else {}
    caster.equipment = {'gear': ['Component Pouch']}
    extra = {'id': 'substitute', 'name': 'Visible hostile', 'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10}}
    enemies = [*session.game_state['enemies'], extra]
    positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5}, 'substitute': {'x': 4, 'y': 7}}
    decision = {'action_type': 'spell', 'action_name': spell, 'target_id': 'target', 'spell_level': level, '_planned': True}
    if spell == 'Scorching Ray':
        enemies.append({**extra, 'id': 'kept', 'name': 'Second visible hostile'})
        positions['kept'] = {'x': 3, 'y': 7}
        decision['_ray_targets'] = ['target', 'substitute', 'kept']
    combat.entity_positions = positions
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    decide = AsyncMock(return_value=decision)
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    control = f'/game/sessions/{session.id}/characters/{caster.id}'
    combat_server_dice(d20=[11, 20], damage=[3])
    if origin in {'ai', 'manual'}:
        await post(client, control, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        declaration_route, declaration = 'ai-turn', turn(combat)
    else:
        request = {**turn(combat), 'caster_id': caster.id, 'request_id': str(uuid4()),
            'spell_name': spell, 'spell_level': level, 'target_id': 'target'}
        proposal = await post(client, url, headers, 'spell-roll', request)
        declaration_route, declaration = 'spell-confirm', {'pending_spell_id': proposal['pending_spell_id']}
    delay = await post(client, url, headers, declaration_route, declaration)
    assert (delay.get('dice_detail') or delay['spell_result']['dice'])['slow_spell_delayed']
    if origin == 'manual':
        await post(client, control, headers, 'controller', {'kind': 'human'})
    await db_session.refresh(combat)
    if origin == 'player':
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await post(client, control, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
        await db_session.refresh(combat)
    decide.return_value = {'action_type': 'end_turn', '_planned': True}
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    combat.grid_data = {'6_5': 'wall'}
    await db_session.commit()
    combat_server_dice(d20=[15, 15, 15], damage=[3])
    completion, completion_route = turn(combat), 'ai-turn'
    if origin == 'manual':
        [held] = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]['slow_spell_completions']
        completion, completion_route = {'pending_spell_id': held['pending_spell_id'],
            'completion_target_ids': ['kept', 'substitute', 'kept']}, 'spell-confirm'
    result = await post(client, url, headers, completion_route, completion)
    if origin == 'manual':
        assert held['target_allocation'] == {'kind': 'ray', 'targets': ['target', 'substitute', 'kept']}
    assert result['damage'] == damage, result
    await db_session.refresh(session)
    hp = {enemy['id']: enemy['hp_current'] for enemy in session.game_state['enemies']}
    expected_hp = {'target': 100, 'substitute': 100 - damage}
    if spell == 'Scorching Ray':
        order = ['kept', 'substitute', 'kept'] if origin == 'manual' else ['substitute', 'substitute', 'kept']
        expected_hp.update({target: 100 - 6 * order.count(target) for target in order})
        rays = result['spell_result']['dice']['rays']
        assert [ray['target_id'] for ray in rays] == order
    assert hp == expected_hp
    await db_session.refresh(caster)
    assert dict(caster.spell_slots or {}) == ({slot: 1} if slot else {})
    assert await post(client, url, headers, completion_route, completion) == result
    assert await post(client, url, headers, declaration_route, declaration) == delay
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    assert [row.dice_result['total'] for row in logs
        if (row.dice_result or {}).get('slow_spell_delay_check')] == [11]


@pytest.mark.parametrize('pending_counter', [False, True])
async def test_enemy_ai_replaces_an_original_target_behind_total_cover(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, pending_counter):
    session, hero, combat, headers, spell = spell_battle
    hero.level = 7
    hero.known_spells = hero.prepared_spells = ['Slow', 'Counterspell'] if pending_counter else ['Slow']
    hero.spell_slots = {'3rd': 2}
    hero.derived = calc_derived('Wizard', 7, hero.ability_scores)
    initial_hp = hero.hp_current
    ally = Character(id=str(uuid4()), session_id=session.id, name='Visible ally', char_class='Fighter',
        race='Human', level=5, is_player=False, ability_scores={'con': 10}, derived={'hp_max': 100, 'ac': 10},
        hp_current=100)
    db_session.add(ally)
    enemy = {**session.game_state['enemies'][0], 'char_class': 'Wizard', 'level': 7,
        'known_spells': ['Magic Missile'], 'spell_slots': {'1st': 2},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'}}
    session.game_state = {**session.game_state, 'enemies': [enemy], 'companion_ids': [ally.id]}
    combat.entity_positions = {hero.id: {'x': 7, 'y': 5}, 'target': {'x': 5, 'y': 5}, ally.id: {'x': 4, 'y': 7}}
    await db_session.commit()
    decide = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Magic Missile',
        'target_id': hero.id, 'spell_level': 1, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1])
    slow = await post(client, url, headers, 'spell', {**spell, 'spell_name': 'Slow', 'spell_level': 3,
        'aoe_center': '4_5'})
    assert not slow['target_results'][0]['save']['success']
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    declaration = turn(combat)
    combat_server_dice(d20=[11, 20], damage=[3])
    original = await post(client, url, headers, 'ai-turn', declaration)
    if pending_counter:
        assert original['pending_counterspell']
        reaction = await prompt(client, session, hero, headers)
        command = choice(hero, combat, reaction, 'decline')
        declined = await react(client, session, headers, command)
        assert await react(client, session, headers, command) == declined
        original = await post(client, url, headers, 'ai-turn', declaration)
    assert original['spell_result']['dice']['slow_spell_delayed']
    await db_session.refresh(combat)
    await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    await db_session.refresh(combat)
    combat.grid_data = {'6_5': 'wall'}
    await db_session.commit()
    completion = turn(combat)
    result = await post(client, url, headers, 'ai-turn', completion)
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    await db_session.refresh(session)
    assert hero.hp_current == initial_hp and ally.hp_current == 88, result
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert not result.get('pending_counterspell') and hero.spell_slots == {'3rd': 1}
    assert await post(client, url, headers, 'ai-turn', completion) == result
    assert await post(client, url, headers, 'ai-turn', declaration) == original
    assert decide.await_count == 1
