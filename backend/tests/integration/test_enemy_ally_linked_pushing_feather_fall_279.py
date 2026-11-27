"""Allied Feather Fall after a paid opportunity or Ready Pushing Attack."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_ai_move_continuation_service import ai_move_fall_receipt_key
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_linked_pushing_feather_fall_254 import (
    FALL_DICE, ORIGINAL_DICE, _enemy, _prepare, _push, _state, _terminal_chain,
)
from tests.integration.test_enemy_linked_ready_pushing_feather_fall_255 import _ready_push, _terminal
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_reactive_pushing_feather_fall_175 import (
    choice, exact, persisted, post, pushing_ledge, read_prompt, upload_env,  # noqa: F401
)


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('pushing_ledge', ['opportunity_cast'], indirect=True)]
ALLY = 'linked-push-enemy-ally-279'


async def install_rescuer(db, battle, *, slots, distance=0, material=True,
        prepared=True, reacted=False, before_target=False):
    world = deepcopy(battle.session.game_state)
    point = {**battle.drop, 'x': battle.drop['x'] + 2, 'z': battle.drop['z'] + distance}
    enemy, = world['enemies']
    world['enemies'].append({
        **enemy, 'id': ALLY, 'name': 'Ledge ally', 'conditions': [], 'condition_durations': {},
        'tactical_role': 'striker', 'spell_slots': slots.copy(),
        'prepared_spells': ['Feather Fall'] if prepared else ['Mage Armor'],
        'equipment': {'gear': ['Small Feather']} if material else {},
    })
    battle.session.game_state = world
    combat = battle.combat
    combat.entity_positions = {**combat.entity_positions, ALLY: point}
    order = list(combat.turn_order)
    turn = {'character_id': ALLY, 'name': 'Ledge ally', 'initiative': 1,
        'is_enemy': True, 'is_player': False}
    if before_target:
        order.insert(combat.current_turn_index, turn)
        combat.current_turn_index += 1
    else:
        order.append(turn)
    combat.turn_order = order
    combat.turn_states = {**combat.turn_states,
        ALLY: {**get_turn_state(combat, ALLY), 'reaction_used': reacted}}
    await db.commit()
    return point


def assert_rescuer(battle, point, slots, *, reacted):
    ally = next(row for row in battle.session.game_state['enemies'] if row['id'] == ALLY)
    assert battle.combat.entity_positions[ALLY] == point and ally['hp_current'] == 100
    assert ally['spell_slots'] == slots
    assert bool(get_turn_state(battle.combat, ALLY).get('reaction_used')) is reacted
    assert not is_falling_under_protection(battle.session, battle.combat, ALLY)


async def open_push(client, db, battle, combat_turn_intent, monkeypatch, source):
    if source == 'ready':
        return await _ready_push(client, db, battle, combat_turn_intent, monkeypatch)
    ai, release, hit, plan, push, opening, before = await _push(
        client, db, battle, combat_turn_intent, monkeypatch)
    return SimpleNamespace(ai=ai, release=release, hit=hit, plan=plan, push=push,
        opening=opening, before=before)


async def verify_terminal(client, db, battle, route, source, *, replay_ai=True):
    if source == 'ready':
        return await _terminal(client, db, battle, route, replay_ai=replay_ai)
    return await _terminal_chain(client, db, battle, route.ai, route.release,
        route.hit, route.plan, route.push, replay_ai=replay_ai)


@pytest.mark.parametrize('source', ['opportunity', 'ready'])
@pytest.mark.parametrize('eligibility', ['lowest', 'second-at-60', 'empty', '65-feet',
    'spent', 'missing-material', 'unprepared', 'self-first'])
async def test_linked_ally_admission_and_original_paid_attack(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch, source, eligibility):
    battle = pushing_ledge
    self_cast = eligibility == 'self-first'
    await _prepare(db_session, battle, limit=None if self_cast else 'empty')
    slots = {'1st': int(eligibility not in {'empty', 'second-at-60'}), '2nd': 1}
    if eligibility == 'empty':
        slots['2nd'] = 0
    distance = {'second-at-60': 60, '65-feet': 65}.get(eligibility, 0)
    point = await install_rescuer(db_session, battle, slots=slots, distance=distance,
        material=eligibility != 'missing-material', prepared=eligibility != 'unprepared',
        reacted=eligibility == 'spent', before_target=self_cast)

    route = await open_push(client, db_session, battle, combat_turn_intent, monkeypatch, source)
    await persisted(db_session, battle)
    assert not route.opening.get('pending_counterspell') and not route.opening.get('pending_movement')
    ally_cast = eligibility in {'lowest', 'second-at-60'}
    protected = self_cast or ally_cast
    measured = (battle.combat.entity_positions[battle.monster_id], _enemy(battle)['hp_current'])
    expected = ({**battle.drop, 'z': 20 if protected else 0}, 89 if protected else 82)
    assert measured == expected, ('Admitted hostile ally did not rescue the linked push',
        source, eligibility, measured, battle.rolls[route.before:])
    await _state(db_session, battle, hp=expected[1], height=expected[0]['z'],
        slots={'1st': 0, '2nd': int(self_cast)}, used=self_cast, protected=protected)
    if ally_cast:
        slots['2nd' if eligibility == 'second-at-60' else '1st'] -= 1
    assert_rescuer(battle, point, slots, reacted=ally_cast or eligibility == 'spent')
    assert not windows(battle.session)
    terminal = await verify_terminal(client, db_session, battle, route, source, replay_ai=protected)
    assert terminal == route.opening
    assert sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE + ([] if protected else FALL_DICE))
    assert list(battle.queues[6]) == ([3, 4] if protected else [])


@pytest.mark.parametrize('source', ['opportunity', 'ready'])
@pytest.mark.parametrize('decision', ['decline', 'counterspell', 'counter-then-party-fall'])
async def test_linked_counter_uses_actual_ally_and_retains_original_receipts(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch, source, decision):
    battle = pushing_ledge
    party_fall = decision == 'counter-then-party-fall'
    await _prepare(db_session, battle, limit='empty', observer=True,
        other_spell='Feather Fall' if party_fall else None)
    point = await install_rescuer(db_session, battle, slots={'1st': 1, '2nd': 1})

    route = await open_push(client, db_session, battle, combat_turn_intent, monkeypatch, source)
    await persisted(db_session, battle)
    assert route.opening.get('pending_movement') and route.opening.get('pending_counterspell'), (
        'Distinct ally did not open linked push Feather Fall', source,
        battle.combat.entity_positions[battle.monster_id], _enemy(battle)['hp_current'],
        battle.rolls[route.before:])
    assert route.opening.get('reaction_prompt') is None
    waiting = await _state(db_session, battle, hp=89, height=20,
        slots={'1st': 0, '2nd': 0}, used=False, protected=False)
    assert_rescuer(battle, point, {'1st': 0, '2nd': 1}, reacted=True)
    assert sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE)
    window, = windows(battle.session).values()
    assert window.caster_id == ALLY
    assert window.pending_snapshot['target_id'] == battle.monster_id
    assert battle.rescuer.spell_slots == {'3rd': 1}
    assert await read_prompt(client, battle, 'pending_spell_reaction', battle.rescuer,
        battle.host, 'host-cannot-see-counter') is None
    prompt = await read_prompt(client, battle, 'pending_spell_reaction', battle.rescuer,
        battle.guest, 'counter-targets-actual-ally')
    assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] == '羽落术'
    assert prompt['caster_id'] == ALLY
    assert any(option['type'] == 'counterspell' and option['target_id'] == ALLY
        for option in prompt['options'])
    casts = decision != 'decline'
    answer = counter_choice(battle.rescuer, battle.combat, prompt, 'counterspell' if casts else 'decline',
        **({'spell_slot_level': 3} if casts else {}))
    unauthorized = await client.post(battle.url + '/reaction', headers=battle.host, json=answer)
    assert unauthorized.status_code == 403, unauthorized.text
    wrong_target = await client.post(battle.url + '/reaction', headers=battle.guest,
        json={**answer, 'target_id': battle.monster_id})
    assert wrong_target.status_code == 409, wrong_target.text
    assert await exact(client, battle, db_session, 'waiting-push', '/reaction', route.push) == route.opening
    assert (await exact(client, battle, db_session, 'waiting-weapon', '/reaction', route.release))['pending_movement']
    assert (await exact(client, battle, db_session, 'waiting-ai', '/ai-turn', route.ai))['pending_movement']
    if source == 'ready':
        assert await exact(client, battle, db_session, 'ready-declaration', '/ready-action', route.ready) == route.declared
    assert await persisted(db_session, battle) == waiting

    if decision == 'counterspell':
        key = ai_move_fall_receipt_key(battle.combat.id, route.ai['expected_turn_token'])
        state = read_gameplay_state(battle.session)
        current = state.adjudication.combat_commands[key]
        fingerprint = current.fingerprint
        current.fingerprint = '0' * 64
        write_gameplay_state(battle.session, state)
        await db_session.commit()
        stale = await persisted(db_session, battle)
        for headers, command in ((battle.host, route.push), (battle.guest, answer)):
            denied = await client.post(battle.url + '/reaction', headers=headers, json=command)
            assert denied.status_code == 409, denied.text
        assert await persisted(db_session, battle) == stale
        assert sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE)
        assert battle.rescuer.spell_slots == {'3rd': 1}
        assert_rescuer(battle, point, {'1st': 0, '2nd': 1}, reacted=True)
        state = read_gameplay_state(battle.session)
        state.adjudication.combat_commands[key].fingerprint = fingerprint
        write_gameplay_state(battle.session, state)
        await db_session.commit()
        assert await persisted(db_session, battle) == waiting

    decided = await post(client, battle, 'resolve-actual-ally', '/reaction', answer, headers=battle.guest)
    effect = decided['reaction_effect']
    assert effect['caster_id'] == ALLY and effect['target_ids'] == [battle.monster_id]
    assert effect['outcome'] == ('countered' if casts else 'resolved')
    assert 'Ledge ally' in decided['narration']
    if party_fall:
        assert decided.get('pending_movement') and not decided.get('pending_counterspell')
        fall = await read_prompt(client, battle, 'pending_attack_reaction', battle.ward, battle.host,
            'party-rescues-original-target')
        assert fall['trigger'] == 'fall_damage' and fall['target_id'] == battle.monster_id
        rescue = choice(battle, battle.ward, fall, 'feather_fall')
        protected = await post(client, battle, 'party-feather-fall', '/reaction', rescue)
        assert not protected['pending_movement']
        await persisted(db_session, battle)
        assert battle.ward.spell_slots == {'1st': 0}
        assert await exact(client, battle, db_session, 'party-rescue-replay', '/reaction', rescue) == protected
    else:
        assert decided.get('ai_turn_resumable')
        assert await exact(client, battle, db_session, 'counter-replay', '/reaction',
            answer, headers=battle.guest) == decided
    old_counter = await exact(client, battle, db_session, 'settled-counter', '/reaction',
        answer, headers=battle.guest)
    assert not old_counter.get('pending_movement') and not old_counter.get('pending_counterspell')
    lands = casts and not party_fall
    await _state(db_session, battle, hp=82 if lands else 89, height=0 if lands else 20,
        slots={'1st': 0, '2nd': 0}, used=False, protected=not lands)
    assert_rescuer(battle, point, {'1st': 0, '2nd': 1}, reacted=True)
    assert battle.rescuer.spell_slots == {'3rd': int(not casts)}
    assert not windows(battle.session)
    await verify_terminal(client, db_session, battle, route, source)
    assert sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE + (FALL_DICE if lands else []))
