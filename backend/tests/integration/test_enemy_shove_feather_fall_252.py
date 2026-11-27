"""Native authored Shove checks for an enemy's own Feather Fall."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_feather_fall_171 import persisted
from tests.integration.test_shove_feather_fall_172 import authored_shove_drop, public_only, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native


pytestmark = pytest.mark.integration
LEDGE = {'x': 5, 'y': 7, 'z': 20}
SHOVE = '/grapple-shove'


def _enemy(session, identity):
    return next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == identity)


async def _prepare(db, fixture, *, limit=None, counter=False):
    _, session, combat, _, ward, _, _, _, _, _, _ = fixture
    world = deepcopy(session.game_state)
    enemy, = world['enemies']
    slots = {'1st': int(limit not in {'exhausted', 'higher-slot'}), '2nd': int(limit != 'exhausted')}
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'],
        prepared_spells=[] if limit == 'unprepared' else ['Feather Fall'], spell_slots=slots,
        equipment={} if limit == 'missing-material' else {'gear': ['Small Feather']})
    if counter:
        ward.level = 5
        ward.known_spells = ward.prepared_spells = ['Counterspell']
        ward.spell_slots = {'3rd': 1}
    identity = enemy['id']
    session.game_state = world
    combat.entity_positions = {**combat.entity_positions, identity: {'x': 5, 'y': 6, 'z': 20},
        ward.id: {'x': 9, 'y': 3, 'z': 20}}
    combat.turn_states = {**combat.turn_states, identity: {
        **get_turn_state(combat, identity), 'reaction_used': limit == 'spent-reaction'}}
    await db.commit()
    return identity, slots.copy()


def _command(combat, target):
    return {'action_type': 'shove', 'shove_type': 'push', 'target_id': target, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}


async def _assert_shove(db, fixture, identity, *, protected, slots, reaction_used, pending=False):
    _, session, combat, hero, ward, _, _, _, _, _, _ = fixture
    snapshot = await persisted(db, session, combat, hero, ward)
    enemy = _enemy(session, identity)
    assert combat.entity_positions[identity] == {**LEDGE, 'z': 20 if protected else 0}, (
        combat.entity_positions[identity], enemy['hp_current'], enemy['spell_slots'])
    assert enemy['hp_current'] == (100 if protected else 93)
    assert ('prone' in enemy.get('conditions', [])) is (not protected)
    assert enemy['spell_slots'] == slots
    state = get_turn_state(combat, identity)
    assert state.get('movement_used', 0) == 0
    assert bool(state.get('reaction_used')) is reaction_used
    hero_state = get_turn_state(combat, hero.id)
    assert hero_state['attacks_made'] == 1 and not hero_state['action_used']
    assert hero.class_resources['superiority_dice_remaining'] == 3
    assert bool(hero_state.get('pending_shove_fall')) is pending
    assert bool(read_gameplay_state(session).adjudication.instant_counter_windows) is pending
    assert is_falling_under_protection(session, combat, identity) is (protected and not pending)
    return snapshot


def _same_contest(first, later):
    assert later['success'] and later['action'] == 'shove'
    assert (first['attacker_roll'], first['target_roll']) == (later['attacker_roll'], later['target_roll'])


@pytest.mark.parametrize('authored_shove_drop', ['no_caster'], indirect=True)
@pytest.mark.parametrize('limit', [None, 'higher-slot', 'exhausted', 'spent-reaction', 'unprepared', 'missing-material'],
    ids=['prepared', 'higher-slot', 'out-of-slots', 'spent-reaction', 'unprepared', 'missing-material'])
async def test_enemy_shove_fall_requires_a_legal_reaction_and_uses_lowest_slot(
        client, db_session, authored_shove_drop, limit):
    fixture = authored_shove_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, contest, _ = fixture
    identity, slots = await _prepare(db_session, fixture, limit=limit)
    url, command = f'/game/combat/{session.id}', _command(combat, identity)
    before = list(rolls)
    response = await native(client, url, SHOVE, host, command)
    protected = limit in {None, 'higher-slot'}
    if protected:
        slots['2nd' if limit == 'higher-slot' else '1st'] -= 1
    terminal = await _assert_shove(db_session, fixture, identity, protected=protected,
        slots=slots, reaction_used=protected or limit == 'spent-reaction')
    assert response['success'] and response['action'] == 'shove'
    assert response['target_state']['hp_current'] == (100 if protected else 93)
    point = {**LEDGE, 'z': 20 if protected else 0}
    assert response['target_state']['position'] == response['entity_positions'][identity] == point
    assert not response.get('pending_damage') and not response.get('pending_counterspell')
    assert not response.get('reaction_prompt')
    public_only(response)
    assert await native(client, url, SHOVE, host, command) == response
    await native(client, url, SHOVE, guest, command, status=403)
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == before + [(20, value) for value in contest] + ([] if protected else ACTUAL_FALL_DICE)
    assert list(queues[6]) == ([3, 4] if protected else [])


@pytest.mark.parametrize('authored_shove_drop', ['no_caster'], indirect=True)
@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_enemy_shove_fall_preserves_cross_operator_counterspell_and_original_shove(
        client, db_session, authored_shove_drop, answer):
    fixture = authored_shove_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, contest, _ = fixture
    identity, _ = await _prepare(db_session, fixture, counter=True)
    url, command = f'/game/combat/{session.id}', _command(combat, identity)
    original_dice = list(rolls) + [(20, value) for value in contest]
    countered = answer == 'counterspell'

    initial = await native(client, url, SHOVE, host, command)
    assert initial['pending_movement'] and initial['pending_damage'] and initial['pending_counterspell']
    assert initial['entity_positions'][identity] == LEDGE and not initial.get('reaction_prompt')
    opening = await _assert_shove(db_session, fixture, identity, protected=True,
        slots={'1st': 0, '2nd': 1}, reaction_used=True, pending=True)
    assert ward.spell_slots == {'3rd': 1} and rolls == original_dice
    assert not (await native(client, url, '', host))['turn_states'].get(ward.id, {}).get('pending_spell_reaction')
    refreshing = await native(client, url, '', guest)
    prompt = refreshing['turn_states'][ward.id]['pending_spell_reaction']
    assert prompt['caster_id'] == identity and prompt['spell_name'] == '羽落术'
    assert prompt['shove_feather_fall_counterspell']
    for item in (initial, refreshing):
        public_only(item)
    selected = choice(ward, combat, prompt, answer, **({'spell_slot_level': 3} if countered else {}))
    await native(client, url, '/reaction', host, selected, status=403)
    await native(client, url, '/reaction', guest, {**selected, 'target_id': hero.id}, status=409)
    await native(client, url, SHOVE, host, {**command, 'request_id': str(uuid4())}, status=409)
    assert await native(client, url, SHOVE, host, command) == initial
    assert await persisted(db_session, session, combat, hero, ward) == opening and rolls == original_dice

    if countered:
        key = f"turn-command:{combat.id}:{command['request_id']}"
        gameplay = read_gameplay_state(session)
        original = gameplay.adjudication.combat_commands[key].fingerprint
        gameplay.adjudication.combat_commands[key].fingerprint = 'f' * 64
        write_gameplay_state(session, gameplay)
        await db_session.commit()
        await native(client, url, '/reaction', guest, selected, status=409)
        for obj in (session, combat, ward):
            await db_session.refresh(obj)
        assert _enemy(session, identity)['hp_current'] == 100 and combat.entity_positions[identity] == LEDGE
        assert ward.spell_slots == {'3rd': 1} and rolls == original_dice
        gameplay = read_gameplay_state(session)
        gameplay.adjudication.combat_commands[key].fingerprint = original
        write_gameplay_state(session, gameplay)
        await db_session.commit()

    decided = await native(client, url, '/reaction', guest, selected)
    final = await native(client, url, SHOVE, host, command)
    _same_contest(initial, final)
    terminal = await _assert_shove(db_session, fixture, identity, protected=not countered,
        slots={'1st': 0, '2nd': 1}, reaction_used=True)
    assert ward.spell_slots == {'3rd': int(not countered)}
    for item in (final, decided):
        assert not item.get('pending_movement') and not item.get('pending_counterspell')
        assert not item.get('pending_damage') and not item.get('reaction_prompt')
        assert item['entity_positions'][identity] == {**LEDGE, 'z': 0 if countered else 20}
        public_only(item)
    assert await native(client, url, '/reaction', guest, selected) == decided
    assert await native(client, url, SHOVE, host, command) == final
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == original_dice + (ACTUAL_FALL_DICE if countered else [])
    assert list(queues[6]) == ([] if countered else [3, 4])


@pytest.mark.parametrize('authored_shove_drop', ['third_party'], indirect=True)
async def test_enemy_shove_fall_allows_an_independent_rescue_after_counterspell(
        client, db_session, authored_shove_drop):
    fixture = authored_shove_drop
    _, session, combat, hero, ward, host, guest, _, rolls, contest, helper = fixture
    identity, _ = await _prepare(db_session, fixture, counter=True)
    url, command = f'/game/combat/{session.id}', _command(combat, identity)
    original_dice = list(rolls) + [(20, value) for value in contest]
    initial = await native(client, url, SHOVE, host, command)
    assert initial['pending_counterspell']

    prompt = (await native(client, url, '', guest))['turn_states'][ward.id]['pending_spell_reaction']
    counter = choice(ward, combat, prompt, 'counterspell', spell_slot_level=3)
    countered = await native(client, url, '/reaction', guest, counter)
    assert countered['pending_movement'] and countered['pending_damage'] and not countered['pending_counterspell']
    assert await native(client, url, '/reaction', guest, counter) == countered
    waiting = await native(client, url, SHOVE, host, command)
    _same_contest(initial, waiting)
    assert waiting['pending_movement'] and waiting['entity_positions'][identity] == LEDGE
    assert rolls == original_dice

    fall = (await native(client, url, '', host))['turn_states'][helper.id]['pending_attack_reaction']
    assert fall['trigger'] == 'fall_damage' and fall['target_id'] == identity
    assert fall['shove_fall_owner_id'] == hero.id
    rescue = {'character_id': helper.id, 'target_id': identity, 'combat_id': combat.id,
        'pending_reaction_id': fall['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    resolved = await native(client, url, '/reaction', host, rescue)
    final = await native(client, url, SHOVE, host, command)
    terminal = await _assert_shove(db_session, fixture, identity, protected=True,
        slots={'1st': 0, '2nd': 1}, reaction_used=True)
    await db_session.refresh(helper)
    assert ward.spell_slots == {'3rd': 0} and helper.spell_slots == {'1st': 0}
    assert not resolved.get('pending_movement') and resolved['entity_positions'][identity] == LEDGE
    _same_contest(initial, final)
    assert await native(client, url, SHOVE, host, command) == final
    assert await native(client, url, '/reaction', host, rescue) == resolved
    completed_counter = await native(client, url, '/reaction', guest, counter)
    assert not completed_counter.get('pending_movement') and not completed_counter.get('pending_counterspell')
    assert completed_counter['entity_positions'][identity] == LEDGE
    assert await native(client, url, '/reaction', guest, counter) == completed_counter
    assert await persisted(db_session, session, combat, hero, ward) == terminal and rolls == original_dice


@pytest.mark.parametrize('authored_shove_drop', ['counter_counter'], indirect=True)
async def test_enemy_shove_fall_survives_a_second_enemy_counterspell(client, db_session, authored_shove_drop):
    fixture = authored_shove_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, contest, helper = fixture
    identity, _ = await _prepare(db_session, fixture, counter=True)
    guard = {'id': 'ledge-counter-guard', 'name': 'Ledge counter guard', 'hp_current': 100,
        'char_class': 'Wizard', 'level': 5, 'equipment': {}, 'known_spells': ['Counterspell'],
        'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
    combat.entity_positions = {**combat.entity_positions, guard['id']: {'x': 8, 'y': 6, 'z': 20}}
    order = {row['character_id']: row for row in combat.turn_order}
    guard_row = {'character_id': guard['id'], 'name': guard['name'],
        'initiative': 15, 'is_enemy': True, 'is_player': False}
    combat.turn_order = [order[hero.id], order[ward.id], guard_row, order[helper.id], order[identity]]
    await db_session.commit()
    url, command = f'/game/combat/{session.id}', _command(combat, identity)
    original_dice = list(rolls) + [(20, value) for value in contest]
    queues[6].extend([3, 4])

    initial = await native(client, url, SHOVE, host, command)
    assert initial['pending_counterspell'] and initial['entity_positions'][identity] == LEDGE
    prompt = (await native(client, url, '', guest))['turn_states'][ward.id]['pending_spell_reaction']
    assert prompt['caster_id'] == identity and prompt['spell_name'] == '羽落术'
    player_counter = choice(ward, combat, prompt, 'counterspell', spell_slot_level=3)
    countered = await native(client, url, '/reaction', guest, player_counter)
    assert countered['pending_movement'] and countered['pending_counterspell']
    assert not countered.get('reaction_prompt')
    assert await native(client, url, '/reaction', guest, player_counter) == countered
    after_counter = await native(client, url, SHOVE, host, command)
    _same_contest(initial, after_counter)
    assert after_counter['pending_counterspell'] and rolls == original_dice
    await _assert_shove(db_session, fixture, identity, protected=True,
        slots={'1st': 0, '2nd': 1}, reaction_used=True, pending=True)
    assert _enemy(session, guard['id'])['spell_slots'] == {'3rd': 0} and ward.spell_slots == {'3rd': 0}

    second = (await native(client, url, '', host))['turn_states'][helper.id]['pending_spell_reaction']
    assert second['caster_id'] == guard['id'] and second['spell_name'] == '反制法术'
    decline_counter = choice(helper, combat, second, 'decline')
    await native(client, url, '/reaction', guest, decline_counter, status=403)
    reopened = await native(client, url, '/reaction', host, decline_counter)
    assert reopened['pending_movement'] and reopened['pending_counterspell']
    assert await native(client, url, '/reaction', host, decline_counter) == reopened
    third = (await native(client, url, '', host))['turn_states'][helper.id]['pending_spell_reaction']
    assert third['caster_id'] == identity and third['spell_name'] == '羽落术'
    decline_fall = choice(helper, combat, third, 'decline')
    protected = await native(client, url, '/reaction', host, decline_fall)
    assert not protected.get('pending_movement') and not protected.get('pending_counterspell')
    assert protected['entity_positions'][identity] == LEDGE
    terminal = await _assert_shove(db_session, fixture, identity, protected=True,
        slots={'1st': 0, '2nd': 1}, reaction_used=True)
    for headers, request in ((guest, player_counter), (host, decline_counter), (host, decline_fall)):
        response = await native(client, url, '/reaction', headers, request)
        assert not response.get('pending_movement') and not response.get('pending_counterspell')
        assert response['entity_positions'][identity] == LEDGE
        assert await native(client, url, '/reaction', headers, request) == response
    final = await native(client, url, SHOVE, host, command)
    _same_contest(initial, final)
    assert await native(client, url, SHOVE, host, command) == final
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    await db_session.refresh(helper)
    assert _enemy(session, guard['id'])['spell_slots'] == {'3rd': 0}
    assert helper.spell_slots == {'3rd': 1} and rolls == original_dice and list(queues[6]) == [3, 4]
