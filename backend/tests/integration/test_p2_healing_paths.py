"""Chill's HP entry delta; saved-hit setup is not evidence of casting the spell.

Death saves and potion use run through HTTP. Enemy adapters and Wild Shape
healing use their real services; source clocks are covered by the owner suite.
"""
from copy import deepcopy
import json

import pytest

from services.combat_chill_touch_service import apply_chill_touch_hit, healing_blocked
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_death_saves import dying_battle
from tests.integration.test_authoritative_combat_spells import spell_battle
from tests.integration.test_campaign_character_commands import intent

pytestmark = pytest.mark.integration


def private_paths(value, path=''):
    if isinstance(value, dict):
        return [path + '/' + key for key in value
                if key in {'condition_sources', 'chill_touch_clock'}] + [
            item for key, child in value.items()
            for item in private_paths(child, path + '/' + key)]
    if isinstance(value, list):
        return [item for index, child in enumerate(value)
                for item in private_paths(child, path + '/' + str(index))]
    return []


async def saved_hit(db, session, combat, target_id, caster_id, enemies):
    await apply_chill_touch_hit(db, session=session, combat=combat,
        target_id=target_id, caster_id=caster_id, enemies=enemies,
        spell_name='冰刃', spell=SPELL_REGISTRY['冰刃'])
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db.commit()


@pytest.mark.parametrize('prior_successes', [0, 2])
async def test_chill_natural_twenty_keeps_zero_hp_and_records_success(
        client, db_session, dying_battle, combat_server_dice, prior_successes):
    session, hero, combat, headers, body = dying_battle
    hero.death_saves = {'successes': prior_successes, 'failures': 2, 'stable': False}
    await saved_hit(db_session, session, combat, hero.id, 'enemy',
        deepcopy(session.game_state['enemies']))
    assert healing_blocked(hero)
    combat_server_dice(d20=[20])
    url = f'/game/combat/{session.id}/death-save'
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not private_paths(result), private_paths(result)
    assert result['d20'] == 20 and result['hp_current'] == 0
    assert result['revived'] is False and result['healing_blocked'] == 'chill_touch'
    assert result['outcome'] == ('stable' if prior_successes == 2 else 'success')
    await db_session.refresh(hero)
    expected = ({'successes': 0, 'failures': 0, 'stable': True} if prior_successes == 2
        else {'successes': 1, 'failures': 2, 'stable': False})
    assert hero.hp_current == 0 and hero.death_saves == expected
    assert 'unconscious' in hero.conditions
    combat_server_dice(d20=[1])
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result
    await db_session.refresh(hero)
    assert hero.death_saves == expected and hero.hp_current == 0


async def test_chill_potion_preserves_roll_and_consumes_once_without_healing(
        client, db_session, spell_battle, combat_server_dice):
    session, hero, combat, headers, _ = spell_battle
    hero.hp_current = 2
    hero.equipment = {'gear': [{'name': 'Healing Potion'}, {'name': 'Healing Potion'}]}
    await saved_hit(db_session, session, combat, hero.id, 'target',
        deepcopy(session.game_state['enemies']))
    body = await intent(client, hero, headers, item_name='Healing Potion')
    combat_server_dice(damage=[3, 4])
    url = f'/characters/{hero.id}/use-item'
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['heal_roll']['rolls'] == [3, 4]
    assert result['heal_roll']['total'] == 9
    assert result['heal_amount'] == 0 and result['healing_blocked'] == 'chill_touch'
    assert result['hp_before'] == result['hp_after'] == 2
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 2 and len(hero.equipment['gear']) == 1
    assert combat.turn_states[hero.id]['action_used'] is True
    combat_server_dice(damage=[1])
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result
    await db_session.refresh(hero)
    assert hero.hp_current == 2 and len(hero.equipment['gear']) == 1


async def test_chill_enemy_healing_adapters_block_gain_but_world_damage_still_applies(
        db_session, spell_battle):
    from services.combat_ai_spell_effect_service import _apply_enemy_healing
    from services.state_applicator import StateApplicator

    session, hero, combat, _, _ = spell_battle
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['hp_current'] = 20
    await saved_hit(db_session, session, combat, 'target', hero.id, enemies)
    enemy = session.game_state['enemies'][0]
    assert healing_blocked(enemy)
    _apply_enemy_healing(enemy, 7)
    assert enemy['hp_current'] == 20
    applicator = StateApplicator(db_session)
    for amount, expected_hp in [(7, 20), (-4, 16)]:
        applied = await applicator.apply(session, json.dumps({
            'narrative': 'Saved enemy HP consequence.',
            'state_delta': {'enemies': [{'id': 'target', 'hp_change': amount}]} }),
            [hero], combat_state=combat)
        assert not applied.errors
        assert session.game_state['enemies'][0]['hp_current'] == expected_hp
    assert session.game_state['enemies'][0]['hp_current'] == 16
    assert healing_blocked(session.game_state['enemies'][0])
    await db_session.commit()
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 16


async def test_chill_blocks_existing_wild_shape_hp_pool_healing(db_session, spell_battle):
    from services.dnd_rules import apply_character_healing, get_wild_shape_hp

    session, hero, combat, _, _ = spell_battle
    hero.hp_current = 5
    hero.class_resources = {'wild_shape_active': 'Wolf', 'wild_shape_hp': 3,
        'wild_shape_rounds': 600}
    await saved_hit(db_session, session, combat, hero.id, 'target',
        deepcopy(session.game_state['enemies']))
    result = apply_character_healing(hero, 8)
    assert result['healing'] == 0 and result['healing_blocked'] == 'chill_touch'
    assert result['revived'] is False
    assert hero.hp_current == 5 and get_wild_shape_hp(hero) == 3
    await db_session.commit()
    await db_session.refresh(hero)
    assert hero.hp_current == 5 and get_wild_shape_hp(hero) == 3
