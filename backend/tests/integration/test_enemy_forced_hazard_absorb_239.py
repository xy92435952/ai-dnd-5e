"""Native checks for enemy defenses at forced-movement hazard contact."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_battle_master_trip import battle, trip_battle  # noqa: F401
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_indomitable_hazards import HAZARD
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration

MODES = ('automatic', 'exhausted', 'spent', 'decline', 'counter')


async def prepare_enemy(db, session, combat, hero, *, mode, observer_x, thunder_resistant=False):
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    enemy.update(char_class='Wizard', level=5, equipment={}, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': int(mode != 'exhausted')})
    if thunder_resistant:
        enemy['resistances'] = ['thunder']
    session.game_state = state
    if mode == 'spent':
        save_turn_state(combat, enemy['id'], {**get_turn_state(combat, enemy['id']), 'reaction_used': True})
    observer, guest = (await add_counter_guest(db, session, combat, hero, position=observer_x)
        if mode in {'counter', 'decline'} else (None, None))
    await db.commit()
    return observer, guest


async def choose_push(client, battle_context, dice, *, d20=(19, 1, 1), damage=(3, 3, 3, 5)):
    session, combat, hero, headers, body, _ = battle_context
    url = f'/game/combat/{session.id}'
    roll, _ = dice
    roll(d20=d20, damage=damage)
    attack = await request(client, 'hit', url + '/attack-roll', headers, body)
    assert attack['pending_maneuver'] and attack['d20'] == 19
    selection = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': 'target', 'maneuver_distance_ft': 15,
        'pending_reaction_id': attack['reaction_prompt']['pending_reaction_id']}
    decided = await request(client, 'pushing attack', url + '/reaction', headers, selection)
    assert not decided.get('pending_save')
    return url, selection, {'pending_attack_id': attack['pending_attack_id']}


def terminal_hazard_damage(mode):
    return 2 if mode in {'automatic', 'decline'} else 5


async def terminal_forced_move(client, db, *, session, combat, hero, host, url, endpoint, root, root_key,
        opening, rolls, original_rolls, mode, observer, guest, body_damage, contact, monkeypatch):
    label = f'{endpoint[1:]}-{mode}'
    expected_damage = terminal_hazard_damage(mode)
    assert rolls == original_rolls, rolls
    await refresh(db, session, combat)
    enemy = session.game_state['enemies'][0]
    assert get_turn_state(combat, enemy['id'])['movement_used'] == 0
    if observer:
        await refresh(db, observer)
        assert opening['pending_movement'] and opening['pending_counterspell']
        assert opening.get('reaction_prompt') is None
        assert combat.entity_positions['target'] == contact
        assert enemy['hp_current'] == 100 - body_damage and enemy['spell_slots'] == {'1st': 0}
        assert observer.spell_slots == {'3rd': 1}
        assert get_turn_state(combat, enemy['id'])['reaction_used']
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.pending_snapshot['hazard']['rolled_damage'] == 5
        assert window.pending_snapshot['saving_throw']['d20'] == 1
        host_board = await request(client, label + '-host-board', url, host)
        assert (host_board['turn_states'].get(observer.id) or {}).get('pending_spell_reaction') is None
        prompt = await guest_prompt(client, label + '-guest-board', url, guest, observer, 'target')
        assert prompt['enemy_hazard_absorb_counterspell']
        assert prompt['hazard_target_id'] == 'target' and prompt['instant_spell_id'] == window.pending_spell_id
        assert await request(client, label + '-waiting-replay', url + endpoint, host, root) == opening

        command = (choice(observer, combat, prompt, 'counterspell', spell_slot_level=3) if mode == 'counter'
            else choice(observer, combat, prompt, 'decline'))
        await request(client, label + '-wrong-owner', url + '/reaction', host, command, status=403)
        await request(client, label + '-wrong-target', url + '/reaction', guest,
            {**command, 'target_id': hero.id}, status=409)
        if mode == 'counter':
            await refresh(db, session)
            gameplay = read_gameplay_state(session)
            record = gameplay.adjudication.combat_commands[root_key]
            original_fingerprint = record.fingerprint
            record.fingerprint = '0' * 64
            write_gameplay_state(session, gameplay)
            await db.commit()
            await request(client, label + '-tampered-root', url + '/reaction', guest, command, status=409)
            await refresh(db, session, combat, observer)
            assert session.game_state['enemies'][0]['hp_current'] == 100 - body_damage
            assert observer.spell_slots == {'3rd': 1} and combat.entity_positions['target'] == contact
            assert rolls == original_rolls, rolls
            gameplay = read_gameplay_state(session)
            gameplay.adjudication.combat_commands[root_key].fingerprint = original_fingerprint
            write_gameplay_state(session, gameplay)
            await db.commit()

            from services import state_revision_service

            before_failure = deepcopy((session.game_state, combat.entity_positions, combat.turn_states,
                session.combat_revision))

            async def reject_commit(connection, changed_session, **kwargs):
                assert changed_session.game_state['enemies'][0]['hp_current'] == 100 - body_damage - expected_damage
                terminal_receipts = read_gameplay_state(changed_session).adjudication.combat_commands
                assert not terminal_receipts[root_key].response.get('pending_movement')
                assert terminal_receipts[f"reaction:{command['pending_reaction_id']}"].response
                raise RuntimeError('forced hazard terminal receipt rolled back')

            with monkeypatch.context() as fault:
                fault.setattr(state_revision_service, 'commit_revisioned', reject_commit)
                with pytest.raises(RuntimeError, match='forced hazard terminal receipt rolled back'):
                    await client.post(url + '/reaction', headers=guest, json=command)
            await refresh(db, session, combat, observer)
            assert (session.game_state, combat.entity_positions, combat.turn_states,
                session.combat_revision) == before_failure
            assert observer.spell_slots == {'3rd': 1} and rolls == original_rolls
            assert await request(client, label + '-rollback-root', url + endpoint, host, root) == opening
        resolved = await request(client, label + '-resolve', url + '/reaction', guest, command)
        assert not resolved.get('pending_movement') and not resolved.get('pending_counterspell')
        assert resolved['reaction_effect']['absorb_elements']['counterspelled'] is (mode == 'counter')
        assert await request(client, label + '-child-replay', url + '/reaction', guest, command) == resolved
        await refresh(db, session, combat, observer)
        assert observer.spell_slots == {'3rd': int(mode == 'decline')}
        assert not read_gameplay_state(session).adjudication.instant_counter_windows
        final = await request(client, label + '-terminal', url + endpoint, host, root)
    else:
        final = opening

    assert not final.get('pending_movement') and not final.get('pending_counterspell')
    assert await request(client, label + '-terminal-replay', url + endpoint, host, root) == final
    await refresh(db, session, combat)
    enemy = session.game_state['enemies'][0]
    assert (enemy['hp_current'], enemy['spell_slots']) == (
        100 - body_damage - expected_damage, {'1st': int(mode == 'spent')}), enemy
    assert bool(get_turn_state(combat, enemy['id'])['reaction_used']) is (mode != 'exhausted')
    assert get_turn_state(combat, enemy['id'])['movement_used'] == 0
    assert rolls == original_rolls, rolls
    return final


@pytest.mark.parametrize('mode', MODES)
async def test_direct_pushing_attack_into_fire(client, db_session, trip_battle, recorded_dice, mode, monkeypatch):
    session, combat, hero, headers, _, _ = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing']}
    combat.grid_data = {'7_5': deepcopy(HAZARD)}
    observer, guest = await prepare_enemy(db_session, session, combat, hero, mode=mode, observer_x=10)
    url, _, root = await choose_push(client, trip_battle, recorded_dice)
    opening = await request(client, 'weapon damage and push', url + '/damage-roll', headers, root)
    final = await terminal_forced_move(client, db_session, session=session, combat=combat, hero=hero,
        host=headers, url=url, endpoint='/damage-roll', root=root, root_key=f"damage:{root['pending_attack_id']}",
        opening=opening, rolls=recorded_dice[1], original_rolls=[
            (20, 19), (20, 1), (6, 3), (6, 3), (10, 3), (6, 5), (20, 1)],
        mode=mode, observer=observer, guest=guest, body_damage=12, contact={'x': 7, 'y': 5}, monkeypatch=monkeypatch)
    await refresh(db_session, hero)
    effect = final['maneuver_effect']
    hazard, = effect['hazards']
    assert effect['distance_ft'] == 15 and combat.entity_positions['target'] == {'x': 9, 'y': 5}
    assert final['total_damage'] == 12 and hazard['rolled_damage'] == 5 and hazard['saving_throw']['d20'] == 1
    assert hazard['damage'] == terminal_hazard_damage(mode)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert get_turn_state(combat, hero.id)['attacks_made'] == 1


@pytest.mark.parametrize('mode', MODES)
async def test_thunderwave_push_hits_resistant_enemy_then_fire_tile(
        client, db_session, push_battle, recorded_dice, mode, monkeypatch):
    session, caster, combat, headers, body, ward = push_battle
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 1, 'y': 10},
        'target': {'x': 3, 'y': 5}}
    observer, guest = await prepare_enemy(db_session, session, combat, caster, mode=mode, observer_x=15,
        thunder_resistant=True)
    url = f'/game/combat/{session.id}'
    recorded_dice[0](d20=[1, 1], damage=[4, 4, 5])
    declared = await request(client, 'declare thunderwave', url + '/spell-roll', headers, body)
    root = {'pending_spell_id': declared['pending_spell_id']}
    opening = await request(client, 'thunderwave damage and push', url + '/spell-confirm', headers, root)
    final = await terminal_forced_move(client, db_session, session=session, combat=combat, hero=caster,
        host=headers, url=url, endpoint='/spell-confirm', root=root, root_key=f"spell-confirm:{root['pending_spell_id']}",
        opening=opening, rolls=recorded_dice[1], original_rolls=[(20, 1), (8, 4), (8, 4), (6, 5), (20, 1)],
        mode=mode, observer=observer, guest=guest, body_damage=4, contact={'x': 4, 'y': 5}, monkeypatch=monkeypatch)
    await refresh(db_session, caster)
    damage_row, = final['target_results']
    assert damage_row['target_id'] == 'target' and damage_row['damage'] == 4 and damage_row['save']['d20'] == 1
    effect = damage_row['forced_movement']
    hazard, = effect['hazards']
    assert effect['distance_ft'] == 10 and combat.entity_positions['target'] == {'x': 5, 'y': 5}
    assert hazard['rolled_damage'] == 5 and hazard['saving_throw']['d20'] == 1
    assert hazard['damage'] == terminal_hazard_damage(mode)
    assert caster.spell_slots['1st'] == 2



async def test_nested_pushing_fire_counter_resumes_later_hazard_once(
        client, db_session, trip_battle, recorded_dice):
    session, combat, hero, host, _, _ = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing']}
    combat.grid_data = {f'{x}_5': deepcopy(HAZARD) for x in (7, 8)}
    guest_wizard, guest = await prepare_enemy(db_session, session, combat, hero, mode='counter', observer_x=10)
    host_wizard = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        is_player=False, name='Second observer', race='Human', char_class='Wizard', level=5,
        hp_current=30, ability_scores=deepcopy(guest_wizard.ability_scores),
        derived=deepcopy(guest_wizard.derived), known_spells=['Counterspell'],
        prepared_spells=['Counterspell'], spell_slots={'3rd': 1}, equipment={},
        class_resources={}, conditions=[], condition_durations={})
    db_session.add(host_wizard)
    set_character_control(session, host_wizard, user_id=hero.user_id)
    first_enemy = deepcopy(session.game_state['enemies'][0])
    first_enemy['spell_slots'] = {'1st': 1, '2nd': 1}
    guard = {'id': 'guard', 'name': 'Countering guard', 'hp_current': 100, 'char_class': 'Wizard',
        'level': 5, 'equipment': {}, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
        'spell_slots': {'3rd': 1}, 'conditions': [], 'derived': {'ac': 10, 'hp_max': 100}}
    session.game_state = {**session.game_state, 'enemies': [first_enemy, guard],
        'companion_ids': [*(session.game_state.get('companion_ids') or []), host_wizard.id]}
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 9, 'y': 6},
        host_wizard.id: {'x': 4, 'y': 6}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'guard', 'name': guard['name'], 'is_enemy': True},
        {'character_id': host_wizard.id, 'name': host_wizard.name, 'is_player': False}]
    await db_session.commit()
    url, _, root = await choose_push(client, trip_battle, recorded_dice,
        d20=[19, 1, 1, 1], damage=[3, 3, 3, 5, 6])
    rolls = recorded_dice[1]
    opening = await request(client, 'nested push', url + '/damage-roll', host, root)
    assert opening['pending_counterspell'] and opening['pending_movement']
    prompt = await guest_prompt(client, 'nested guest prompt', url, guest, guest_wizard, 'target')
    first = choice(guest_wizard, combat, prompt, 'counterspell', spell_slot_level=3)
    waiting = await request(client, 'nested guest counter', url + '/reaction', guest, first)
    assert waiting['pending_counterspell'] and waiting.get('reaction_prompt') is None
    await refresh(db_session, session, combat, guest_wizard)
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
    assert session.game_state['enemies'][0]['hp_current'] == 88
    assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0} and guest_wizard.spell_slots == {'3rd': 0}
    original = [(20, 19), (20, 1), (6, 3), (6, 3), (10, 3), (6, 5), (20, 1)]
    assert rolls == original
    board = await request(client, 'nested host prompt', url, host)
    next_prompt = board['turn_states'][host_wizard.id]['pending_spell_reaction']
    assert next_prompt['caster_id'] == 'guard' and next_prompt['enemy_hazard_absorb_counterspell']
    assert next_prompt['hazard_target_id'] == 'target'
    assert await request(client, 'nested latest waiting replay', url + '/reaction', guest, first) == waiting
    last = choice(host_wizard, combat, next_prompt, 'counterspell', spell_slot_level=3)
    resolved = await request(client, 'nested host counter', url + '/reaction', host, last)
    assert not resolved['pending_counterspell'] and not resolved['pending_movement']
    effect = resolved['reaction_effect']['absorb_elements']
    assert effect['counterspelled'] and any(event['kind'] == 'countered' and event['caster_id'] == 'guard'
        for event in effect['counterspell_events'])
    assert await request(client, 'nested host replay', url + '/reaction', host, last) == resolved
    first_terminal = await request(client, 'nested guest terminal', url + '/reaction', guest, first)
    assert not first_terminal['pending_counterspell'] and first_terminal['reaction_effect']['absorb_elements'] == effect
    assert await request(client, 'nested guest replay', url + '/reaction', guest, first) == first_terminal

    final = await request(client, 'nested weapon terminal', url + '/damage-roll', host, root)
    assert await request(client, 'nested weapon replay', url + '/damage-roll', host, root) == final
    route = final['maneuver_effect']
    assert route['distance_ft'] == 15 and route['to'] == {'x': 9, 'y': 5}
    assert [row['rolled_damage'] for row in route['hazards']] == [5, 6]
    assert [row['damage'] for row in route['hazards']] == [5, 6]
    assert [row['saving_throw']['d20'] for row in route['hazards']] == [1, 1]
    assert rolls == [*original, (6, 6), (20, 1)]
    await refresh(db_session, session, combat, hero, host_wizard)
    assert session.game_state['enemies'][0]['hp_current'] == 77
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0, '2nd': 1}
    assert get_turn_state(combat, 'target')['movement_used'] == 0
    assert get_turn_state(combat, hero.id)['attacks_made'] == 1
    assert hero.class_resources['superiority_dice_remaining'] == 2 and host_wizard.spell_slots == {'3rd': 0}
