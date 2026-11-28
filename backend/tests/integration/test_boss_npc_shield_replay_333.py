"""The original boss replay must expose the current options for its paid Shield."""

import pytest

from services.character_control_service import set_character_control
from services.instant_counterspell_service import windows
from tests.integration.test_authored_boss_npc_shield_332 import WIZARD, WAITING, assert_attack, open_attack, prepare
from tests.integration.test_boss_feather_fall_179 import (
    enemy, get, native_boss, post, state, upload_env,  # noqa: F401
)
from tests.integration.test_long_casting_counterspell import choice


@pytest.mark.integration
@pytest.mark.parametrize('native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])
@pytest.mark.parametrize('change', ['target-departs', 'counter-slot-lost'])
async def test_original_boss_replay_refreshes_available_npc_shield_counterspell_choices(
        client, db_session, native_boss, change):
    battle = native_boss
    await prepare(db_session, battle, observer=True)
    # Give one operator both the original boss command and the relevant party reaction.
    set_character_control(battle.session, battle.rescuer, user_id=battle.session.host_user_id)
    await db_session.commit()
    endpoint, command, waiting, at = await open_attack(client, db_session, battle)
    assert waiting['pending_counterspell'] and waiting['pending_defense']
    before_prompt = waiting['reaction_prompt']
    assert before_prompt['caster_id'] == WIZARD and before_prompt['reactor_character_id'] == battle.rescuer.id
    assert [option['spell_slot_level'] for option in before_prompt['options'] if option['type'] == 'counterspell'] == [3]
    assert await post(client, battle, 'same-options-before-change', endpoint, battle.host, command) == waiting
    assert battle.rolls[at:] == [(20, 12)]

    if change == 'target-departs':
        combat = battle.combat
        combat.entity_positions = {key: point for key, point in combat.entity_positions.items() if key != WIZARD}
    else:
        battle.rescuer.spell_slots = {'3rd': 0}
    await db_session.commit()

    board = await get(client, battle, 'refresh-board', battle.host)
    current = board['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert current['pending_reaction_id'] == before_prompt['pending_reaction_id']
    assert not current.get('options')
    paused = await state(db_session, battle)
    replayed = await post(client, battle, 'refresh-original-boss-prompt', endpoint, battle.host, command)
    refreshed = replayed['reaction_prompt']
    assert replayed['pending_counterspell'] and replayed['pending_defense']
    assert refreshed['pending_reaction_id'] == current['pending_reaction_id']
    assert refreshed['can_react'] and not refreshed['options']
    assert refreshed['context'] == current['context']
    assert_attack(replayed, 12, 15, True)
    assert await state(db_session, battle) == paused
    other = await get(client, battle, 'other-operator-board', battle.guest)
    assert not other['turn_states'].get(battle.rescuer.id, {}).get('pending_spell_reaction')

    decline = choice(battle.rescuer, battle.combat, refreshed, 'decline')
    effect = await post(client, battle, 'free-exit-from-current-choice', '/reaction', battle.host, decline)
    original = await post(client, battle, 'root-after-choice', endpoint, battle.host, command)
    await state(db_session, battle)
    assert not any(original.get(key) for key in WAITING)
    assert not windows(battle.session) and battle.rolls[at:] == [(20, 12)]
    assert effect['reaction_effect']['cancelled'] is (change == 'target-departs')
    assert effect['reaction_effect']['hit_blocked'] is (change == 'counter-slot-lost')
    assert enemy(battle, WIZARD)['hp_current'] == 100
    assert enemy(battle, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
