"""Named spell acceptance gaps only; reuse batch 139's lifecycle matrices."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c208_acid_splash import acid_battle  # noqa: F401
from tests.integration.test_c208_poison_spray import poison_battle  # noqa: F401
from tests.integration.test_c208_acid_ready import acid_ready, release_prompt  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('level,count', [(1, 1), (11, 3), (17, 4)])
async def test_acid_missing_growth_tiers_roll_once_for_two_targets(client, db_session,
        acid_battle, monkeypatch, level, count):
    """Level 5 shared 2d6 is already covered by test_c208_acid_splash."""
    from services import dnd_dice
    session, caster, combat, headers, body = acid_battle
    caster.level = level
    await db_session.commit()
    saves, damage, calls = iter([1, 2]), iter(range(1, count + 1)), []

    def roll(low, high):
        calls.append((low, high))
        assert low == 1 and high in (6, 20)
        return next(saves if high == 20 else damage)

    monkeypatch.setattr(dnd_dice.random, 'randint', roll)
    url = f'/game/combat/{session.id}/spell'
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    expected = sum(range(1, count + 1))
    assert [row['target_id'] for row in result['target_results']] == ['target', 'second']
    assert [row['save']['d20'] for row in result['target_results']] == [1, 2]
    assert [row['damage'] for row in result['target_results']] == [expected, expected]
    assert result['dice_detail']['base_roll']['notation'] == f'{count}d6'
    assert result['dice_detail']['base_roll']['rolls'] == list(range(1, count + 1))
    assert result['dice_detail']['character_level'] == level
    assert calls.count((1, 20)) == 2 and calls.count((1, 6)) == count
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert [enemy['hp_current'] for enemy in session.game_state['enemies']] == [100 - expected, 100 - expected, 100]
    assert caster.spell_slots == {'1st': 3} and combat.turn_states[caster.id]['action_used']
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots))
    assert (await client.post(url, headers=headers, json=body)).json() == result
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots)
    assert len(calls) == 2 + count


async def test_poison_companion_ai_uses_character_source_and_one_action(client, db_session,
        poison_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    session, caster, combat, headers, _ = poison_battle
    set_character_control(session, caster, user_id=None)
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '毒液喷射',
        'target_id': 'target', 'reason': 'named companion acceptance', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1], damage=[7])
    url, request = f'/game/combat/{session.id}/ai-turn', {'expected_turn_token': turn_token(combat)}
    result = await client.post(url, headers=headers, json=request)
    assert result.status_code == 200 and not result.json().get('pending_save'), result.text
    assert result.json()['damage'] == 14
    assert result.json()['spell_result']['dice']['base_roll']['notation'] == '2d12'
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 86
    assert 'poisoned' not in session.game_state['enemies'][0].get('conditions', [])
    assert caster.spell_slots == {'1st': 3} and combat.turn_states[caster.id]['action_used']
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots))
    # Existing pure AI save/damage root contract rejects the old turn token.
    assert (await client.post(url, headers=headers, json=request)).status_code == 409
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots)
    decision.assert_awaited_once()


async def test_poison_saved_enemy_ready_releases_once_on_actual_move(client, db_session,
        poison_battle, combat_server_dice):
    """Enemy Ready has no public declaration; recover its existing paid frame."""
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    session, mover, combat, headers, _ = poison_battle
    mover.hp_current = 100
    ready = build_ready_spell_payload(actor_id='target', actor_name='Ready poison mage',
        target_id=mover.id, target_name=mover.name, spell_name='毒液喷射', spell_level=0,
        trigger_match='any_movement')
    ready['character_level'] = 5
    enemy = {'id': 'target', 'name': 'Ready poison mage', 'hp_current': 100, 'level': 17,
        'cantrips': ['Poison Spray'], 'spell_slots': {'1st': 1},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 14}, 'conditions': [],
        'concentration': build_ready_spell_concentration_name('毒液喷射')}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {mover.id: {'x': 7, 'y': 5}, 'target': {'x': 5, 'y': 5}}
    combat.turn_states = {**(combat.turn_states or {}), 'target': {'action_used': True, 'ready_action': ready}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4, 5])
    url = f'/game/combat/{session.id}/move'
    request = {'entity_id': mover.id, 'to_x': 6, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    response = await client.post(url, headers=headers, json=request)
    assert response.status_code == 200 and not response.json().get('pending_movement'), response.text
    result = response.json()['ready_action_results'][0]
    assert result['actor_id'] == 'target' and result['target_id'] == mover.id
    assert result['damage'] == 9
    assert result['dice_detail']['base_roll']['rolls'] == [4, 5]
    assert result['dice_detail']['character_level'] == 5
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(mover)
    assert mover.hp_current == 91
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert not session.game_state['enemies'][0].get('concentration')
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, mover.hp_current, mover.spell_slots))
    assert (await client.post(url, headers=headers, json=request)).json() == response.json()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(mover)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, mover.hp_current, mover.spell_slots)


@pytest.mark.parametrize('entry,cover_bonus', [('spell', 2), ('spell', 5), ('ai-turn', 2)])
async def test_acid_cover_changes_only_the_covered_target_dex_save(client, db_session,
        acid_battle, combat_server_dice, monkeypatch, entry, cover_bonus):
    from services.dnd_rules import calc_derived
    from services import ai_combat_agent
    session, caster, combat, headers, body = acid_battle
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    assert caster.derived['spell_save_dc'] == 15
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 1, 'y': 1},
        'target': {'x': 5, 'y': 1}, 'second': {'x': 5, 'y': 2}}
    combat.grid_data = {'4_1': 'three_quarters_cover' if cover_bonus == 5 else 'half_cover'}
    enemies = deepcopy(session.game_state['enemies'])
    for enemy in enemies:
        enemy['derived']['saving_throws'] = {'dex': 0}
    session.game_state = {**session.game_state, 'enemies': enemies}
    if entry == 'ai-turn':
        set_character_control(session, caster, user_id=None)
        monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
            'action_type': 'spell', 'action_name': '酸液飞溅', 'target_id': 'target',
            '_acid_targets': ['target', 'second'], '_planned': True, 'reason': 'DEX cover boundary'}))
        monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    await db_session.commit()
    combat_server_dice(d20=[15 - cover_bonus], damage=[3])
    response = await client.post(f'/game/combat/{session.id}/{entry}', headers=headers,
        json={'expected_turn_token': turn_token(combat)} if entry == 'ai-turn' else body)
    assert response.status_code == 200, response.text
    rows = response.json()['target_results']
    assert [row['damage'] for row in rows] == [0, 6]
    assert rows[0]['save']['cover_bonus'] == cover_bonus
    assert rows[0]['save']['d20'] == 15 - cover_bonus
    assert rows[0]['save']['total'] == rows[0]['save']['dc'] == 15
    assert rows[0]['save']['success'] is True and rows[1]['save']['success'] is False
    await db_session.refresh(session)
    assert [enemy['hp_current'] for enemy in session.game_state['enemies']] == [100, 94, 100]


async def test_acid_ready_release_applies_half_cover_to_dex_save(client, db_session,
        acid_ready, combat_turn_intent, combat_server_dice):
    from services.dnd_rules import calc_derived
    session, caster, combat, headers, mover = acid_ready
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    mover.ability_scores = {**mover.ability_scores, 'dex': 10}
    mover.derived = calc_derived('Fighter', 1, mover.ability_scores)
    combat.grid_data = {'6_5': 'half_cover'}
    await db_session.commit()
    url, movement, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
    combat_server_dice(d20=[13], damage=[3])
    choice = {'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
        'reaction_type': 'ready_spell', 'ready_spell_target_ids': [mover.id]}
    released = await client.post(url + '/reaction', headers=headers, json=choice)
    assert released.status_code == 200, released.text
    completed = await client.post(url + '/move', headers=headers, json=movement)
    assert completed.status_code == 200 and not completed.json().get('pending_movement'), completed.text
    row = completed.json()['ready_action_results'][0]['target_results'][0]
    assert row['damage'] == 0
    assert row['save']['cover_bonus'] == 2
    assert row['save']['d20'] == 13 and row['save']['total'] == row['save']['dc'] == 15
    await db_session.refresh(mover)
    assert mover.hp_current == 100


async def test_acid_cover_is_frozen_for_all_targets_before_indomitable_wait(client, db_session,
        acid_battle, combat_server_dice):
    from models import Character
    from services.dnd_rules import calc_derived
    session, caster, combat, headers, body = acid_battle
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    scores = {**caster.ability_scores, 'dex': 10}
    defender = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Saved cover defender', char_class='Fighter', race='Human', level=9, hp_current=100,
        ability_scores=scores, derived=calc_derived('Fighter', 9, scores),
        class_resources={'indomitable_remaining': 1}, proficient_saves=['str', 'con'],
        equipment={}, conditions=[], condition_durations={})
    db_session.add(defender)
    set_character_control(session, defender, user_id=caster.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['derived']['saving_throws'] = {'dex': 0}
    session.game_state = {**session.game_state, 'enemies': enemies, 'companion_ids': [defender.id]}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 1, 'y': 1},
        defender.id: {'x': 5, 'y': 1}, 'target': {'x': 5, 'y': 2}}
    combat.turn_order = [*combat.turn_order, {'character_id': defender.id, 'is_player': True}]
    combat.grid_data = {'4_1': 'half_cover'}
    body['target_ids'] = [defender.id, 'target']
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1], damage=[3])
    waiting = await client.post(url + '/spell', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    current = (await client.get(url, headers=headers)).json()
    prompt = current['turn_states'][defender.id]['pending_indomitable']
    await db_session.refresh(combat)
    combat.grid_data = {'4_2': 'half_cover'}  # Change live geometry while the same paid phase waits.
    await db_session.commit()
    combat_server_dice(d20=[13, 13], damage=[3])
    answer = {'character_id': defender.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    original = await client.post(url + '/spell', headers=headers, json=body)
    assert original.status_code == 200, original.text
    rows = original.json()['target_results']
    assert [row['damage'] for row in rows] == [0, 6]
    assert [row['save']['d20'] for row in rows] == [13, 13]
    assert [row['save'].get('cover_bonus', 0) for row in rows] == [2, 0]
    assert [row['save']['total'] for row in rows] == [15, 13]
    await db_session.refresh(defender)
    await db_session.refresh(session)
    assert defender.hp_current == 100 and defender.class_resources['indomitable_remaining'] == 0
    assert session.game_state['enemies'][0]['hp_current'] == 94
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
