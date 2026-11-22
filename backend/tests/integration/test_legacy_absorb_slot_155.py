from copy import deepcopy

import pytest

from services.combat_reaction_service import build_pending_attack_reaction
from tests.integration.test_authoritative_combat_reactions import reaction_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def legacy_elemental_hit(db_session, reaction_battle):
    session, hero, combat, headers, body = reaction_battle
    hero.known_spells = ['Absorb Elements']
    hero.spell_slots = {'1st': 2, '3rd': 1}
    pending = build_pending_attack_reaction(
        attacker_id='enemy', attacker_name='Enemy', target_id=hero.id,
        attack_events=[{'attack_total': 18, 'target_ac': 16, 'damage': 8,
                        'damage_type': 'fire', 'hp_before': 15, 'hp_after': 7,
                        'conditions_before': [], 'hit': True}],
    )
    combat.turn_states = {hero.id: {'pending_attack_reaction': pending}}
    await db_session.commit()
    request = {**body, 'reaction_type': 'absorb_elements',
               'pending_reaction_id': pending['pending_reaction_id']}
    return f'/game/combat/{session.id}/reaction', hero, combat, headers, request


@pytest.mark.parametrize('level,slot', [(None, '1st'), (3, '3rd')])
async def test_legacy_applied_hit_uses_selected_slot_and_replays_once(
        client, db_session, legacy_elemental_hit, level, slot):
    url, hero, combat, headers, request = legacy_elemental_hit
    if level is not None:
        request['spell_slot_level'] = level
    response = await client.post(url, headers=headers, json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    effect = result['reaction_effect']
    assert effect['slot_used'] == slot
    assert effect['damage_prevented'] == effect['hp_restored'] == 4
    assert effect['damage_dice'] == f'{level or 1}d6'
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    slots = {'1st': 2, '3rd': 1}
    slots[slot] -= 1
    assert hero.spell_slots == slots and hero.hp_current == 11
    assert hero.class_resources['absorb_elements']['slot_level'] == (level or 1)
    assert combat.turn_states[hero.id]['reaction_used']
    assert (await client.post(url, headers=headers, json=request)).json() == result
    await db_session.refresh(hero)
    assert hero.spell_slots == slots and hero.hp_current == 11


async def test_unavailable_slot_keeps_the_legacy_reaction_unpaid(
        client, db_session, legacy_elemental_hit):
    url, hero, combat, headers, request = legacy_elemental_hit
    before = deepcopy(combat.turn_states)
    response = await client.post(url, headers=headers, json={**request, 'spell_slot_level': 2})
    assert response.status_code == 409, response.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots == {'1st': 2, '3rd': 1} and hero.hp_current == 7
    assert 'absorb_elements' not in hero.class_resources
    assert combat.turn_states == before
