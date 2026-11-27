"""Native boss save damage and hostile Absorb Elements across both boss actions."""

from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from services.instant_counterspell_service import windows
from tests.integration.test_boss_feather_fall_179 import (
    enemy, get, native_boss, post, state, upload_env,  # noqa: F401
)
from tests.integration.test_enemy_ally_boss_feather_fall_280 import npc
from tests.integration.test_long_casting_counterspell import choice as counter_choice


pytestmark = [pytest.mark.integration, pytest.mark.parametrize(
    'native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])]

WIZARD = 'b283-hostile-wizard'
PEER = 'b283-hostile-peer'
BACKUP = 'b283-hostile-counterspell-wizard'


async def prepare(db, b, *, slots, nested=False, concentrating=False, second_wizard=False):
    b.rescuer.known_spells = b.rescuer.prepared_spells = ['Counterspell']
    b.rescuer.spell_slots = {'3rd': 1}
    b.rescuer.level = 5
    enemies = deepcopy(b.session.game_state['enemies'])
    source, = enemies
    action, = source[f'{b.kind}_actions']
    action.pop('push_distance_ft', None)
    action.pop('pull_distance_ft', None)

    wizard = npc(WIZARD, 'Hostile fire wizard', slots, spell='Absorb Elements')
    wizard['level'] = 5
    if concentrating:
        wizard['concentration'] = 'Bless'
    peer = (npc(PEER, 'Second hostile fire wizard', {'1st': 1}, spell='Absorb Elements')
        if second_wizard else npc(PEER, 'Hostile guard'))
    actors = [wizard, peer]
    positions = {WIZARD: b.before, PEER: {'x': 15, 'y': 7, 'z': 20}}
    action.update(damage_type='fire', damage_dice='4d6' if concentrating else '2d6',
        target_ids=[actor['id'] for actor in actors], target_names=[actor['name'] for actor in actors])
    if nested:
        actors.append(npc(BACKUP, 'Hostile counterspell wizard', {'3rd': 1}, spell='Counterspell'))
        actors[-1]['level'] = 5
        positions[BACKUP] = {'x': 11, 'y': 6, 'z': 20}
    enemies.extend(actors)
    b.session.game_state = {**b.session.game_state, 'enemies': enemies}
    b.combat.entity_positions = {**b.combat.entity_positions, **positions,
        b.ward.id: {'x': 18, 'y': 10, 'z': 20}, b.peer.id: {'x': 19, 'y': 10, 'z': 20}}
    b.combat.turn_order = [*b.combat.turn_order, *[
        {'character_id': actor['id'], 'name': actor['name'], 'initiative': index,
            'is_enemy': True, 'is_player': False} for index, actor in enumerate(actors, 1)]]
    b.queues[6].clear()
    b.queues[20].clear()
    b.queues[6].extend([6] * (4 if concentrating else 2))
    b.queues[20].extend([1, 20, *([10] if concentrating else [])])
    await db.commit()


async def open_damage(client, db, b):
    at = len(b.rolls)
    rotated = await post(client, b, 'real-turn-advance', '/end-turn', b.host,
        {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())})
    prompt = rotated[f'{b.kind}_action_prompt']
    assert prompt['actor_id'] == b.source_id
    assert prompt['actions'][0]['target_ids'] == [WIZARD, PEER]
    endpoint = f'/{b.kind}-action'
    command = {'combat_id': b.combat.id, 'window_id': prompt['window_id'],
        'actor_id' if b.kind == 'legendary' else 'source_id': b.source_id,
        'action_id': 'c179-move', 'target_ids': [WIZARD, PEER]}
    opened = await post(client, b, 'authored-fire-save-action', endpoint, b.host, command)
    await state(db, b)
    assert_paid_action(b)
    return endpoint, command, opened, at


def assert_paid_action(b):
    if b.kind == 'legendary':
        assert enemy(b, b.source_id)['legendary_action_uses_remaining'] == 1
    else:
        assert b.session.game_state['lair_action_used_round'] == b.combat.round_number
    assert b.ward.hp_current == b.peer.hp_current == b.rescuer.hp_current == 100


def assert_saved_damage(b, body, *, rolled, actual):
    assert not body.get('pending_counterspell') and not body.get('pending_damage')
    assert body['damage_roll']['rolls'] == [6] * (rolled // 6)
    assert body['damage_roll']['total'] == rolled
    rows = body['target_results']
    assert [row['target_id'] for row in rows] == [WIZARD, PEER]
    assert [row['save']['d20'] for row in rows] == [1, 20]
    assert [row['save']['success'] for row in rows] == [False, True]
    assert [row['base_damage'] for row in rows] == [rolled, rolled]
    assert [row['damage_after_save'] for row in rows] == [rolled, rolled // 2]
    assert [row['damage'] for row in rows] == actual
    assert [enemy(b, row['target_id'])['hp_current'] for row in rows] == [100 - value for value in actual]


@pytest.mark.parametrize('answer', [
    'decline', 'counter', 'counter-counter', 'concentration', 'counter-concentration', 'both-wizards'])
async def test_authored_boss_fire_waits_for_hostile_absorb_and_resumes_once(
        client, db_session, native_boss, answer):
    b = native_boss
    concentrating = answer in {'concentration', 'counter-concentration'}
    nested = answer == 'counter-counter'
    second_wizard = answer == 'both-wizards'
    declines = answer in {'decline', 'concentration'}
    rolled = 24 if concentrating else 12
    saved_dice = [*([(6, 6)] * (rolled // 6)), (20, 1), (20, 20)]
    await prepare(db_session, b, slots={'1st': 0, '2nd': 0, '3rd': 1, '4th': 1},
        nested=nested, concentrating=concentrating, second_wizard=second_wizard)
    eligible = enemy_absorb_payment_choice(b.session, b.combat, enemy(b, WIZARD),
        [{'damage_type': 'fire', 'damage': rolled, 'magical': False}])
    assert eligible['slot_level'] == 3 and eligible['damage_prevented'] == rolled // 2

    endpoint, command, opened, at = await open_damage(client, db_session, b)
    assert opened.get('pending_counterspell') and opened.get('pending_damage'), (
        'The original fire save bypassed the eligible hostile Absorb Elements caster',
        enemy(b, WIZARD)['hp_current'], enemy(b, WIZARD)['spell_slots'])
    assert opened['reaction_prompt'] is None
    assert b.rolls[at:] == saved_dice
    assert [enemy(b, identity)['hp_current'] for identity in [WIZARD, PEER]] == [100, 100]
    assert enemy(b, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0, '3rd': 0, '4th': 1}
    assert get_turn_state(b.combat, WIZARD)['reaction_used']
    assert not enemy(b, WIZARD).get('class_resources', {}).get('absorb_elements')
    window, = windows(b.session).values()
    assert window.caster_id == WIZARD and window.stack[0].spell_level == 3
    host = await get(client, b, 'non-controller-view', b.host)
    assert not host['turn_states'].get(b.rescuer.id, {}).get('pending_spell_reaction')
    guest = await get(client, b, 'authorized-counterspell-view', b.guest)
    prompt = guest['turn_states'][b.rescuer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == WIZARD
    assert any(option['type'] == 'counterspell' and option['target_id'] == WIZARD
        for option in prompt['options'])
    selected = counter_choice(b.rescuer, b.combat, prompt, 'decline' if declines else 'counterspell',
        **({} if declines else {'spell_slot_level': 3}))

    waiting = await state(db_session, b)
    await post(client, b, 'wrong-controller', '/reaction', b.host, selected, 403)
    await post(client, b, 'cannot-counter-boss-instead-of-wizard', '/reaction', b.guest,
        {**selected, 'target_id': b.source_id}, 409)
    assert await post(client, b, 'original-boss-waiting-replay', endpoint, b.host, command) == opened
    assert await state(db_session, b) == waiting

    reaction = await post(client, b, 'authorized-counterspell-choice', '/reaction', b.guest, selected)
    completed = await state(db_session, b)
    terminal = await post(client, b, 'original-boss-terminal-replay', endpoint, b.host, command)
    assert await post(client, b, 'exact-original-counterspell-choice', '/reaction', b.guest, selected) == reaction
    assert await post(client, b, 'exact-original-boss-terminal', endpoint, b.host, command) == terminal
    assert await state(db_session, b) == completed
    assert not windows(b.session)
    assert_paid_action(b)

    protected = declines or nested
    outcome = 'resolved' if protected else 'countered'
    effect = reaction['reaction_effect']
    assert effect['caster_id'] == WIZARD
    assert effect['outcome'] == outcome and effect['slot_level'] == 3
    assert effect['damage_prevented'] == (rolled // 2 if protected else 0)
    first_result, second_result = terminal['target_results']
    assert first_result['absorb_elements']['outcome'] == outcome
    assert_saved_damage(b, terminal, rolled=rolled,
        actual=[rolled // 2 if protected else rolled, rolled // (4 if second_wizard else 2)])
    caster = enemy(b, WIZARD)
    assert caster['spell_slots'] == {'1st': 0, '2nd': 0, '3rd': 0, '4th': 1}
    assert get_turn_state(b.combat, WIZARD)['reaction_used']
    assert ('fire_resistance' in caster['conditions']) is protected
    rider = caster.get('class_resources', {}).get('absorb_elements')
    if protected:
        assert rider['damage_type'] == 'fire' and rider['damage_dice'] == '3d6'
    else:
        assert rider is None
    assert b.rescuer.spell_slots == {'3rd': int(declines)}
    assert bool(get_turn_state(b.combat, b.rescuer.id).get('reaction_used')) is not declines
    if nested:
        assert enemy(b, BACKUP)['spell_slots'] == {'3rd': 0}
        assert get_turn_state(b.combat, BACKUP)['reaction_used']
    if second_wizard:
        second_effect = second_result['absorb_elements']
        assert second_effect['caster_id'] == PEER and second_effect['outcome'] == 'resolved'
        assert second_effect['slot_level'] == 1 and second_effect['damage_prevented'] == rolled // 4
        assert enemy(b, PEER)['spell_slots'] == {'1st': 0}
        assert get_turn_state(b.combat, PEER)['reaction_used']
        assert 'fire_resistance' in enemy(b, PEER)['conditions']
    else:
        assert second_result.get('absorb_elements') is None
    if concentrating:
        check = first_result['concentration_check']
        assert caster['concentration'] == ('Bless' if protected else None)
        assert check['dc'] == (10 if protected else 12) and check['d20'] == 10
        assert check['broke'] is not protected
        saved_dice.append((20, 10))
    assert b.rolls[at:] == saved_dice


async def test_authored_boss_fire_exhausted_hostile_caster_keeps_original_damage(
        client, db_session, native_boss):
    b = native_boss
    await prepare(db_session, b, slots={'1st': 0})
    endpoint, command, result, at = await open_damage(client, db_session, b)
    assert_saved_damage(b, result, rolled=12, actual=[12, 6])
    assert enemy(b, WIZARD)['spell_slots'] == {'1st': 0}
    assert not get_turn_state(b.combat, WIZARD).get('reaction_used')
    assert not windows(b.session)
    completed = await state(db_session, b)
    assert await post(client, b, 'original-uninterrupted-damage-replay', endpoint, b.host, command) == result
    assert await state(db_session, b) == completed
    assert b.rolls[at:] == [(6, 6), (6, 6), (20, 1), (20, 20)]
