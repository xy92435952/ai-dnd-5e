"""Both paid Riposte/armor saves return through the dedicated pushing root."""
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_banishment_pushing_aftermath import (  # noqa: F401
    pushing_battle, trip_battle, battle, prepare_hit, arm_ready, human_ready_source, answer,
)
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('who', ['ward', 'source'])
@pytest.mark.parametrize('absent_first', [False, True])
async def test_pushing_riposte_and_armor_keep_both_original_saves(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, who, absent_first):
    session, combat, hero, ward, headers, url, _ = pushing_battle
    root = await prepare_hit(client, pushing_battle, combat_server_dice)
    await arm_ready(db_session, pushing_battle)
    source = await human_ready_source(db_session, session, combat)
    ward.subclass = 'Battle Master'
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores, ward.subclass), 'ac': 14, 'hp_max': 100}
    ward.class_resources = {**ward.class_resources, 'maneuvers_known': ['riposte'], 'superiority_dice_remaining': 2}
    ward.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    ward.known_spells = []
    ward.concentration = source.concentration = 'Bless'
    source.class_resources = {**source.class_resources, 'temporary_hp': 5, 'temporary_hp_source': 'armor_of_agathys',
        'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    combat.entity_positions = {**combat.entity_positions, source.id: {'x': 6, 'y': 8}}
    state = deepcopy(combat.turn_states[source.id])
    state['ready_action']['is_ranged'] = False
    combat.turn_states = {**combat.turn_states, source.id: state}
    await db_session.commit()
    combat_server_dice(d20=[18, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/damage-roll', headers=headers, json=root)
    assert first.status_code == 200 and first.json()['pending_pushing'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['trigger'] == 'melee_attack_missed'
    riposte = answer(combat, ward, prompt, 'riposte')
    combat_server_dice(d20=[18, 1, 1], damage=[3])
    paid = await client.post(url+'/reaction', headers=headers, json=riposte)
    assert paid.status_code == 200 and paid.json()['pending_save'], paid.text
    for entity in (ward, source, combat, hero):
        await db_session.refresh(entity)
    prompts = {entity.id: deepcopy(combat.turn_states[entity.id]['pending_indomitable']) for entity in (ward, source)}
    hp = ward.hp_current, source.hp_current
    resources = deepcopy(ward.class_resources), deepcopy(source.class_resources), deepcopy(hero.class_resources)
    gone, present = (ward, source) if who == 'ward' else (source, ward)
    await mark_absent(db_session, session, combat, gone)
    await remove_position(db_session, combat, gone.id)
    gone.concentration = 'Web'
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    children = []
    for entity in ([gone, present] if absent_first else [present, gone]):
        body = answer(combat, entity, prompts[entity.id], 'indomitable' if entity is gone else 'decline')
        result = await client.post(url+'/reaction', headers=headers, json=body)
        assert result.status_code == 200, result.text
        check = result.json()['concentration_check']
        assert bool(check.get('cancelled')) == (entity is gone)
        assert check['d20'] == prompts[entity.id]['save_result']['d20']
        children.append(('/reaction', body))
    assert not any(result.json().get(key) for key in ('pending_pushing', 'pending_save', 'pending_movement')), result.text
    for endpoint, body in [('/damage-roll', root), ('/reaction', riposte), *children]:
        replay = await client.post(url+endpoint, headers=headers, json=body)
        assert replay.status_code == 200 and not any(replay.json().get(key) for key in
            ('pending_pushing', 'pending_save', 'pending_movement')), replay.text
        if endpoint == '/damage-roll':
            assert replay.json()['damage_roll'] == first.json()['damage_roll']
            assert replay.json()['total_damage'] == first.json()['total_damage']
    for entity in (ward, source, hero, combat):
        await db_session.refresh(entity)
    assert (ward.hp_current, source.hp_current) == hp
    assert gone.concentration == 'Web' and present.concentration is None
    for entity, before in zip((ward, source, hero), resources):
        for key in ('indomitable_remaining', 'superiority_dice_remaining', 'temporary_hp'):
            assert entity.class_resources.get(key) == before.get(key)
    assert gone.id not in combat.entity_positions
    assert all(not state.get('pending_movement_continuation') and not state.get('pending_indomitable')
        for state in combat.turn_states.values())
