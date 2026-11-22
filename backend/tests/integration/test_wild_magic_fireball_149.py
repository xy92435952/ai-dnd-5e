"""The real spell confirmation resumes the original cast and its surge once."""

from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (
    burning_battle, dice_spy, enemy, refresh,  # noqa: F401
)
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('rule', ['radius_only', 'route_limit'])
async def test_forced_fireball_surge_applies_after_original_confirm_once(
        client, db_session, burning_battle, combat_attack_intent, monkeypatch, rule):
    from services import combat_fireball_target_service, dnd_wild_magic

    monkeypatch.setattr(combat_fireball_target_service, 'FIREBALL_SPREAD_RULE', rule)
    session, caster, combat, headers, _, ward = burning_battle
    caster.char_class, caster.subclass = 'Sorcerer', 'Wild Magic'
    caster.ability_scores = {**caster.ability_scores, 'cha': 18}
    caster.derived = {**calc_derived('Sorcerer', caster.level, caster.ability_scores,
        subclass=caster.subclass), 'hp_max': 100, 'speed': 30}
    caster.known_spells, caster.prepared_spells = ['魔法飞弹'], []
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'1st': 3, '3rd': 1}
    caster.class_resources = {'tides_of_chaos_used': True}
    session.game_state = {**session.game_state, 'enemies': [enemy('target'), enemy('outside')]}
    combat.turn_order = [*combat.turn_order, {'character_id': 'outside', 'is_enemy': True}]
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5}, ward.id: {'x': 4, 'y': 8},
        'target': {'x': 6, 'y': 5}, 'outside': {'x': 13, 'y': 5}}
    await db_session.commit()

    def fixed_roll(low, high):
        return {4: 2, 6: 3, 20: 10, len(dnd_wild_magic.WILD_MAGIC_TABLE) - 1: 3}[high]

    monkeypatch.setattr(dnd_wild_magic.random, 'randint', fixed_roll)
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    body = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target'] * 3})
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=command)
    assert result.status_code == 200, result.text
    assert '火球术' in result.json()['wild_magic_surge']['effect']
    assert result.json()['wild_magic_check']['forced']
    await refresh(db_session, session, caster, ward, combat)
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert not caster.class_resources['tides_of_chaos_used']
    assert combat.turn_states[caster.id]['action_used']
    assert (caster.hp_current, ward.hp_current) == (76, 76)
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        'target': 67, 'outside': 100}
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 8
    assert [call.args for call in rolls.call_args_list].count((1, 4)) == 1
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 3
    assert [call.args for call in rolls.call_args_list].count((0, len(dnd_wild_magic.WILD_MAGIC_TABLE) - 1)) == 1
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, caster.hp_current, ward.hp_current))
    count = rolls.call_count
    replay = await client.post(url + '/spell-confirm', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    await refresh(db_session, session, caster, ward, combat)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, caster.hp_current, ward.hp_current)
    assert rolls.call_count == count
