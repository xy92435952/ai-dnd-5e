"""Real NPC weapon retaliation preserves Rebuke and each paid defense receipt."""

from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def add_counter_guest(db, session, combat, hero, *, position):
    guest = User(id=str(uuid4()), username=f'rebuke-guest-{uuid4().hex[:8]}', password_hash='unused')
    db.add(guest)
    await db.flush()
    observer = Character(id=str(uuid4()), session_id=session.id, user_id=guest.id, is_player=True,
        name='Visiting wizard', race='Human', char_class='Wizard', level=5, hp_current=30,
        ability_scores=deepcopy(hero.ability_scores), derived={'hp_max': 30, 'ac': 15, 'speed': 30},
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1},
        class_resources={}, conditions=[], condition_durations={}, equipment={})
    db.add(observer)
    session.is_multiplayer = True
    session.host_user_id = hero.user_id
    set_character_control(session, hero, user_id=hero.user_id)
    set_character_control(session, observer, user_id=guest.id)
    last_seen = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add_all([
        SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
                      role='host', last_seen_at=last_seen),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=observer.id,
                      role='player', last_seen_at=last_seen),
    ])
    combat.turn_order = [*combat.turn_order,
        {'character_id': observer.id, 'name': observer.name, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': position, 'y': 5}}
    return observer, {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}


async def refresh(db, *items):
    for item in items:
        await db.refresh(item)


async def guest_prompt(client, label, url, guest, observer, caster_id):
    board = await request(client, label, url, guest)
    prompt = board['turn_states'][observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == caster_id and prompt['reactor_character_id'] == observer.id
    assert prompt['spell_level'] == 1 and prompt['options'][0]['spell_slot_level'] == 3
    return prompt


@pytest.mark.parametrize('mode,save_d20,expected_hp', [
    ('automatic', 1, 97),
    ('counter-absorb', 1, 93),
    ('decline-after-save', 20, 99),
    ('nested-decline', 1, 97),
    ('exhausted', 1, 93),
])
async def test_paid_incoming_rebuke_runs_enemy_absorb_on_the_same_fire_damage(
        client, db_session, incoming_battle, recorded_dice, mode, save_d20, expected_hp):
    session, hero, combat, host, plan = incoming_battle
    hero.known_spells, hero.concentration, hero.equipment = ['Hellish Rebuke'], None, {}
    hero.spell_slots = {'1st': 2}
    npc, = deepcopy(session.game_state['enemies'])
    npc.update(multiattack=1, char_class='Wizard', equipment={}, known_spells=['Absorb Elements'],
               prepared_spells=['Absorb Elements'], spell_slots={'1st': int(mode != 'exhausted')})
    session.game_state = {**session.game_state, 'enemies': [npc]}
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 4, 'y': 5}}
    has_guest = mode in {'counter-absorb', 'decline-after-save', 'nested-decline'}
    observer, guest = await add_counter_guest(db_session, session, combat, hero,
        position=15 if mode == 'nested-decline' else 17) if has_guest else (None, None)
    await db_session.commit()

    label = f'incoming-rebuke-{mode}'
    url = f'/game/combat/{session.id}'
    queue, rolls = recorded_dice
    queue(d20=[12, save_d20], damage=[4, 3, 4])
    rolls.clear()
    attack_request = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, f'{label}-original-attack', url + '/ai-turn', host, attack_request)
    incoming = opening['reaction_prompt']
    assert incoming['resolution_stage'] == 'after_damage'
    assert opening['damage'] == 4 and opening['target_new_hp'] == 26 and opening['attack_result']['d20'] == 12
    assert rolls == [(20, 12), (6, 4)]
    rebuke = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'hellish_rebuke',
              'pending_reaction_id': incoming['pending_reaction_id'], 'spell_slot_level': 1}
    response = await request(client, f'{label}-rebuke', url + '/reaction', host, rebuke)

    prior_choice = None
    if mode == 'nested-decline':
        assert response['pending_counterspell']
        assert rolls == [(20, 12), (6, 4)]
        root_prompt = await guest_prompt(client, f'{label}-first-counter', url, guest, observer, hero.id)
        prior_choice = choice(observer, combat, root_prompt, 'decline')
        response = await request(client, f'{label}-prior-choice', url + '/reaction', guest, prior_choice)

    await refresh(db_session, session, combat, hero)
    enemy = session.game_state['enemies'][0]
    capture(f'{label}-checkpoint', {'hp': enemy['hp_current'], 'slots': enemy['spell_slots'],
        'rolls': rolls, 'reaction_used': get_turn_state(combat, npc['id']).get('reaction_used'),
        'hero_hp': hero.hp_current, 'hero_slots': hero.spell_slots, 'received': response})
    assert hero.hp_current == 26 and hero.spell_slots == {'1st': 1} and plan.await_count == 1
    expected_dice = [(20, 12), (6, 4), (10, 3), (10, 4), (20, save_d20)]
    assert rolls == expected_dice
    assert enemy['spell_slots'] == {'1st': 0}
    expect_absorb = mode != 'exhausted'
    assert bool(get_turn_state(combat, npc['id']).get('reaction_used')) is expect_absorb

    if has_guest:
        assert response.get('pending_counterspell') and enemy['hp_current'] == 100
        assert len(read_gameplay_state(session).adjudication.instant_counter_windows) == 1
        prompt = await guest_prompt(client, f'{label}-absorb-prompt', url, guest, observer, npc['id'])
        assert prompt['pending_reaction_id'] != (prior_choice or {}).get('pending_reaction_id')
        host_board = await request(client, f'{label}-host-board', url, host)
        assert (host_board['turn_states'].get(observer.id) or {}).get('pending_spell_reaction') is None
        waiting = await request(client, f'{label}-parent-waiting-replay', url + '/reaction', host, rebuke)
        assert waiting['pending_counterspell'] and waiting['reaction_prompt'] is None
        attack_waiting = await request(client, f'{label}-attack-waiting-replay', url + '/ai-turn', host, attack_request)
        assert attack_waiting['attack_result']['d20'] == 12 and attack_waiting['damage'] == 4
        assert attack_waiting['pending_counterspell'] and attack_waiting['reaction_prompt'] is None
        command = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3) if mode == 'counter-absorb' else (
            choice(observer, combat, prompt, 'decline'))
        await request(client, f'{label}-non-owner-counter', url + '/reaction', host, command, status=403)
        await request(client, f'{label}-different-target', url + '/reaction', guest,
                      {**command, 'target_id': hero.id}, status=409)
        if mode == 'counter-absorb' or prior_choice:
            earlier_request = prior_choice or rebuke
            key = f"reaction:{earlier_request['pending_reaction_id']}"
            await db_session.refresh(session)
            saved = read_gameplay_state(session)
            fingerprint = saved.adjudication.combat_commands[key].fingerprint
            saved.adjudication.combat_commands[key].fingerprint = '0' * 64
            write_gameplay_state(session, saved)
            await db_session.commit()
            await request(client, f'{label}-altered-parent-receipt', url + '/reaction', guest, command, status=409)
            await refresh(db_session, session, observer)
            assert observer.spell_slots == {'3rd': 1}
            assert session.game_state['enemies'][0]['hp_current'] == 100 and rolls == expected_dice
            saved = read_gameplay_state(session)
            saved.adjudication.combat_commands[key].fingerprint = fingerprint
            write_gameplay_state(session, saved)
            await db_session.commit()

        child = await request(client, f'{label}-complete-defense', url + '/reaction', guest, command)
        assert not child.get('pending_counterspell')
        assert await request(client, f'{label}-defense-exact-replay', url + '/reaction', guest, command) == child
        if prior_choice is not None:
            earlier = await request(client, f'{label}-prior-replay', url + '/reaction', guest, prior_choice)
            assert not earlier.get('pending_counterspell')
            assert (earlier.get('reaction_effect') or {}).get('damage_dealt') == 3

    final = await request(client, f'{label}-rebuke-terminal', url + '/reaction', host, rebuke)
    assert not final.get('pending_counterspell')
    effect = final['reaction_effect']
    assert effect['damage_roll']['rolls'] == [3, 4] and effect['save']['d20'] == save_d20
    assert effect['damage_dealt'] == 100 - expected_hp and effect['target_id'] == npc['id']
    assert effect['damage_before_resistance'] == (3 if save_d20 == 20 else 7)
    if expect_absorb:
        defense = effect['enemy_absorption']
        assert defense['target_id'] == npc['id'] and defense['slot_used'] == '1st'
        assert defense['damage_type'] == 'fire' and defense['counterspelled'] is (mode == 'counter-absorb')
    else:
        assert 'enemy_absorption' not in effect
    assert final['target_state']['hp_current'] == expected_hp
    assert await request(client, f'{label}-rebuke-exact-replay', url + '/reaction', host, rebuke) == final
    await refresh(db_session, session, combat, hero, *([observer] if observer is not None else []))
    terminal_enemy = session.game_state['enemies'][0]
    assert terminal_enemy['hp_current'] == expected_hp and terminal_enemy['spell_slots'] == {'1st': 0}
    assert ('fire_resistance' in terminal_enemy['conditions']) is (expect_absorb and mode != 'counter-absorb')
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert hero.hp_current == 26 and hero.spell_slots == {'1st': 1}
    if observer is not None:
        assert observer.spell_slots == {'3rd': int(mode != 'counter-absorb')}
    assert rolls == expected_dice and plan.await_count == 1

    completed = await request(client, f'{label}-resume-original-attack', url + '/ai-turn', host, attack_request)
    assert completed['next_turn_index'] == 1 and not completed.get('reaction_prompt')
    if expect_absorb:
        assert completed['attack_result']['d20'] == 12 and completed['damage'] == 4
        assert await request(client, f'{label}-attack-exact-replay', url + '/ai-turn', host, attack_request) == completed
    assert rolls == expected_dice and plan.await_count == 1
