"""2014 bardic dice remain optional after the real Counterspell ability roll."""
from copy import deepcopy

import pytest

from services.bardic_inspiration_service import get_bardic_inspiration_die
from services.combat_class_feature_service import resolve_combat_class_feature
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_counterspell_check_210 import install_target_counter
from tests.integration.test_instant_counterspell import counter_battle, start  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_mending_targets import companion
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('inspired,slot,expected_hp', [
    (True, 3, 100),
    (False, 3, 100),
    (True, 4, 88),
], ids=['inspired-check', 'ordinary-check', 'inspired-automatic'])
async def test_native_counter_check_suspends_for_valid_bardic_inspiration(
        client, db_session, counter_battle, recorded_dice, inspired, slot, expected_hp):
    session, caster, combat, headers, _ = counter_battle
    await install_target_counter(db_session, session)
    if inspired:
        bard = await companion(db_session, session, caster)
        bard.char_class, bard.level = 'Bard', 1
        bard.derived = calc_derived('Bard', 1, bard.ability_scores)
        bard.class_resources = {'bardic_inspiration_remaining': 1}
        resolve_combat_class_feature(feature='bardic_inspiration', player=bard, player_id=bard.id,
            combat=combat, turn_state=get_turn_state(combat, bard.id), combat_service=None, roll_dice_fn=None,
            target=caster, target_id=caster.id)
        assert bard.class_resources['bardic_inspiration_remaining'] == 0
        assert get_bardic_inspiration_die(caster) == 'd6'
    await db_session.commit()
    rng, rolls = recorded_dice
    rng(d20=[9] if slot == 3 else [], damage=[3])
    initial_slots = deepcopy(caster.spell_slots)
    first, route, original = await start(client, counter_battle)
    assert first['pending_save'] and rolls == []
    pending = await prompt(client, session, caster, headers)
    assert pending['spell_level'] == 4
    command = choice(caster, combat, pending, spell_slot_level=slot)
    base = f'/game/combat/{session.id}'
    label = f'{inspired}-{slot}'
    result = await request(client, label+'-real-counter', base+'/reaction', headers, command)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == initial_slots['1st'] - 1
    assert caster.spell_slots['3rd' if slot == 3 else '4th'] == initial_slots['3rd' if slot == 3 else '4th'] - 1
    assert get_bardic_inspiration_die(caster) == ('d6' if inspired else None)
    capture(label+'-fact', {'dice': rolls, 'reaction': result, 'caster_slots': caster.spell_slots,
        'inspiration_die': get_bardic_inspiration_die(caster), 'hp': session.game_state['enemies'][0]['hp_current']})
    assert session.game_state['enemies'][0]['hp_current'] == expected_hp
    assert rolls == ([(20, 9)] if slot == 3 else [(4, 3)])
    if inspired and slot == 3:
        assert result['pending_save'], 'The paid ability check must wait for the holder before committing either outcome.'
        assert await request(client, label+'-counter-replay', base+'/reaction', headers, command) == result
    else:
        assert not result['pending_save']
        root = await request(client, label+'-original-replay', base+route, headers, original)
        assert not root['pending_save']
