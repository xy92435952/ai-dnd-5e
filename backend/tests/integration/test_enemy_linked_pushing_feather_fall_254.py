"""Hostile Feather Fall during a paid opportunity attack's linked weapon push."""
from copy import deepcopy

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.ready_weapon_shield_counterspell_service import opportunity_ai_origin
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_reactive_pushing_feather_fall_175 import (
    choice, exact, persisted, post, pushing_ledge, read_prompt, start_opportunity, target, upload_env,
)


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('pushing_ledge', ['opportunity_cast'], indirect=True)]
ORIGINAL_DICE = [(20, 17), (8, 3), (20, 2), (10, 5)]
FALL_DICE = [(6, 3), (6, 4)]


def _enemy(battle):
    return next(row for row in battle.session.game_state['enemies'] if row['id'] == battle.monster_id)


def _wizard(actor, spell):
    actor.char_class, actor.level = 'Wizard', 5
    actor.known_spells = actor.prepared_spells = [spell] if spell else []
    actor.spell_slots = {'3rd': 1} if spell == 'Counterspell' else {'1st': 1} if spell else {}
    actor.equipment = {'gear': ['Small Feather']} if spell == 'Feather Fall' else {}


async def _prepare(db, b, *, limit=None, observer=False, other_spell=None, hostile_helper=False):
    world = deepcopy(b.session.game_state)
    enemy, = world['enemies']
    slots = {'1st': int(limit not in {'empty', 'higher-slot'}), '2nd': int(limit != 'empty')}
    enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'],
        prepared_spells=[] if limit == 'unprepared' else ['Feather Fall'], spell_slots=slots,
        equipment={} if limit == 'no-material' else {'gear': ['Small Feather']})
    _wizard(b.rescuer, 'Counterspell' if observer else None)
    if other_spell:
        _wizard(b.ward, other_spell)
    if hostile_helper:
        guard = {'id': 'ledge-counter-254', 'name': 'Ledge counter guard', 'hp_current': 100,
            'char_class': 'Wizard', 'level': 5, 'equipment': {}, 'known_spells': ['Counterspell'],
            'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1}}
        world['enemies'].append(guard)
        b.combat.entity_positions = {**b.combat.entity_positions, guard['id']: {'x': 10, 'y': 4, 'z': 20}}
        order = {entry['character_id']: entry for entry in b.combat.turn_order}
        guard_turn = {'character_id': guard['id'], 'name': guard['name'], 'initiative': 3,
            'is_enemy': True, 'is_player': False}
        b.combat.turn_order = [order[b.hero.id], order[b.monster_id], order[b.rescuer.id],
            guard_turn, order[b.ward.id]]
    b.session.game_state = world
    await db.commit()
    return slots.copy()


async def _push(client, db, b, turn_intent, monkeypatch, *, spent=False):
    before = len(b.rolls)
    command, release, hit, plan = await start_opportunity(client, db, b, turn_intent, monkeypatch)
    assert hit['maneuver_stage'] == 'hit' and hit['attack_source'] == 'opportunity'
    assert hit['attack_result']['d20'] == 17 and hit['attack_result']['hit']
    if spent:
        await db.refresh(b.combat)
        b.combat.turn_states = {**b.combat.turn_states, b.monster_id: {
            **get_turn_state(b.combat, b.monster_id), 'reaction_used': True}}
        await db.commit()
    b.queues[20].append(2)
    b.queues[10].append(5)
    b.queues[6].extend([3, 4])
    push = choice(b, b.fighter, hit, 'pushing_attack', maneuver_distance_ft=15)
    first = await post(client, b, 'paid-linked-push', '/reaction', push)
    return command, release, hit, plan, push, first, before


async def _state(db, b, *, hp, height, slots, used, protected):
    snapshot = await persisted(db, b)
    assert (b.combat.entity_positions[b.monster_id], _enemy(b)['hp_current'], _enemy(b)['spell_slots']) == (
        {**b.drop, 'z': height}, hp, slots)
    assert ('prone' in target(b)[1]) == (height == 0)
    assert bool(get_turn_state(b.combat, b.monster_id).get('reaction_used')) is used
    assert bool(get_turn_state(b.combat, b.fighter.id).get('reaction_used'))
    assert b.fighter.class_resources['superiority_dice_remaining'] == 2
    assert is_falling_under_protection(b.session, b.combat, b.monster_id) is protected
    return snapshot


async def _terminal_chain(client, db, b, command, release, hit, plan, push, *, replay_ai=True):
    settled = await exact(client, b, db, 'paid-push', '/reaction', push)
    released = await exact(client, b, db, 'opportunity', '/reaction', release)
    for result in (settled, released):
        assert not result.get('pending_movement') and not result.get('pending_counterspell')
    attack, = settled['movement_result']['opportunity_attacks']
    assert attack['damage'] == 11 and attack['attack_result'] == hit['attack_result']
    assert attack['maneuver_damage']['total'] == 5
    effect = attack['maneuver_effect']
    assert effect['requested_distance_ft'] == 15 and effect['distance_ft'] == 5
    assert effect['path'] == [b.drop] and effect['blocked_by'] == 'interrupted'
    assert effect['save']['d20'] == 2 and not effect['save']['success']
    assert get_turn_state(b.combat, b.monster_id)['movement_used'] == 1
    before = list(b.rolls)
    terminal = await post(client, b, 'resume-original-ai-turn', '/ai-turn', command)
    assert not terminal['pending_movement'] and not terminal.get('pending_counterspell')
    if replay_ai:
        assert await exact(client, b, db, 'terminal-ai', '/ai-turn', command) == terminal
    assert plan.await_count == 1 and b.rolls == before
    return settled


@pytest.mark.parametrize('limit', [None, 'higher-slot', 'empty', 'spent-react', 'unprepared', 'no-material'],
    ids=['prepared', 'higher-slot', 'out-of-slots', 'spent-reaction', 'unprepared', 'missing-material'])
async def test_linked_enemy_fall_uses_only_its_lowest_legal_slot(client, db_session, pushing_ledge,
        combat_turn_intent, monkeypatch, limit):
    b = pushing_ledge
    slots = await _prepare(db_session, b, limit=limit)
    command, release, hit, plan, push, first, before = await _push(client, db_session, b,
        combat_turn_intent, monkeypatch, spent=limit == 'spent-react')
    protected = limit in {None, 'higher-slot'}
    if protected:
        slots['2nd' if limit else '1st'] -= 1
    await _state(db_session, b, hp=89 if protected else 82, height=20 if protected else 0, slots=slots,
        used=protected or limit == 'spent-react', protected=protected)
    settled = await _terminal_chain(client, db_session, b, command, release, hit, plan, push, replay_ai=protected)
    assert first == settled
    assert sorted(b.rolls[before:]) == sorted(ORIGINAL_DICE + ([] if protected else FALL_DICE))
    assert list(b.queues[6]) == ([3, 4] if protected else [])


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_linked_enemy_cast_leaves_weapon_and_original_ai_paid_during_other_operators_choice(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch, kind):
    b = pushing_ledge
    await _prepare(db_session, b, observer=True)
    command, release, hit, plan, push, first, before = await _push(client, db_session, b,
        combat_turn_intent, monkeypatch)
    assert first.get('pending_movement') and first.get('pending_counterspell'), first.get('target_state')
    assert first.get('reaction_prompt') is None
    opening = await _state(db_session, b, hp=89, height=20, slots={'1st': 0, '2nd': 1}, used=True, protected=False)
    assert b.rescuer.spell_slots == {'3rd': 1} and sorted(b.rolls[before:]) == sorted(ORIGINAL_DICE)
    assert await read_prompt(client, b, 'pending_spell_reaction', b.rescuer, b.host, 'uncontrolled') is None
    prompt = await read_prompt(client, b, 'pending_spell_reaction', b.rescuer, b.guest, 'visible-counterspell')
    assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] == '羽落术'
    assert 'linked_pushing_feather_fall_counterspell' not in prompt
    assert prompt['caster_id'] == b.monster_id
    assert any(option['type'] == 'counterspell' and option['target_id'] == b.monster_id
        for option in prompt['options'])
    countered = kind == 'counterspell'
    answer = counter_choice(b.rescuer, b.combat, prompt, kind, **({'spell_slot_level': 3} if countered else {}))
    for headers, payload, status in [(b.host, answer, 403), (b.guest, {**answer, 'target_id': b.hero.id}, 409)]:
        denied = await client.post(b.url + '/reaction', headers=headers, json=payload)
        assert denied.status_code == status, denied.text
    assert await exact(client, b, db_session, 'pending-paid-push', '/reaction', push) == first
    assert (await exact(client, b, db_session, 'pending-ai', '/ai-turn', command))['pending_movement']
    assert await persisted(db_session, b) == opening and sorted(b.rolls[before:]) == sorted(ORIGINAL_DICE)

    if countered:
        key = opportunity_ai_origin(b.combat, b.monster_id)['key']
        data = read_gameplay_state(b.session)
        saved = data.adjudication.combat_commands[key].fingerprint
        data.adjudication.combat_commands[key].fingerprint = 'f' * 64
        write_gameplay_state(b.session, data)
        await db_session.commit()
        denied = await client.post(b.url + '/reaction', headers=b.guest, json=answer)
        assert denied.status_code == 409, denied.text
        await persisted(db_session, b)
        assert b.rescuer.spell_slots == {'3rd': 1} and sorted(b.rolls[before:]) == sorted(ORIGINAL_DICE)
        data = read_gameplay_state(b.session)
        data.adjudication.combat_commands[key].fingerprint = saved
        write_gameplay_state(b.session, data)
        await db_session.commit()

    decided = await post(client, b, 'resolve-hostile-counter', '/reaction', answer, headers=b.guest)
    assert not decided.get('pending_movement') and not decided.get('pending_counterspell')
    assert decided.get('ai_turn_resumable')
    await _state(db_session, b, hp=82 if countered else 89, height=0 if countered else 20,
        slots={'1st': 0, '2nd': 1}, used=True, protected=not countered)
    assert b.rescuer.spell_slots == {'3rd': int(not countered)}
    assert await exact(client, b, db_session, 'selected-counterspell', '/reaction', answer, headers=b.guest) == decided
    await _terminal_chain(client, db_session, b, command, release, hit, plan, push)
    assert sorted(b.rolls[before:]) == sorted(ORIGINAL_DICE + (FALL_DICE if countered else []))


