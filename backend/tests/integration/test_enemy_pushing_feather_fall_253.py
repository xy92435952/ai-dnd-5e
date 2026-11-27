"""Native enemy Feather Fall during the original paid Pushing Attack."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_active_aftermath_service import FRAME
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_feather_fall_171 import authored_push_drop, persisted, public_only, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native


pytestmark = pytest.mark.integration
LEDGE = {'x': 5, 'y': 7, 'z': 20}
ORIGINAL_DICE = [(20, 19), (20, 1), (10, 3), (6, 2), (6, 3)]


def _enemy(session, identity):
    return next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == identity)


async def _prepare(db, fixture, *, limit=None, counter=False, helper_spell=None, enemy_help=False):
    _, session, combat, hero, ward, _, _, _, _, helper = fixture
    world = deepcopy(session.game_state)
    enemy, = world['enemies']
    slots = {'1st': int(limit not in {'exhausted', 'higher-slot'}), '2nd': int(limit != 'exhausted')}
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'],
        prepared_spells=[] if limit == 'unprepared' else ['Feather Fall'], spell_slots=slots,
        equipment={} if limit == 'missing-material' else {'gear': ['Small Feather']})
    identity = enemy['id']
    ward.level = 5
    ward.known_spells = ward.prepared_spells = ['Counterspell'] if counter else []
    ward.spell_slots = {'3rd': 1} if counter else {}
    combat.entity_positions = {**combat.entity_positions, identity: {'x': 5, 'y': 6, 'z': 20},
        ward.id: {'x': 9, 'y': 3, 'z': 20}}
    if helper_spell:
        helper.known_spells = helper.prepared_spells = [helper_spell]
        helper.spell_slots = {'1st' if helper_spell == 'Feather Fall' else '3rd': 1}
        helper.equipment = {'gear': ['Small Feather']} if helper_spell == 'Feather Fall' else {}
    if enemy_help:
        guard = {'id': 'enemy-counter-guard-253', 'name': 'Counter guard', 'hp_current': 100,
            'char_class': 'Wizard', 'level': 5, 'equipment': {}, 'known_spells': ['Counterspell'],
            'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1}}
        world['enemies'].append(guard)
        combat.entity_positions = {**combat.entity_positions, guard['id']: {'x': 8, 'y': 6, 'z': 20}}
        order = {row['character_id']: row for row in combat.turn_order}
        row = {'character_id': guard['id'], 'name': guard['name'],
            'initiative': 15, 'is_enemy': True, 'is_player': False}
        combat.turn_order = [order[hero.id], order[ward.id], row, order[helper.id], order[identity]]
    session.game_state = world
    combat.turn_states = {**combat.turn_states, identity: {
        **get_turn_state(combat, identity), 'reaction_used': limit == 'spent-reaction'}}
    await db.commit()
    return identity, slots.copy()


async def _push(client, fixture, identity, *, distance=5):
    _, session, combat, hero, _, host, _, _, _, _ = fixture
    url = f'/game/combat/{session.id}'
    attack = await native(client, url, '/attack-roll', host, {'entity_id': hero.id, 'target_id': identity,
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert attack['hit'] and attack['pending_maneuver']
    maneuver = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': identity, 'maneuver_distance_ft': distance,
        'pending_reaction_id': attack['reaction_prompt']['pending_reaction_id']}
    selected = await native(client, url, '/reaction', host, maneuver)
    assert not selected.get('pending_save')
    damage = {'pending_attack_id': attack['pending_attack_id']}
    resolved = await native(client, url, '/damage-roll', host, damage)
    assert resolved['total_damage'] == 11
    return url, damage, resolved


async def _assert_push(db, fixture, identity, *, position, hp, slots, reaction_used, pending=False,
        protected=False):
    _, session, combat, hero, ward, _, _, _, _, _ = fixture
    snapshot = await persisted(db, session, combat, hero, ward)
    enemy = _enemy(session, identity)
    assert (combat.entity_positions[identity], enemy['hp_current'], enemy['spell_slots']) == (position, hp, slots)
    assert ('prone' in enemy.get('conditions', [])) is (hp == 82)
    state = get_turn_state(combat, identity)
    assert bool(state.get('reaction_used')) is reaction_used and state.get('movement_used', 0) == 0
    attacker = get_turn_state(combat, hero.id)
    assert attacker['attacks_made'] == 1 and hero.class_resources['superiority_dice_remaining'] == 2
    assert bool(attacker.get(FRAME)) is pending
    assert is_falling_under_protection(session, combat, identity) is protected
    return snapshot


def _assert_damage(first, later):
    assert later['total_damage'] == first['total_damage'] == 11
    assert later['damage_roll'] == first['damage_roll']
    assert later['maneuver_effect']['path'] == first['maneuver_effect']['path'] == [LEDGE]


@pytest.mark.parametrize('authored_push_drop', ['feather_fall'], indirect=True)
@pytest.mark.parametrize('limit', [None, 'higher-slot', 'exhausted', 'spent-reaction', 'unprepared', 'missing-material'],
    ids=['prepared', 'higher-slot', 'out-of-slots', 'spent-reaction', 'unprepared', 'missing-material'])
async def test_enemy_weapon_push_fall_pays_only_the_lowest_legal_slot(client, db_session, authored_push_drop, limit):
    fixture = authored_push_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, _ = fixture
    identity, slots = await _prepare(db_session, fixture, limit=limit)
    initial_dice = list(rolls)
    queues[6].extend([3, 4])
    requested = 15 if limit is None else 5
    url, damage, result = await _push(client, fixture, identity, distance=requested)
    protected = limit in {None, 'higher-slot'}
    if protected:
        slots['2nd' if limit == 'higher-slot' else '1st'] -= 1
    position, hp = {**LEDGE, 'z': 20 if protected else 0}, (89 if protected else 82)
    settled = await _assert_push(db_session, fixture, identity, position=position, hp=hp,
        slots=slots, reaction_used=protected or limit == 'spent-reaction', protected=protected)
    assert not result.get('pending_pushing') and not result.get('pending_counterspell')
    assert result['target_new_hp'] == hp and result['target_state']['position'] == position
    assert result['maneuver_effect']['distance_ft'] == 5 and result['maneuver_effect']['path'] == [LEDGE]
    assert result['maneuver_effect']['requested_distance_ft'] == requested
    if requested == 15:
        assert result['maneuver_effect']['blocked_by'] == 'interrupted'
    public_only(result)
    assert await native(client, url, '/damage-roll', host, damage) == result
    await native(client, url, '/damage-roll', guest, damage, status=403)
    assert await persisted(db_session, session, combat, hero, ward) == settled
    assert sorted(rolls[len(initial_dice):]) == sorted(ORIGINAL_DICE + ([] if protected else ACTUAL_FALL_DICE))
    assert list(queues[6]) == ([3, 4] if protected else [])


@pytest.mark.parametrize('authored_push_drop', ['feather_fall'], indirect=True)
@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_enemy_weapon_push_retains_damage_before_another_operators_counterspell(
        client, db_session, authored_push_drop, answer):
    fixture = authored_push_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, _ = fixture
    identity, _ = await _prepare(db_session, fixture, counter=True)
    initial_dice = list(rolls)
    queues[6].extend([3, 4])
    url, damage, initial = await _push(client, fixture, identity)
    assert initial.get('pending_pushing') and initial.get('pending_counterspell'), (
        'Already-paid weapon damage should pause the target at the ledge for Counterspell.', initial['target_state'])
    assert initial['target_new_hp'] == 89 and not initial.get('reaction_prompt')
    opening = await _assert_push(db_session, fixture, identity, position=LEDGE, hp=89,
        slots={'1st': 0, '2nd': 1}, reaction_used=True, pending=True)
    paid_dice = list(rolls)
    assert sorted(paid_dice[len(initial_dice):]) == sorted(ORIGINAL_DICE) and ward.spell_slots == {'3rd': 1}
    assert not (await native(client, url, '', host))['turn_states'].get(ward.id, {}).get('pending_spell_reaction')
    guest_read = await native(client, url, '', guest)
    prompt = guest_read['turn_states'][ward.id]['pending_spell_reaction']
    assert prompt['pushing_feather_fall_counterspell'] and prompt['caster_id'] == identity
    assert prompt['spell_name'] == '羽落术' and prompt['pending_attack_id'] == damage['pending_attack_id']
    for payload in (initial, guest_read):
        public_only(payload)
    countered = answer == 'counterspell'
    selected = choice(ward, combat, prompt, answer, **({'spell_slot_level': 3} if countered else {}))
    await native(client, url, '/reaction', host, selected, status=403)
    await native(client, url, '/reaction', guest, {**selected, 'target_id': hero.id}, status=409)
    assert await native(client, url, '/damage-roll', host, damage) == initial
    await native(client, url, '/damage-roll', guest, damage, status=403)
    assert await persisted(db_session, session, combat, hero, ward) == opening and rolls == paid_dice

    if countered:
        key = f"damage:{damage['pending_attack_id']}"
        gameplay = read_gameplay_state(session)
        original = gameplay.adjudication.combat_commands[key].fingerprint
        gameplay.adjudication.combat_commands[key].fingerprint = 'f' * 64
        write_gameplay_state(session, gameplay)
        await db_session.commit()
        await native(client, url, '/reaction', guest, selected, status=409)
        for obj in (session, combat, ward):
            await db_session.refresh(obj)
        assert _enemy(session, identity)['hp_current'] == 89 and combat.entity_positions[identity] == LEDGE
        assert ward.spell_slots == {'3rd': 1} and rolls == paid_dice
        gameplay = read_gameplay_state(session)
        gameplay.adjudication.combat_commands[key].fingerprint = original
        write_gameplay_state(session, gameplay)
        await db_session.commit()

    decided = await native(client, url, '/reaction', guest, selected)
    final = await native(client, url, '/damage-roll', host, damage)
    position, hp = {**LEDGE, 'z': 0 if countered else 20}, (82 if countered else 89)
    terminal = await _assert_push(db_session, fixture, identity, position=position, hp=hp,
        slots={'1st': 0, '2nd': 1}, reaction_used=True, protected=not countered)
    _assert_damage(initial, final)
    assert final['target_new_hp'] == hp and ward.spell_slots == {'3rd': int(not countered)}
    for payload in (final, decided):
        assert not payload.get('pending_pushing') and not payload.get('pending_counterspell')
        public_only(payload)
    assert await native(client, url, '/reaction', guest, selected) == decided
    assert await native(client, url, '/damage-roll', host, damage) == final
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == paid_dice + (ACTUAL_FALL_DICE if countered else [])


@pytest.mark.parametrize('authored_push_drop', ['counter_counter'], indirect=True)
async def test_enemy_weapon_push_can_be_protected_by_a_third_party_after_counterspell(
        client, db_session, authored_push_drop):
    fixture = authored_push_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, helper = fixture
    identity, _ = await _prepare(db_session, fixture, counter=True, helper_spell='Feather Fall')
    initial_dice = list(rolls)
    queues[6].extend([3, 4])
    url, damage, initial = await _push(client, fixture, identity)
    assert initial.get('pending_counterspell')
    prompt = (await native(client, url, '', guest))['turn_states'][ward.id]['pending_spell_reaction']
    counter = choice(ward, combat, prompt, 'counterspell', spell_slot_level=3)
    countered = await native(client, url, '/reaction', guest, counter)
    assert countered.get('pending_pushing') and not countered.get('pending_counterspell')
    assert await native(client, url, '/reaction', guest, counter) == countered
    fall = (await native(client, url, '', host))['turn_states'][helper.id]['pending_attack_reaction']
    assert fall['trigger'] == 'fall_damage' and fall['target_id'] == identity
    rescue = {'character_id': helper.id, 'combat_id': combat.id, 'target_id': identity,
        'pending_reaction_id': fall['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    resolved = await native(client, url, '/reaction', host, rescue)
    final = await native(client, url, '/damage-roll', host, damage)
    terminal = await _assert_push(db_session, fixture, identity, position=LEDGE, hp=89,
        slots={'1st': 0, '2nd': 1}, reaction_used=True, protected=True)
    await db_session.refresh(helper)
    assert ward.spell_slots == {'3rd': 0} and helper.spell_slots == {'1st': 0}
    assert not resolved.get('pending_pushing')
    _assert_damage(initial, final)
    assert await native(client, url, '/damage-roll', host, damage) == final
    assert await native(client, url, '/reaction', host, rescue) == resolved
    completed = await native(client, url, '/reaction', guest, counter)
    assert not completed.get('pending_pushing') and not completed.get('pending_counterspell')
    assert await native(client, url, '/reaction', guest, counter) == completed
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert sorted(rolls[len(initial_dice):]) == sorted(ORIGINAL_DICE) and list(queues[6]) == [3, 4]


@pytest.mark.parametrize('authored_push_drop', ['counter_counter'], indirect=True)
async def test_enemy_weapon_push_can_be_protected_after_counterspell_from_another_enemy(
        client, db_session, authored_push_drop):
    fixture = authored_push_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, helper = fixture
    identity, _ = await _prepare(db_session, fixture, counter=True, helper_spell='Counterspell', enemy_help=True)
    initial_dice = list(rolls)
    queues[6].extend([3, 4])
    url, damage, initial = await _push(client, fixture, identity)
    assert initial.get('pending_pushing') and initial.get('pending_counterspell')
    prompt = (await native(client, url, '', guest))['turn_states'][ward.id]['pending_spell_reaction']
    player_counter = choice(ward, combat, prompt, 'counterspell', spell_slot_level=3)
    waiting = await native(client, url, '/reaction', guest, player_counter)
    assert waiting.get('pending_pushing') and waiting.get('pending_counterspell') and not waiting.get('reaction_prompt')
    assert await native(client, url, '/reaction', guest, player_counter) == waiting
    second = (await native(client, url, '', host))['turn_states'][helper.id]['pending_spell_reaction']
    assert second['caster_id'] == 'enemy-counter-guard-253' and second['spell_name'] == '反制法术'
    decline_counter = choice(helper, combat, second, 'decline')
    await native(client, url, '/reaction', guest, decline_counter, status=403)
    reopened = await native(client, url, '/reaction', host, decline_counter)
    assert reopened.get('pending_pushing') and reopened.get('pending_counterspell')
    third = (await native(client, url, '', host))['turn_states'][helper.id]['pending_spell_reaction']
    assert third['caster_id'] == identity and third['spell_name'] == '羽落术'
    decline_fall = choice(helper, combat, third, 'decline')
    settled = await native(client, url, '/reaction', host, decline_fall)
    terminal = await _assert_push(db_session, fixture, identity, position=LEDGE, hp=89,
        slots={'1st': 0, '2nd': 1}, reaction_used=True, protected=True)
    assert not settled.get('pending_pushing') and not settled.get('pending_counterspell')
    for headers, request in ((guest, player_counter), (host, decline_counter), (host, decline_fall)):
        completed = await native(client, url, '/reaction', headers, request)
        assert not completed.get('pending_pushing') and not completed.get('pending_counterspell')
        assert await native(client, url, '/reaction', headers, request) == completed
    final = await native(client, url, '/damage-roll', host, damage)
    _assert_damage(initial, final)
    assert await native(client, url, '/damage-roll', host, damage) == final
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    await db_session.refresh(helper)
    assert ward.spell_slots == {'3rd': 0} and helper.spell_slots == {'3rd': 1}
    assert _enemy(session, 'enemy-counter-guard-253')['spell_slots'] == {'3rd': 0}
    assert sorted(rolls[len(initial_dice):]) == sorted(ORIGINAL_DICE) and list(queues[6]) == [3, 4]
