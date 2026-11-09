"""The real spellbook submits an empty target list for a self-only spell."""
import pytest

from services.spell_service import SPELL_REGISTRY
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def configure(db, battle):
    session, caster, combat, headers, body = battle
    name = next(n for n, s in SPELL_REGISTRY.items() if s.get('name_en') == 'Armor of Agathys')
    caster.char_class, caster.level, caster.subclass = 'Warlock', 1, None
    caster.known_spells, caster.spell_slots = [name], {'1st': 3}
    caster.derived = calc_derived('Warlock', 1, caster.ability_scores)
    caster.class_resources = {'temporary_hp': 3, 'temporary_hp_source': 'generic'}
    caster.conditions, caster.condition_durations = [], {}
    await db.commit()
    return {**body, 'spell_name': name, 'spell_level': 1, 'target_id': None, 'target_ids': []}


@pytest.mark.parametrize('route', ['direct', 'confirm', 'legacy_empty'])
async def test_empty_target_is_self_and_can_resume_choice(client, db_session, spell_battle, route):
    session, caster, combat, headers, _ = spell_battle
    cast = await configure(db_session, spell_battle)
    url = f'/game/combat/{session.id}'
    if route == 'direct':
        offered = await client.post(url + '/spell', headers=headers, json=cast)
    else:
        roll = await client.post(url + '/spell-roll', headers=headers, json=cast)
        assert roll.status_code == 200, roll.text
        if route == 'legacy_empty':
            await db_session.refresh(combat)
            state = dict(combat.turn_states)
            state[caster.id] = {**state[caster.id], 'pending_spell': {
                **state[caster.id]['pending_spell'], 'target_ids': []}}
            combat.turn_states = state
            await db_session.commit()
        offered = await client.post(url + '/spell-confirm', headers=headers,
            json={'pending_spell_id': roll.json()['pending_spell_id']})
    assert offered.status_code == 200, offered.text
    prompt = offered.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == caster.id
    answer = await client.post(url + '/reaction', headers=headers, json={
        'combat_id': combat.id, 'character_id': caster.id, 'target_id': caster.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'temporary_hp_replace'})
    assert answer.status_code == 200, answer.text
    assert answer.json()['target_state']['temporary_hp_after'] == 5
    assert answer.json()['target_state']['class_resources']['temporary_hp'] == 5
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2}


@pytest.mark.parametrize('endpoint', ['/spell', '/spell-roll'])
@pytest.mark.parametrize('multiple', [False, True])
async def test_nonself_target_rejects_before_payment(client, db_session, spell_battle, endpoint, multiple):
    session, caster, combat, headers, _ = spell_battle
    cast = await configure(db_session, spell_battle)
    cast['target_ids'] = [caster.id, 'target'] if multiple else ['target']
    response = await client.post(f'/game/combat/{session.id}' + endpoint, headers=headers, json=cast)
    assert response.status_code == 400, response.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 3}
    assert not (combat.turn_states or {}).get(caster.id, {}).get('pending_spell')