async def test_third_party_can_protect_original_linked_fall_after_hostile_cast_is_countered(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch):
    b = pushing_ledge
    await _prepare(db_session, b, observer=True, other_spell='Feather Fall')
    command, release, hit, plan, push, first, before = await _push(client, db_session, b,
        combat_turn_intent, monkeypatch)
    assert first.get('pending_counterspell')
    observed = await read_prompt(client, b, 'pending_spell_reaction', b.rescuer, b.guest, 'visible-hostile')
    counter = counter_choice(b.rescuer, b.combat, observed, 'counterspell', spell_slot_level=3)
    waiting = await post(client, b, 'counter-hostile', '/reaction', counter, headers=b.guest)
    assert waiting.get('pending_movement') and not waiting.get('pending_counterspell')
    fall = await read_prompt(client, b, 'pending_attack_reaction', b.ward, b.host, 'fellow-feather-fall')
    assert fall and fall['trigger'] == 'fall_damage' and fall['target_id'] == b.monster_id
    cast = choice(b, b.ward, fall, 'feather_fall')
    landed = await post(client, b, 'ally-protects-original-fall', '/reaction', cast)
    assert not landed.get('pending_movement') and not landed.get('pending_counterspell')
    await _state(db_session, b, hp=89, height=20, slots={'1st': 0, '2nd': 1}, used=True, protected=True)
    assert b.ward.spell_slots == {'1st': 0} and b.rescuer.spell_slots == {'3rd': 0}
    assert await exact(client, b, db_session, 'ally-feather-fall', '/reaction', cast) == landed
    old_counter = await exact(client, b, db_session, 'original-counter', '/reaction', counter, headers=b.guest)
    assert not old_counter.get('pending_movement') and not old_counter.get('pending_counterspell')
    await _terminal_chain(client, db_session, b, command, release, hit, plan, push)
    assert sorted(b.rolls[before:]) == sorted(ORIGINAL_DICE) and list(b.queues[6]) == [3, 4]


