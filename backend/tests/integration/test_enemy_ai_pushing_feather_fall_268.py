"""Native allied AI Pushing Attack and the falling hostile's own Feather Fall."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_active_aftermath_service import FRAME
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_ai_pushing_feather_fall_175 import GROUND, LEDGE, ai_ledge, upload_env  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_feather_fall_171 import persisted
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native


pytestmark = pytest.mark.integration
PAID_DICE = [(20, 19), (6, 3), (6, 3), (8, 3), (20, 1)]


def enemy_of(session, target_id):
    return next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == target_id)


async def prepare(db, battle, *, slots=(1, 1), observer=False):
    _, session, combat, _, ward, _, _, _, target_id, _, queues, rolls = battle
    world = deepcopy(session.game_state)
    target = next(enemy for enemy in world['enemies'] if enemy['id'] == target_id)
    target.update(char_class='Wizard', level=5, known_spells=['Feather Fall'],
        prepared_spells=['Feather Fall'], equipment={'gear': ['Small Feather']},
        spell_slots=dict(zip(('1st', '2nd'), slots, strict=True)))
    session.game_state = world
    ward.known_spells = ward.prepared_spells = ['Counterspell'] if observer else []
    ward.spell_slots = {'3rd': 1} if observer else {}
    if observer:
        ward.level = 5
        ward.derived = calc_derived('Wizard', 5, ward.ability_scores)
    if battle[0] != 'no_caster':
        # The exhausted/parent path can still consume the original two fall dice.
        queues[6].extend([3, 4])
    await db.commit()
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    return f'/game/combat/{session.id}', command, len(rolls)


def assert_paid_push(battle, response):
    _, _, combat, fighter, _, _, _, _, _, decision, _, _ = battle
    effect = response['maneuver_effect']
    assert response['damage'] == 12 and response['attack_result']['d20'] == 19
    assert effect['requested_distance_ft'] == 15 and effect['distance_ft'] == 5 and effect['path'] == [LEDGE]
    assert effect['save']['d20'] == 1 and not effect['save']['success']
    assert response['maneuver_results'][0]['damage_roll']['rolls'] == [3]
    state = get_turn_state(combat, fighter.id)
    assert state['action_used'] and state['attacks_made'] == 1
    assert fighter.class_resources['superiority_dice_remaining'] == 2
    decision.assert_awaited_once()


def assert_target(battle, start_dice, *, hp, slots, reaction, protected):
    _, session, combat, _, _, _, _, _, target_id, _, _, rolls = battle
    enemy = enemy_of(session, target_id)
    assert (combat.entity_positions[target_id], enemy['hp_current'], enemy['spell_slots']) == (
        GROUND if hp == 11 else LEDGE, hp, dict(zip(('1st', '2nd'), slots, strict=True)))
    assert ('prone' in (enemy.get('conditions') or [])) is (hp == 11)
    assert bool(get_turn_state(combat, target_id).get('reaction_used')) is reaction
    assert is_falling_under_protection(session, combat, target_id) is protected
    assert sorted(rolls[start_dice:]) == sorted(PAID_DICE + (ACTUAL_FALL_DICE if hp == 11 else []))


async def assert_ai_replay(client, db, battle, url, command, result):
    _, session, combat, fighter, ward, _, host, guest, _, decision, _, rolls = battle
    terminal, dice = await persisted(db, session, combat, fighter, ward), list(rolls)
    assert await native(client, url, '/ai-turn', host, command) == result
    await native(client, url, '/ai-turn', guest, command, status=403)
    assert await persisted(db, session, combat, fighter, ward) == terminal and rolls == dice
    decision.assert_awaited_once()


@pytest.mark.parametrize('ai_ledge', ['no_caster'], indirect=True)
@pytest.mark.parametrize('slots', [(1, 1), (0, 1)], ids=['first-slot', 'second-slot'])
async def test_ai_weapon_push_uses_the_hostiles_lowest_available_feather_fall_slot(
        client, db_session, ai_ledge, slots):
    _, session, combat, fighter, ward, _, host, _, _, _, _, _ = ai_ledge
    url, command, start_dice = await prepare(db_session, ai_ledge, slots=slots)
    result = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, ward)
    assert_paid_push(ai_ledge, result)
    assert_target(ai_ledge, start_dice, hp=18, slots=(0, slots[0]), reaction=True, protected=True)
    assert not result.get('pending_pushing') and not result.get('pending_counterspell') and not windows(session)
    assert result['target_new_hp'] == 18 and result['maneuver_effect']['hazards'][0]['protected']
    await assert_ai_replay(client, db_session, ai_ledge, url, command, result)


@pytest.mark.parametrize('ai_ledge', ['no_caster'], indirect=True)
async def test_ai_weapon_push_lands_the_hostile_with_no_feather_fall_slot(client, db_session, ai_ledge):
    _, session, combat, fighter, ward, _, host, _, _, _, _, _ = ai_ledge
    url, command, start_dice = await prepare(db_session, ai_ledge, slots=(0, 0), observer=True)
    result = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, ward)
    assert_paid_push(ai_ledge, result)
    assert_target(ai_ledge, start_dice, hp=11, slots=(0, 0), reaction=False, protected=False)
    assert not result.get('pending_pushing') and not result.get('pending_counterspell') and not windows(session)
    assert ward.spell_slots == {'3rd': 1}


@pytest.mark.parametrize('ai_ledge', ['no_caster'], indirect=True)
async def test_ai_weapon_push_with_no_slot_replays_the_exact_terminal_command(client, db_session, ai_ledge):
    _, _, _, _, _, _, host, _, _, _, _, _ = ai_ledge
    url, command, _ = await prepare(db_session, ai_ledge, slots=(0, 0))
    result = await native(client, url, '/ai-turn', host, command)
    await assert_ai_replay(client, db_session, ai_ledge, url, command, result)


async def start_observed_push(client, db, battle, *, slots=(1, 1)):
    _, session, combat, fighter, ward, _, host, guest, target_id, _, _, rolls = battle
    url, command, start_dice = await prepare(db, battle, slots=slots, observer=True)
    opened = await native(client, url, '/ai-turn', host, command)
    waiting = await persisted(db, session, combat, fighter, ward)
    assert opened.get('pending_pushing') and opened.get('pending_counterspell'), (
        'Paid AI push must pause with the target on the authored ledge.',
        combat.entity_positions[target_id], enemy_of(session, target_id)['hp_current'])
    assert not opened.get('reaction_prompt') and not opened.get('ai_turn_resumable')
    assert opened['target_new_hp'] == 18 and ward.spell_slots == {'3rd': 1}
    assert_paid_push(battle, opened)
    assert_target(battle, start_dice, hp=18, slots=(0, slots[0]), reaction=True, protected=False)
    state = get_turn_state(combat, fighter.id)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == fighter.id
    assert state[FRAME]['pushing']['position'] == LEDGE
    attack_id = state['ai_attack_continuation']['ai_aftermath_id']
    damage = combat_receipt(session, f'damage:{attack_id}')
    assert damage.actor_character_id == fighter.id and damage.response['pending_pushing']
    assert damage.response['damage'] == 12 and damage.response['maneuver_effect']['save']['d20'] == 1
    window, = windows(session).values()
    assert (window.caster_id, window.reactor_id, window.stack[0].spell_level) == (
        target_id, ward.id, 1 if slots[0] else 2)
    host_board = await native(client, url, '', host)
    assert not host_board['turn_states'][ward.id].get('pending_spell_reaction')
    guest_board = await native(client, url, '', guest)
    prompt = guest_board['turn_states'][ward.id]['pending_spell_reaction']
    assert prompt['pushing_feather_fall_counterspell'] and prompt['caster_id'] == target_id
    assert prompt['spell_name'] == '羽落术' and prompt['pending_attack_id'] == attack_id
    assert [row['spell_slot_level'] for row in prompt['options'] if row['type'] == 'counterspell'] == [3]
    waiting_dice = list(rolls)
    assert await native(client, url, '/ai-turn', host, command) == opened
    await native(client, url, '/ai-turn', guest, command, status=403)
    assert await persisted(db, session, combat, fighter, ward) == waiting and rolls == waiting_dice
    return url, command, start_dice, attack_id, opened, prompt


@pytest.mark.parametrize('ai_ledge', ['no_caster'], indirect=True)
@pytest.mark.parametrize('answer,slots', [('decline', (1, 1)), ('counterspell', (0, 1))],
    ids=['decline-first-slot', 'counter-second-slot'])
async def test_ai_weapon_push_replays_the_paid_turn_and_observers_counterspell(
        client, db_session, ai_ledge, answer, slots):
    _, session, combat, fighter, ward, _, host, guest, _, _, _, rolls = ai_ledge
    url, command, start_dice, attack_id, opened, prompt = await start_observed_push(
        client, db_session, ai_ledge, slots=slots)
    countered = answer == 'counterspell'
    selected = choice(ward, combat, prompt, answer, **({'spell_slot_level': 3} if countered else {}))
    waiting, paid_dice = await persisted(db_session, session, combat, fighter, ward), list(rolls)
    await native(client, url, '/reaction', host, selected, status=403)
    await native(client, url, '/reaction', guest, {**selected, 'target_id': fighter.id}, status=409)
    assert await persisted(db_session, session, combat, fighter, ward) == waiting and rolls == paid_dice

    decided = await native(client, url, '/reaction', guest, selected)
    assert not decided.get('pending_pushing') and not decided.get('pending_counterspell')
    assert decided.get('ai_turn_resumable') and not decided.get('reaction_prompt')
    settled_before_resume = await persisted(db_session, session, combat, fighter, ward)
    assert ward.spell_slots == {'3rd': int(not countered)}
    assert bool(get_turn_state(combat, ward.id).get('reaction_used')) is countered
    terminal_damage = combat_receipt(session, f'damage:{attack_id}').response
    assert terminal_damage['damage'] == opened['damage'] and terminal_damage['ai_turn_resumable']
    assert not terminal_damage['pending_pushing'] and not terminal_damage.get('pending_counterspell')
    assert await native(client, url, '/reaction', guest, selected) == decided
    assert await persisted(db_session, session, combat, fighter, ward) == settled_before_resume

    resumed = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, ward)
    assert_paid_push(ai_ledge, resumed)
    assert not resumed.get('pending_pushing') and not resumed.get('pending_counterspell')
    assert resumed['target_new_hp'] == (11 if countered else 18)
    assert combat.turn_order[combat.current_turn_index]['character_id'] != fighter.id
    assert not get_turn_state(combat, fighter.id).get(FRAME)
    assert_target(ai_ledge, start_dice, hp=11 if countered else 18, slots=(0, slots[0]),
        reaction=True, protected=not countered)
    assert await native(client, url, '/reaction', guest, selected) == decided
    await assert_ai_replay(client, db_session, ai_ledge, url, command, resumed)


@pytest.mark.parametrize('ai_ledge', ['counter_counter'], indirect=True)
async def test_ai_weapon_push_keeps_the_original_turn_across_nested_enemy_counterspell(
        client, db_session, ai_ledge):
    _, session, combat, fighter, ward, helper, host, guest, target_id, _, _, rolls = ai_ledge
    order = list(combat.turn_order)
    observer = next(row for row in order if row['character_id'] == ward.id)
    order.remove(observer)
    helper_index = next(index for index, row in enumerate(order) if row['character_id'] == helper.id)
    order.insert(helper_index, observer)
    combat.turn_order = order
    url, command, start_dice, _, _, prompt = await start_observed_push(client, db_session, ai_ledge)
    selected = choice(ward, combat, prompt, 'counterspell', spell_slot_level=3)
    first = await native(client, url, '/reaction', guest, selected)
    assert first.get('pending_pushing') and first.get('pending_counterspell')
    assert await native(client, url, '/reaction', guest, selected) == first
    await persisted(db_session, session, combat, fighter, ward)
    assert ward.spell_slots == {'3rd': 0}
    counter_enemy = next(enemy for enemy in session.game_state['enemies'] if enemy['name'] == 'Ledge counter')
    assert counter_enemy['spell_slots'].get('3rd', 0) == 0
    rolls_after_ack = list(rolls)
    latest = await native(client, url, '/ai-turn', host, command)
    current_board = await native(client, url, '', host)
    counter = current_board['turn_states'][helper.id]['pending_spell_reaction']
    assert latest['pending_pushing'] and latest['reaction_prompt']['pending_reaction_id'] == counter['pending_reaction_id']
    assert counter['caster_id'] == counter_enemy['id'] and counter['spell_name'] == '反制法术'

    decline_counter = choice(helper, combat, counter, 'decline')
    await native(client, url, '/reaction', guest, decline_counter, status=403)
    reopened = await native(client, url, '/reaction', host, decline_counter)
    assert reopened.get('pending_pushing') and reopened.get('pending_counterspell')
    latest = await native(client, url, '/ai-turn', host, command)
    follow_up = (await native(client, url, '', host))['turn_states'][helper.id]['pending_spell_reaction']
    assert latest['pending_pushing'] and latest['reaction_prompt']['pending_reaction_id'] == follow_up['pending_reaction_id']
    assert follow_up['caster_id'] == target_id and follow_up['spell_name'] == '羽落术'

    decline_fall = choice(helper, combat, follow_up, 'decline')
    settled = await native(client, url, '/reaction', host, decline_fall)
    assert settled.get('ai_turn_resumable') and not settled.get('pending_pushing')
    assert not settled.get('pending_counterspell')
    resumed = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, ward)
    assert_target(ai_ledge, start_dice, hp=18, slots=(0, 1), reaction=True, protected=True)
    assert_paid_push(ai_ledge, resumed)
    assert rolls == rolls_after_ack
    for headers, request in ((guest, selected), (host, decline_counter), (host, decline_fall)):
        completed = await native(client, url, '/reaction', headers, request)
        assert completed.get('ai_turn_resumable') and not completed.get('pending_pushing')
        assert not completed.get('pending_counterspell')
        assert await native(client, url, '/reaction', headers, request) == completed
    await assert_ai_replay(client, db_session, ai_ledge, url, command, resumed)
