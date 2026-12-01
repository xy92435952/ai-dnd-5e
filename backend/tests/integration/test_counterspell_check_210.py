"""Native 2014 Counterspell ability-check evidence against the exact batch-208 parent."""
from copy import deepcopy

import pytest

from api.combat.schemas import ReactionRequest, SpellConfirmRequest, SpellRollRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_reaction_command_service import reaction_command_payload
from services.dnd_rules import calc_derived, get_effective_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


async def install_target_counter(db, session):
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(hp_current=100, char_class='Wizard', level=7,
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'4th': 1},
        class_resources={}, equipment={}, conditions=[], condition_durations={},
        derived={'ac': 10, 'hp_max': 100, 'spell_ability': 'int', 'ability_modifiers': {'int': 3}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db.commit()


def origin(session, combat, key, actor_id, payload):
    row = combat_receipt(session, key)
    assert row is not None and row.combat_id == combat.id and row.actor_character_id == actor_id
    assert row.fingerprint == combat_command_fingerprint(payload), key
    return row.fingerprint


async def play_counter(client, db, battle, recorded_dice, label, slot, original_d20):
    session, caster, combat, headers, body = battle
    await install_target_counter(db, session)
    ability = get_effective_derived(caster)['spell_ability']
    assert get_effective_derived(caster)['ability_modifiers'][ability] == 3
    await db.refresh(caster)
    initial_slots = deepcopy(caster.spell_slots)
    url = f'/game/combat/{session.id}'
    rng, rolls = recorded_dice
    rng(d20=original_d20, damage=[3])

    async def raw(name, endpoint, payload=None, status=200):
        return await request(client, f'{label}-{name}', url + endpoint, headers, payload, status=status)

    async def state():
        for record in (session, caster, combat):
            await db.refresh(record)
        return (deepcopy(session.game_state), deepcopy(caster.spell_slots), deepcopy(combat.turn_states),
                session.combat_revision, combat.current_turn_index, list(rolls))

    proposal = await raw('native-spell-roll', '/spell-roll', body)
    assert not rolls
    confirm = {'pending_spell_id': proposal['pending_spell_id']}
    waiting = await raw('native-confirm', '/spell-confirm', confirm)
    assert waiting['pending_save'] and not rolls
    confirm_key = f"spell-confirm:{confirm['pending_spell_id']}"
    confirm_payload = SpellConfirmRequest(**confirm).command_payload()
    await db.refresh(session)
    waiting_fingerprint = origin(session, combat, confirm_key, caster.id, confirm_payload)
    before = await state()
    assert before[0]['enemies'][0]['hp_current'] == 100 and before[0]['enemies'][0]['spell_slots'] == {'4th': 0}
    assert before[1] == {**initial_slots, '1st': initial_slots['1st'] - 1}
    assert await raw('exact-confirm-waiting', '/spell-confirm', confirm) == waiting
    null_aim = {**confirm, 'completion_aoe_center': None, 'completion_area_include_origin': None}
    changed_aim = {**confirm, 'completion_area_include_origin': False, 'completion_area_face_offset_ft': 0}
    assert await raw('null-aim-confirm-waiting', '/spell-confirm', null_aim) == waiting
    await raw('changed-aim-confirm-waiting', '/spell-confirm', changed_aim, status=409)
    assert await state() == before
    board = await raw('counter-board', '')
    prompt = board['turn_states'][caster.id]['pending_spell_reaction']
    assert prompt['caster_id'] == 'target' and prompt['spell_level'] == 4
    assert 'DC 14' in next(option['effect'] for option in prompt['options'] if option['spell_slot_level'] == 3)
    answer = choice(caster, combat, prompt, spell_slot_level=slot)
    actual = await raw('actual-counter-choice', '/reaction', answer)
    end = await state()
    assert not actual['pending_save'] and not read_gameplay_state(session).adjudication.instant_counter_windows
    events = actual['dice_result']['counterspell_events']
    resolved, = [event for event in events if event['kind'] == 'resolved' and event['caster_id'] == caster.id]
    assert [event['slot_level'] for event in events if event['kind'] == 'paid'] == [4, slot]
    expected_slots = {**initial_slots, '1st': initial_slots['1st'] - 1}
    key = '3rd' if slot == 3 else '4th'
    expected_slots[key] -= 1
    assert end[1] == expected_slots and end[0]['enemies'][0]['spell_slots'] == {'4th': 0}
    assert end[2][caster.id]['action_used'] and end[2][caster.id]['reaction_used']
    originals = {
        'proposal': origin(session, combat, f"spell-roll:{body['request_id']}", caster.id,
            SpellRollRequest(**body).command_payload()),
        'confirm': origin(session, combat, confirm_key, caster.id, confirm_payload),
        'counter': origin(session, combat, f"reaction:{answer['pending_reaction_id']}", caster.id,
            reaction_command_payload(ReactionRequest(**answer))),
    }
    assert originals['confirm'] == waiting_fingerprint
    terminal = await raw('terminal-confirm', '/spell-confirm', confirm)
    assert terminal['damage'] == actual['damage'] and not terminal['pending_save']
    assert await raw('exact-terminal-confirm', '/spell-confirm', confirm) == terminal
    assert await raw('null-aim-confirm-terminal', '/spell-confirm', null_aim) == terminal
    await raw('changed-aim-confirm-terminal', '/spell-confirm', changed_aim, status=409)
    assert await raw('exact-terminal-counter-first', '/reaction', answer) == actual
    assert await raw('exact-terminal-counter-again', '/reaction', answer) == actual
    assert await raw('exact-original-proposal', '/spell-roll', body) == proposal
    await raw('changed-paid-counter', '/reaction', {**answer, 'spell_slot_level': 6}, status=409)
    assert await state() == end

    capture(f'{label}-facts', {'class': caster.char_class, 'subclass': caster.subclass,
        'level': caster.level, 'ability': ability, 'actual': resolved, 'dice': list(rolls),
        'hp': end[0]['enemies'][0]['hp_current'], 'enemy_spell_slots': end[0]['enemies'][0]['spell_slots'],
        'damage': actual['damage'], 'condition': caster.conditions, 'player_spell_slots': end[1],
        'origins': originals})
    return resolved, list(rolls), end[0]['enemies'][0]['hp_current'], actual['damage']


@pytest.mark.parametrize('label,level,slot,d20,wanted_hp,wanted_total', [
    ('abjurer-ten-lower-slot', 10, 3, [7], 88, 14),
    ('abjurer-nine-lower-slot', 9, 3, [7], 100, 10),
    ('abjurer-ten-same-slot', 10, 4, [], 88, None),
])
async def test_native_abjuration_proficiency_and_same_slot(
        client, db_session, counter_battle, recorded_dice, label, level, slot, d20, wanted_hp, wanted_total):
    _, caster, _, _, _ = counter_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', 'Abjuration', level
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', level, caster.ability_scores, 'Abjuration')
    assert caster.derived['proficiency_bonus'] == 4
    check, rolls, hp, damage = await play_counter(client, db_session, counter_battle, recorded_dice, label, slot, d20)
    assert (check['automatic'], check['total'], hp, damage) == (
        slot == 4, wanted_total, wanted_hp, 100 - wanted_hp)
    assert check['dc'] == (None if slot == 4 else 14)
    assert check['success'] is (wanted_hp < 100)
    assert rolls == [(20, roll) for roll in d20] + ([(4, 3)] if wanted_hp < 100 else [])
