"""A paid Armor of Agathys offer belongs to the recipient's current controller."""
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def agathys_offer(client, db, battle, *, previous, route):
    session, caster, combat, headers, body = battle
    spell_name = next(name for name, spell in SPELL_REGISTRY.items()
        if spell.get('name_en') == 'Armor of Agathys')
    caster.char_class, caster.level, caster.subclass = 'Warlock', 1, None
    caster.known_spells = [spell_name]
    caster.derived = calc_derived('Warlock', 1, caster.ability_scores)
    caster.spell_slots = {'1st': 3}
    caster.class_resources = {'temporary_hp': previous, 'temporary_hp_source': 'generic'}
    caster.conditions, caster.condition_durations = [], {}
    if previous <= 5:
        caster.class_resources.update(temporary_hp_source='armor_of_agathys',
            armor_of_agathys_active=True, armor_of_agathys_damage=15, armor_of_agathys_spell_level=3)
        caster.conditions = ['armor_of_agathys']
        caster.condition_durations = {'armor_of_agathys': 7}
    combat.turn_states = {caster.id: {'reaction_used': True}}
    before = (deepcopy(caster.class_resources), deepcopy(caster.conditions), deepcopy(caster.condition_durations))
    await db.commit()
    url = f'/game/combat/{session.id}'
    cast = {**body, 'spell_name': spell_name, 'target_ids': [caster.id], 'spell_level': 1}
    if route == 'direct':
        endpoint, request = '/spell', cast
    else:
        rolled = await client.post(url + '/spell-roll', headers=headers, json=cast)
        assert rolled.status_code == 200, rolled.text
        await db.refresh(caster)
        assert caster.spell_slots == {'1st': 3}
        endpoint, request = '/spell-confirm', {'pending_spell_id': rolled.json()['pending_spell_id']}
    response = await client.post(url + endpoint, headers=headers, json=request)
    assert response.status_code == 200, response.text
    return response, endpoint, request, before


@pytest.mark.parametrize('previous', [3, 5, 20])
@pytest.mark.parametrize('route', ['direct', 'confirm'])
async def test_paid_agathys_preserves_any_old_pool_until_human_choice(
        client, db_session, spell_battle, previous, route):
    session, caster, combat, headers, _ = spell_battle
    response, _endpoint, _request, before = await agathys_offer(
        client, db_session, spell_battle, previous=previous, route=route)
    result = response.json()
    prompt = result.get('reaction_prompt') or {}
    assert prompt.get('trigger') == 'temporary_hp_choice', result
    assert prompt['old_temporary_hp'] == previous and prompt['new_temporary_hp'] == 5
    assert prompt['reactor_character_id'] == caster.id
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 2}
    assert (caster.class_resources, caster.conditions, caster.condition_durations) == before
    assert combat.turn_states[caster.id]['reaction_used'] is True
    snapshot = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert snapshot['reaction_pending']
