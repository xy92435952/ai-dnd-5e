"""Ordinary casts share the same Wild Magic check for one combat turn."""

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (  # noqa: F401
    burning_battle, dice_spy, enemy, refresh,
)
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('surges', [False, True])
async def test_normal_surge_check_is_once_for_two_actions_and_survives_replay(
        client, db_session, burning_battle, combat_attack_intent, combat_server_dice, monkeypatch,
        surges):
    from services import combat_fireball_target_service, dnd_wild_magic

    session, caster, combat, headers, _, _ = burning_battle
    caster.char_class, caster.subclass = 'Sorcerer', 'Wild Magic'
    caster.ability_scores = {**caster.ability_scores, 'cha': 18}
    caster.derived = {**calc_derived('Sorcerer', caster.level, caster.ability_scores,
        subclass=caster.subclass), 'hp_max': 100, 'speed': 30}
    caster.known_spells, caster.prepared_spells = ['魔法飞弹'], []
    caster.spell_slots = {'1st': 3}
    caster.class_resources = {}
    caster.equipment = {'gear': ['Component Pouch']}
    session.game_state = {**session.game_state, 'enemies': [enemy('target')]}
    combat.turn_states = {**combat.turn_states, caster.id: {
        **combat.turn_states.get(caster.id, {}), 'additional_actions_remaining': 1}}
    await db_session.commit()
    combat_server_dice(d20=[1, 10] if surges else [10], damage=[2])
    if surges:
        monkeypatch.setattr(combat_fireball_target_service, 'FIREBALL_SPREAD_RULE', 'radius_only')
        fixed = dnd_wild_magic.random.randint

        def roll(low, high):
            if (low, high) == (0, len(dnd_wild_magic.WILD_MAGIC_TABLE) - 1):
                return 3
            return fixed(low, high)

        monkeypatch.setattr(dnd_wild_magic.random, 'randint', roll)
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}/spell'

    async def cast():
        command = await combat_attack_intent(session.id, {'caster_id': caster.id,
            'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target'] * 3})
        result = await client.post(url, headers=headers, json=command)
        assert result.status_code == 200, result.text
        return command, result

    original, first = await cast()
    check = first.json()['wild_magic_check']
    assert check['d20'] == (1 if surges else 10)
    assert check['triggered'] is surges
    if surges:
        assert first.json()['wild_magic_surge']['fireball_result']['damage'] == 48
    _, second = await cast()
    assert second.json()['wild_magic_check'] is None
    await refresh(db_session, caster, session, combat)
    assert caster.spell_slots == {'1st': 1}
    assert session.game_state['enemies'][0]['hp_current'] == (66 if surges else 82)
    expected_d20 = 4 if surges else 1
    assert [roll.args for roll in rolls.call_args_list].count((1, 20)) == expected_d20
    assert combat.turn_states[caster.id]['wild_magic_check_turn']
    public = await client.get(f'/game/combat/{session.id}', headers=headers)
    assert public.status_code == 200
    assert 'wild_magic_check_turn' not in public.text
    replay = await client.post(url, headers=headers, json=original)
    assert replay.status_code == 200 and replay.json() == first.json()
    assert [roll.args for roll in rolls.call_args_list].count((1, 20)) == expected_d20