async def test_linked_hostile_cast_survives_another_enemys_counterspell(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch):
    b = pushing_ledge
    await _prepare(db_session, b, observer=True, other_spell='Counterspell', hostile_helper=True)
    command, release, hit, plan, push, first, before = await _push(client, db_session, b,
        combat_turn_intent, monkeypatch)
    assert first.get('pending_counterspell')
    lead = await read_prompt(client, b, 'pending_spell_reaction', b.rescuer, b.guest, 'visible-hostile')
    counter = counter_choice(b.rescuer, b.combat, lead, 'counterspell', spell_slot_level=3)
    continued = await post(client, b, 'counter-hostile', '/reaction', counter, headers=b.guest)
    assert continued.get('pending_movement') and continued.get('pending_counterspell')
    opposed = await read_prompt(client, b, 'pending_spell_reaction', b.ward, b.host, 'guard-counterspell')
    assert opposed['caster_id'] == 'ledge-counter-254' and opposed['spell_name'] == '反制法术'
    leave_guard = counter_choice(b.ward, b.combat, opposed, 'decline')
    await post(client, b, 'leave-guard-counter', '/reaction', leave_guard)
    resumed = await read_prompt(client, b, 'pending_spell_reaction', b.ward, b.host, 'enemy-feather-fall-still-live')
    assert resumed['caster_id'] == b.monster_id and resumed['spell_name'] == '羽落术'
    leave_fall = counter_choice(b.ward, b.combat, resumed, 'decline')
    settled = await post(client, b, 'leave-final-feather-fall', '/reaction', leave_fall)
    assert not settled.get('pending_movement') and not settled.get('pending_counterspell')
    await _state(db_session, b, hp=89, height=20, slots={'1st': 0, '2nd': 1}, used=True, protected=True)
    assert b.rescuer.spell_slots == {'3rd': 0} and b.ward.spell_slots == {'3rd': 1}
    assert next(row for row in b.session.game_state['enemies'] if row['id'] == 'ledge-counter-254')['spell_slots'] == {'3rd': 0}
    for headers, reply in ((b.guest, counter), (b.host, leave_guard), (b.host, leave_fall)):
        result = await exact(client, b, db_session, reply['reaction_type'], '/reaction', reply, headers=headers)
        assert not result.get('pending_movement') and not result.get('pending_counterspell')
    await _terminal_chain(client, db_session, b, command, release, hit, plan, push)
    assert sorted(b.rolls[before:]) == sorted(ORIGINAL_DICE) and list(b.queues[6]) == [3, 4]
