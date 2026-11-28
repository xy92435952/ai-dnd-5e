"""Native single NPC targets can Shield an authored legendary or lair attack."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_service import enemy_shield_payment_choice
from services.instant_counterspell_service import windows
from tests.integration.test_boss_enemy_absorb_elements_283 import assert_paid_action
from tests.integration.test_boss_feather_fall_179 import (
    enemy, get, native_boss, post, state, upload_env,  # noqa: F401
)
from tests.integration.test_enemy_ally_boss_feather_fall_280 import npc
from tests.integration.test_long_casting_counterspell import choice as counter_choice


pytestmark = [pytest.mark.integration, pytest.mark.parametrize(
    'native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])]

WIZARD = 'b332-defending-npc-wizard'
BACKUP = 'b332-hostile-counterspell-wizard'
ACTION = 'b332-tail'
WAITING = ('pending_save', 'pending_defense', 'pending_counterspell', 'pending_damage', 'reaction_prompt')


async def prepare(db, b, *, mode='eligible', nested=False, observer=False):
    b.rescuer.known_spells = b.rescuer.prepared_spells = ['Counterspell'] if observer else []
    b.rescuer.spell_slots = {'3rd': 1} if observer else {}
    if observer:
        b.rescuer.level = 5
    enemies = deepcopy(b.session.game_state['enemies'])
    source, = enemies
    source[f'{b.kind}_actions'] = [{
        'id': ACTION, 'name': 'Tail strike', 'cost': 2 if b.kind == 'legendary' else 1,
        'attack_bonus': 5, 'damage_dice': '1d6', 'damage_type': 'bludgeoning',
        'target_ids': [WIZARD], 'target_names': ['Ledge wizard'],
    }]
    wizard = npc(WIZARD, 'Ledge wizard', {'1st': 0, '2nd': int(mode != 'empty-slot')}, spell='Shield')
    wizard.update(ac=15, level=3)
    actors = [wizard]
    positions = {WIZARD: {'x': 15, 'y': 5, 'z': 20},
        b.ward.id: {'x': 18, 'y': 10, 'z': 20}, b.peer.id: {'x': 19, 'y': 10, 'z': 20}}
    if nested:
        backup = npc(BACKUP, 'Hostile counterspell wizard', {'3rd': 1}, spell='Counterspell')
        backup['level'] = 5
        actors.append(backup)
        positions[BACKUP] = {'x': 11, 'y': 6, 'z': 20}
    b.session.game_state = {**b.session.game_state, 'enemies': [*enemies, *actors]}
    b.combat.entity_positions = {**b.combat.entity_positions, **positions}
    b.combat.turn_order = [*b.combat.turn_order, *[
        {'character_id': actor['id'], 'name': actor['name'], 'initiative': index,
            'is_enemy': True, 'is_player': False} for index, actor in enumerate(actors, 1)]]
    if mode == 'used-reaction':
        save_turn_state(b.combat, WIZARD, {**get_turn_state(b.combat, WIZARD), 'reaction_used': True})
    d20 = {'natural-1': 1, 'natural-20': 20}.get(mode, 12)
    b.queues[20].clear()
    b.queues[20].append(d20)
    b.queues[6].clear()
    b.queues[6].extend([4, 3] if mode == 'natural-20' else [4])
    await db.commit()
    return d20


async def open_attack(client, db, b):
    at = len(b.rolls)
    ended = await post(client, b, 'real-turn-advance', '/end-turn', b.host,
        {'combat_id': b.combat.id, 'expected_turn_token': turn_token(b.combat), 'request_id': str(uuid4())})
    prompt = ended[f'{b.kind}_action_prompt']
    assert prompt['actor_id'] == b.source_id and prompt['actions'][0]['target_ids'] == [WIZARD]
    endpoint = f'/{b.kind}-action'
    command = {'combat_id': b.combat.id, 'window_id': prompt['window_id'], 'action_id': ACTION,
        'actor_id' if b.kind == 'legendary' else 'source_id': b.source_id, 'target_id': WIZARD}
    opened = await post(client, b, 'original-authored-boss-attack', endpoint, b.host, command)
    await state(db, b)
    assert_paid_action(b)
    return endpoint, command, opened, at


def assert_attack(body, d20, ac, hit):
    expected = (d20, d20 + 5, ac, hit, d20 == 20)
    fields = ('d20', 'attack_total', 'target_ac', 'hit', 'is_crit')
    for copy in (body['attack'], body['dice_result']['attack'], body['special_action']['attack']):
        assert tuple(copy[field] for field in fields) == expected


@pytest.mark.parametrize('mode', ['eligible', 'empty-slot', 'used-reaction', 'natural-1', 'natural-20'])
async def test_authored_npc_shield_uses_only_a_legal_reaction(client, db_session, native_boss, mode):
    b = native_boss
    d20 = await prepare(db_session, b, mode=mode)
    blocked = mode == 'eligible'
    forecast = {'d20': d20, 'attack_total': d20 + 5, 'target_ac': 15, 'hit': d20 != 1}
    payment = enemy_shield_payment_choice(b.session, b.combat, enemy(b, WIZARD), forecast)
    assert payment == (('2nd', 2) if blocked else None)

    endpoint, command, first, at = await open_attack(client, db_session, b)
    final = await state(db_session, b)
    live = enemy(b, WIZARD)
    hit = not blocked and d20 != 1
    damage_dice = [4, 3] if d20 == 20 else [4]
    dice = [(20, d20), *([(6, value) for value in damage_dice] if hit else [])]
    expected_hp = 100 - (sum(damage_dice) if hit else 0)
    slots = {'1st': 0, '2nd': int(mode not in {'empty-slot', 'eligible'})}
    assert (live['spell_slots'], live['hp_current']) == (slots, expected_hp)
    assert_attack(first, d20, 20 if blocked else 15, hit)
    assert first['total_damage'] == 100 - expected_hp
    assert ('shield_spell' in live['conditions']) is blocked
    assert bool(get_turn_state(b.combat, WIZARD).get('reaction_used')) is (blocked or mode == 'used-reaction')
    assert b.rolls[at:] == dice
    assert not any(first.get(key) for key in WAITING)
    assert not windows(b.session)
    assert await post(client, b, 'original-terminal-exact', endpoint, b.host, command) == first
    assert await state(db_session, b) == final


@pytest.mark.parametrize('decision', ['decline', 'counter', 'counter-counter'])
async def test_authored_npc_shield_waits_for_counterspell_and_resumes_the_original_attack(
        client, db_session, native_boss, decision):
    b = native_boss
    nested = decision == 'counter-counter'
    declines = decision == 'decline'
    await prepare(db_session, b, nested=nested, observer=True)
    endpoint, command, opened, at = await open_attack(client, db_session, b)
    assert opened.get('pending_counterspell') and opened.get('pending_defense')
    assert not opened.get('reaction_prompt')
    assert_attack(opened, 12, 15, True)
    assert b.rolls[at:] == [(20, 12)]
    assert enemy(b, WIZARD)['hp_current'] == 100
    assert enemy(b, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert 'shield_spell' not in enemy(b, WIZARD)['conditions']
    assert get_turn_state(b.combat, WIZARD)['reaction_used']
    window, = windows(b.session).values()
    assert window.caster_id == WIZARD and window.stack[0].spell_level == 2

    host = await get(client, b, 'non-controller-board', b.host)
    assert not host['turn_states'].get(b.rescuer.id, {}).get('pending_spell_reaction')
    guest = await get(client, b, 'authorized-counter-board', b.guest)
    prompt = guest['turn_states'][b.rescuer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == WIZARD
    assert [option['spell_slot_level'] for option in prompt['options'] if option['type'] == 'counterspell'] == [3]
    selected = counter_choice(b.rescuer, b.combat, prompt, 'decline' if declines else 'counterspell',
        **({} if declines else {'spell_slot_level': 3}))

    waiting = await state(db_session, b)
    await post(client, b, 'wrong-controller', '/reaction', b.host, selected, status=403)
    await post(client, b, 'wrong-target', '/reaction', b.guest, {**selected, 'target_id': b.source_id}, status=409)
    assert await post(client, b, 'original-waiting-replay', endpoint, b.host, command) == opened
    assert await state(db_session, b) == waiting

    result = await post(client, b, 'authorized-counterspell-choice', '/reaction', b.guest, selected)
    settled = await state(db_session, b)
    terminal = await post(client, b, 'original-terminal-replay', endpoint, b.host, command)
    assert not any(terminal.get(key) or result.get(key) for key in WAITING)
    assert not windows(b.session)
    assert_paid_action(b)

    blocked = declines or nested
    assert_attack(terminal, 12, 20 if blocked else 15, not blocked)
    assert terminal['total_damage'] == (0 if blocked else 4)
    effect = result['reaction_effect']
    assert (effect['type'], effect['caster_id'], effect['slot_level']) == ('shield', WIZARD, 2)
    assert effect['hit_blocked'] is blocked and effect['counterspelled'] is not blocked
    assert enemy(b, WIZARD)['hp_current'] == (100 if blocked else 96)
    assert enemy(b, WIZARD)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert ('shield_spell' in enemy(b, WIZARD)['conditions']) is blocked
    assert get_turn_state(b.combat, WIZARD)['reaction_used']
    assert b.rescuer.spell_slots == {'3rd': int(declines)}
    assert bool(get_turn_state(b.combat, b.rescuer.id).get('reaction_used')) is not declines
    if nested:
        assert enemy(b, BACKUP)['spell_slots'] == {'3rd': 0}
        assert get_turn_state(b.combat, BACKUP)['reaction_used']
    assert b.rolls[at:] == ([(20, 12)] if blocked else [(20, 12), (6, 4)])

    assert await post(client, b, 'original-terminal-exact', endpoint, b.host, command) == terminal
    assert await post(client, b, 'counterspell-choice-exact', '/reaction', b.guest, selected) == result
    assert await state(db_session, b) == settled
