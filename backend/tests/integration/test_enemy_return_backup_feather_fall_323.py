"""Keep an authored battlefield return suspended for other NPC Feather Fall casters."""

import pytest

from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber  # noqa: F401
from tests.integration.test_enemy_ally_banishment_return_feather_fall_278 import (
    ALLY, ALLY_POSITION, assert_enemy, assert_return, install_enemy, origin,
)
from tests.integration.test_enemy_banishment_return_feather_fall_261 import (
    FALL_DICE, LEDGE, exact_replay, persisted, prepare_return, request,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('source', ['manual', 'turn-start'])
@pytest.mark.parametrize('backup_slots', [1, 0], ids=['backup-rescues', 'backup-no-slot'])
async def test_a_second_npc_can_protect_a_banished_ally_after_the_first_cast_is_countered(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, source, backup_slots):
    battle = await prepare_return(client, db_session, authentic_absorber, 'counterspell',
        start_observer_turn=source == 'turn-start')
    install_enemy(battle, ALLY, slots={'2nd': backup_slots}, position=ALLY_POSITION)
    path, command, _ = await origin(db_session, battle, source, combat_turn_intent, monkeypatch)
    opening = await request(client, battle, path, battle.host, command)
    waiting = await persisted(db_session, battle)
    assert opening['pending_counterspell'] and not opening.get('reaction_prompt')
    assert_return(battle, waiting=True, self_paid=True)
    assert_enemy(battle, ALLY, ALLY_POSITION, {'2nd': backup_slots}, paid=False)
    event_id = battle.event['id']
    token = turn_token(battle.combat)
    pending, = windows(battle.session).values()
    assert (pending.caster_id, pending.reactor_id) == (battle.target, battle.observer.id)

    host = await request(client, battle, '', battle.host)
    assert not host['turn_states'][battle.observer.id].get('pending_spell_reaction')
    guest = await request(client, battle, '', battle.guest)
    prompt = guest['turn_states'][battle.observer.id]['pending_spell_reaction']
    answer = choice(battle.observer, battle.combat, prompt, spell_slot_level=3)
    await request(client, battle, '/reaction', battle.host, answer, expected=403)
    assert await exact_replay(client, battle, path, battle.host, command) == opening
    assert await persisted(db_session, battle) == waiting

    response = await request(client, battle, '/reaction', battle.guest, answer)
    final = await persisted(db_session, battle)
    assert_return(battle, protected=bool(backup_slots), self_paid=True)
    assert_enemy(battle, ALLY, ALLY_POSITION, {'2nd': 0}, paid=bool(backup_slots))
    assert response['reaction_effect']['outcome'] == 'countered'
    if backup_slots:
        hazard = response['reaction_effect']['hazard']
        assert hazard['protected'] and hazard['feather_fall']['caster_id'] == ALLY
        assert hazard['feather_fall']['slot_level_number'] == 2
    assert (battle.event['id'], turn_token(battle.combat)) == (event_id, token)
    assert battle.observer.spell_slots == {'3rd': 0}
    assert get_turn_state(battle.combat, battle.observer.id)['reaction_used']

    terminal = await exact_replay(client, battle, path, battle.host, command)
    assert not terminal.get('pending_counterspell') and not terminal.get('reaction_prompt')
    assert await exact_replay(client, battle, '/reaction', battle.guest, answer) == response
    assert await request(client, battle, '/spell-confirm', battle.host, battle.confirm) == battle.confirmed
    assert await persisted(db_session, battle) == final


@pytest.mark.parametrize('source', ['manual', 'turn-start'])
@pytest.mark.parametrize('decision', ['decline', 'counterspell'])
async def test_a_new_observer_can_react_to_the_backup_spell_on_the_same_fall(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, source, decision):
    battle = await prepare_return(client, db_session, authentic_absorber, 'counterspell',
        start_observer_turn=source == 'turn-start')
    backup_position = {'x': 4, 'y': 7, 'z': 20}
    install_enemy(battle, ALLY, slots={'2nd': 1}, position=backup_position)
    # The wall hides the falling caster from the host while leaving both
    # the backup caster and their path to the falling creature unobstructed.
    battle.combat.grid_data = {**battle.combat.grid_data, '4_3': 'wall'}
    battle.combat.entity_positions = {
        **battle.combat.entity_positions, battle.caster.id: {'x': 0, 'y': 0, 'z': 20}}
    battle.caster.known_spells = battle.caster.prepared_spells = ['Banishment', 'Counterspell']
    battle.caster.spell_slots = {'3rd': 1, '4th': 1}

    path, command, _ = await origin(db_session, battle, source, combat_turn_intent, monkeypatch)
    opening = await request(client, battle, path, battle.host, command)
    await persisted(db_session, battle)
    assert opening['pending_counterspell'] and not opening.get('reaction_prompt')
    guard = await request(client, battle, '', battle.guest)
    original = guard['turn_states'][battle.observer.id]['pending_spell_reaction']
    first = choice(battle.observer, battle.combat, original, spell_slot_level=3)
    event_id = battle.event['id']
    token = turn_token(battle.combat)

    first_response = await request(client, battle, '/reaction', battle.guest, first)
    backup_wait = await persisted(db_session, battle)
    assert first_response.get('pending_counterspell') and not first_response.get('reaction_prompt'), (
        battle.combat.entity_positions[battle.target], battle.enemy['hp_current'], battle.rolls)
    assert first_response['reaction_effect']['outcome'] == 'countered'
    assert battle.combat.entity_positions[battle.target] == LEDGE
    assert battle.enemy['hp_current'] == 100 and battle.rolls == [(20, 1)]
    assert battle.caster.concentration is None and battle.caster.spell_slots == {'3rd': 1, '4th': 1}
    assert_enemy(battle, ALLY, backup_position, {'2nd': 0}, paid=True)
    next_spell, = windows(battle.session).values()
    assert (next_spell.caster_id, next_spell.reactor_id) == (ALLY, battle.caster.id)
    assert next_spell.reaction_id != original['pending_reaction_id']
    assert next_spell.pending_snapshot['target_id'] == battle.target
    assert battle.event['id'] == event_id
    host = await request(client, battle, '', battle.host)
    guest = await request(client, battle, '', battle.guest)
    prompt = host['turn_states'][battle.caster.id]['pending_spell_reaction']
    assert prompt['pending_reaction_id'] == next_spell.reaction_id
    assert not guest['turn_states'][battle.caster.id].get('pending_spell_reaction')
    parent_wait = await exact_replay(client, battle, path, battle.host, command)
    assert parent_wait['reaction_prompt']['pending_reaction_id'] == next_spell.reaction_id
    assert await exact_replay(client, battle, '/reaction', battle.guest, first) == first_response
    second = choice(battle.caster, battle.combat, prompt, decision,
        **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
    await request(client, battle, '/reaction', battle.guest, second, expected=403)
    assert await persisted(db_session, battle) == backup_wait

    second_response = await request(client, battle, '/reaction', battle.host, second)
    done = await persisted(db_session, battle)
    protected = decision == 'decline'
    assert battle.combat.entity_positions[battle.target] == {**LEDGE, 'z': 20 if protected else 0}
    assert battle.enemy['hp_current'] == (100 if protected else 93)
    assert battle.rolls == [(20, 1)] + ([] if protected else FALL_DICE)
    assert is_falling_under_protection(battle.session, battle.combat, battle.target) is protected
    assert battle.event['status'] == 'complete'
    assert_enemy(battle, ALLY, backup_position, {'2nd': 0}, paid=True)
    assert (battle.event['id'], turn_token(battle.combat)) == (event_id, token)
    assert battle.caster.spell_slots == {'3rd': int(protected), '4th': 1}
    assert second_response['reaction_effect']['outcome'] == ('resolved' if protected else 'countered')
    assert second_response['reaction_effect']['caster_id'] == ALLY

    first_terminal = await exact_replay(client, battle, '/reaction', battle.guest, first)
    assert not first_terminal.get('pending_counterspell') and not first_terminal.get('reaction_prompt')
    assert first_terminal['reaction_effect']['outcome'] == 'countered'
    final_root = await exact_replay(client, battle, path, battle.host, command)
    assert not final_root.get('pending_counterspell') and not final_root.get('reaction_prompt')
    assert await exact_replay(client, battle, '/reaction', battle.host, second) == second_response
    assert await persisted(db_session, battle) == done
