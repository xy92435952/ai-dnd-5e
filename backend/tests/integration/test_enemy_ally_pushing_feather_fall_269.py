"""Exercise an enemy ally's Feather Fall after a native paid AI weapon push."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_command_service import combat_receipt
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_ai_pushing_feather_fall_175 import GROUND, LEDGE, ai_ledge, upload_env  # noqa: F401
from tests.integration.test_enemy_ai_pushing_feather_fall_268 import (
    PAID_DICE, assert_ai_replay, assert_paid_push, enemy_of, prepare,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_feather_fall_171 import persisted
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('ai_ledge', ['no_caster'], indirect=True)]


async def add_enemy_rescuers(db, battle, *rescuers, observer=False, target_slots=(0, 0)):
    url, command, start_dice = await prepare(db, battle, slots=target_slots, observer=observer)
    _, session, combat, _, _, _, _, _, target_id, *_ = battle
    world = deepcopy(session.game_state)
    states = deepcopy(combat.turn_states)
    order = list(combat.turn_order)
    positions = deepcopy(combat.entity_positions)
    actors = []
    for index, config in enumerate(rescuers):
        identity = str(uuid4())
        base = world['enemies'][0]
        assert base['id'] == target_id
        actor = {**deepcopy(base), 'id': identity, 'name': f'Ledge ally {index + 1}',
            'spell_slots': dict(zip(('1st', '2nd'), config.get('slots', (1, 1)), strict=True)),
            'equipment': {'gear': ['Small Feather']} if config.get('material', True) else {}}
        actors.append(actor)
        dx, dy = config.get('offset', (1 if index % 2 == 0 else -1, index // 2))
        point = {**LEDGE, 'x': LEDGE['x'] + dx, 'y': LEDGE['y'] + dy}
        assert 0 <= point['x'] < int(combat.grid_data.get('width') or 20)
        positions[identity] = point
        states[identity] = {'reaction_used': config.get('reaction', False)}
        order.append({'character_id': identity, 'name': actor['name'], 'initiative': 0,
            'is_enemy': True, 'is_player': False})
    # The persistent enemy row order differs from the actual saved initiative order.
    world['enemies'].extend(reversed(actors))
    session.game_state = world
    combat.entity_positions = positions
    combat.turn_order = order
    combat.turn_states = states
    await db.commit()
    return url, command, start_dice, [actor['id'] for actor in actors]


def assert_paid_fall(battle, start_dice, *, landed, target_slots=(0, 0), self_cast=False, waiting=False):
    _, session, combat, _, _, _, _, _, target_id, _, _, rolls = battle
    target = enemy_of(session, target_id)
    assert combat.entity_positions[target_id] == (GROUND if landed else LEDGE)
    assert target['hp_current'] == (11 if landed else 18)
    assert ('prone' in (target.get('conditions') or [])) is landed
    assert target['spell_slots'] == dict(zip(('1st', '2nd'), target_slots, strict=True))
    assert bool(get_turn_state(combat, target_id).get('reaction_used')) is self_cast
    assert is_falling_under_protection(session, combat, target_id) is (not landed and not waiting)
    assert sorted(rolls[start_dice:]) == sorted(PAID_DICE + (ACTUAL_FALL_DICE if landed else []))


def assert_rescuer(battle, caster_id, *, slots, reacted):
    _, session, combat, *_ = battle
    assert enemy_of(session, caster_id)['spell_slots'] == dict(zip(('1st', '2nd'), slots, strict=True))
    assert bool(get_turn_state(combat, caster_id).get('reaction_used')) is reacted
    assert combat.entity_positions[caster_id]['z'] == LEDGE['z']
    assert not is_falling_under_protection(session, combat, caster_id)


@pytest.mark.parametrize('slots,expected,offset', [
    ((1, 1), (0, 1), (1, 0)), ((0, 1), (0, 0), (12, 0)),
], ids=['first-slot-at-five-feet', 'second-slot-at-sixty-feet'])
async def test_enemy_ally_protects_the_falling_target_with_the_lowest_slot(
        client, db_session, ai_ledge, slots, expected, offset):
    _, session, combat, fighter, ward, _, host, _, target_id, *_ = ai_ledge
    url, command, start_dice, (caster_id,) = await add_enemy_rescuers(
        db_session, ai_ledge, {'slots': slots, 'offset': offset})
    result = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, ward)
    assert_paid_push(ai_ledge, result)
    assert_paid_fall(ai_ledge, start_dice, landed=False)
    assert_rescuer(ai_ledge, caster_id, slots=expected, reacted=True)
    hazard, = result['maneuver_effect']['hazards']
    effect = hazard['feather_fall']
    assert hazard['target_id'] == target_id and effect['target_ids'] == [target_id]
    assert effect['caster_id'] == caster_id != target_id
    assert effect['slot_level_number'] == (1 if slots[0] else 2)
    assert effect['outcome'] == 'resolved' and not windows(session)
    await assert_ai_replay(client, db_session, ai_ledge, url, command, result)


async def test_falling_enemy_casts_on_itself_before_asking_an_eligible_ally(client, db_session, ai_ledge):
    _, session, combat, fighter, ward, _, host, _, target_id, *_ = ai_ledge
    url, command, start_dice, (caster_id,) = await add_enemy_rescuers(
        db_session, ai_ledge, {'slots': (1, 1)}, target_slots=(1, 1))
    result = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, ward)
    assert_paid_push(ai_ledge, result)
    assert_paid_fall(ai_ledge, start_dice, landed=False, target_slots=(0, 1), self_cast=True)
    assert_rescuer(ai_ledge, caster_id, slots=(1, 1), reacted=False)
    assert result['maneuver_effect']['hazards'][0]['feather_fall']['caster_id'] == target_id
    await assert_ai_replay(client, db_session, ai_ledge, url, command, result)


async def test_enemy_rescue_skips_a_spent_reaction_and_breaks_ties_by_saved_initiative(
        client, db_session, ai_ledge):
    _, session, combat, fighter, ward, _, host, _, target_id, *_ = ai_ledge
    url, command, start_dice, (spent, first, later) = await add_enemy_rescuers(
        db_session, ai_ledge, {'reaction': True}, {'slots': (0, 1)}, {'slots': (1, 1)})
    result = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, ward)
    assert_paid_push(ai_ledge, result)
    assert_paid_fall(ai_ledge, start_dice, landed=False)
    assert_rescuer(ai_ledge, spent, slots=(1, 1), reacted=True)
    assert_rescuer(ai_ledge, first, slots=(0, 0), reacted=True)
    assert_rescuer(ai_ledge, later, slots=(1, 1), reacted=False)
    effect = result['maneuver_effect']['hazards'][0]['feather_fall']
    assert effect['caster_id'] == first and effect['target_ids'] == [target_id]
    await assert_ai_replay(client, db_session, ai_ledge, url, command, result)


@pytest.mark.parametrize('config', [
    {'slots': (0, 0)}, {'offset': (13, 0)}, {'reaction': True}, {'material': False},
], ids=['no-slot', 'sixty-five-feet', 'reaction-spent', 'missing-material'])
async def test_an_ineligible_enemy_ally_does_not_pay_or_open_counterspell(
        client, db_session, ai_ledge, config):
    _, session, combat, fighter, ward, _, host, *_ = ai_ledge
    url, command, start_dice, (caster_id,) = await add_enemy_rescuers(db_session, ai_ledge, config, observer=True)
    result = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, ward)
    assert_paid_push(ai_ledge, result)
    assert_paid_fall(ai_ledge, start_dice, landed=True)
    assert_rescuer(ai_ledge, caster_id, slots=config.get('slots', (1, 1)), reacted=config.get('reaction', False))
    assert ward.spell_slots == {'3rd': 1}
    assert not result.get('pending_counterspell') and not result.get('pending_pushing') and not windows(session)
    await assert_ai_replay(client, db_session, ai_ledge, url, command, result)


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_enemy_ally_rescue_keeps_the_caster_distinct_in_counterspell_and_paid_receipts(
        client, db_session, ai_ledge, answer):
    _, session, combat, fighter, ward, _, host, guest, target_id, _, _, rolls = ai_ledge
    url, command, start_dice, (caster_id,) = await add_enemy_rescuers(
        db_session, ai_ledge, {'slots': (0, 1)}, observer=True)
    opened = await native(client, url, '/ai-turn', host, command)
    waiting = await persisted(db_session, session, combat, fighter, ward)
    assert_paid_push(ai_ledge, opened)
    assert opened.get('pending_pushing') and opened.get('pending_counterspell')
    assert not opened.get('reaction_prompt') and not opened.get('ai_turn_resumable')
    assert_paid_fall(ai_ledge, start_dice, landed=False, waiting=True)
    assert_rescuer(ai_ledge, caster_id, slots=(0, 0), reacted=True)
    assert ward.spell_slots == {'3rd': 1}
    attack_id = get_turn_state(combat, fighter.id)['ai_attack_continuation']['ai_aftermath_id']
    damage_key = f'damage:{attack_id}'
    damage = combat_receipt(session, damage_key)
    assert damage.actor_character_id == fighter.id
    assert damage.response['target_id'] == target_id and damage.response['damage'] == 12
    window, = windows(session).values()
    assert (window.caster_id, window.pending_snapshot['target_id'], window.reactor_id,
        window.stack[0].spell_level) == (caster_id, target_id, ward.id, 2)
    assert window.cast_state['fall_snapshot']['event']['target_id'] == target_id
    assert not (await native(client, url, '', host))['turn_states'][ward.id].get('pending_spell_reaction')
    prompt = (await native(client, url, '', guest))['turn_states'][ward.id]['pending_spell_reaction']
    assert prompt['caster_id'] == caster_id != target_id
    assert prompt['pending_attack_id'] == attack_id and prompt['pushing_feather_fall_counterspell']
    waiting_rolls = list(rolls)
    assert await native(client, url, '/ai-turn', host, command) == opened
    await native(client, url, '/ai-turn', guest, command, status=403)
    countered = answer == 'counterspell'
    selected = choice(ward, combat, prompt, answer, **({'spell_slot_level': 3} if countered else {}))
    await native(client, url, '/reaction', host, selected, status=403)
    await native(client, url, '/reaction', guest, {**selected, 'target_id': target_id}, status=409)
    assert await persisted(db_session, session, combat, fighter, ward) == waiting and rolls == waiting_rolls

    decided = await native(client, url, '/reaction', guest, selected)
    assert decided.get('ai_turn_resumable') and not decided.get('pending_counterspell')
    settled = await persisted(db_session, session, combat, fighter, ward)
    effect = combat_receipt(session, damage_key).response['maneuver_effect']['hazards'][0]['feather_fall']
    assert effect['caster_id'] == caster_id and effect['target_ids'] == [target_id]
    assert effect['outcome'] == ('countered' if countered else 'resolved')
    assert ward.spell_slots == {'3rd': int(not countered)}
    assert_paid_fall(ai_ledge, start_dice, landed=countered)
    assert_rescuer(ai_ledge, caster_id, slots=(0, 0), reacted=True)
    assert await native(client, url, '/reaction', guest, selected) == decided
    assert await persisted(db_session, session, combat, fighter, ward) == settled

    resumed = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, ward)
    assert_paid_push(ai_ledge, resumed)
    assert resumed['target_id'] == target_id and resumed['target_new_hp'] == (11 if countered else 18)
    assert await native(client, url, '/reaction', guest, selected) == decided
    await assert_ai_replay(client, db_session, ai_ledge, url, command, resumed)
