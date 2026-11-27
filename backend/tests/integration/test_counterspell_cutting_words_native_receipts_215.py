"""Genuine hostile Counterspell checks can be interrupted by an eligible Lore Bard."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.combat.schemas import ReactionRequest, SpellConfirmRequest
from services.combat_area_cutting_words_service import cutting_words_eligibility
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_counterspell_bardic_native_receipts_214 import counter_events
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_exploration_trap_absorb_receipts_212 import add_observer
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401
from tests.integration.test_world_banishment_absorb_164 import saved_state


pytestmark = pytest.mark.integration
WORDS_CHECK = 'cutting_words_counterspell_check'
ENEMY = 'target'


def configure_lore(bard):
    bard.name, bard.char_class, bard.subclass, bard.level = 'Lore observer', 'Bard', 'Lore', 4
    scores = {'str': 10, 'dex': 12, 'con': 12, 'int': 10, 'wis': 10, 'cha': 16}
    bard.ability_scores, bard.derived = scores, calc_derived('Bard', 4, scores, 'Lore')
    bard.known_spells, bard.prepared_spells, bard.spell_slots, bard.equipment = [], [], {}, {}
    bard.hp_current, bard.conditions = 18, []
    bard.class_resources = {'bardic_inspiration_remaining': 2}


@pytest.mark.parametrize('case', (
    'use', 'decline', 'hearing-lost-while-waiting', 'deafened',
    'blocked-visibility', 'immune-to-charm', 'outside-elevation-range', 'automatic-same-ring',
))
async def test_real_counterspell_check_words_uses_one_reaction_and_preserves_parent(
        client, db_session, counter_battle, recorded_dice, monkeypatch, case):
    session, caster, combat, host, args = counter_battle
    if directory := os.environ.get('C215_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    offered = case in {'use', 'decline', 'hearing-lost-while-waiting'}
    used = case == 'use'
    automatic = case == 'automatic-same-ring'
    caster.known_spells = caster.prepared_spells = ['Magic Missile']
    body = {**args, 'spell_level': 4}
    bard, guest = await add_observer(db_session, session, caster)
    configure_lore(bard)
    enemies = deepcopy(session.game_state['enemies'])
    keyed_slot = '4th' if automatic else '3rd'
    enemy = enemies[0]
    enemy.update(hp_current=100, spell_slots={keyed_slot: 1},
        conditions=['deafened'] if case == 'deafened' else [],
        condition_immunities=['charmed'] if case == 'immune-to-charm' else [],
        class_resources={})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order, {'character_id': bard.id, 'name': bard.name, 'is_player': True}]
    positions = {**combat.entity_positions, bard.id: {'x': 6, 'y': 8}}
    if case == 'outside-elevation-range':
        positions[caster.id] = {**positions[caster.id], 'z': 65}
        positions[ENEMY] = {**positions[ENEMY], 'z': 65}
        positions[bard.id]['z'] = 0
    combat.entity_positions = positions
    combat.grid_data = {'6_7': 'wall'} if case == 'blocked-visibility' else {}
    await db_session.commit()
    if case != 'outside-elevation-range':
        assert (cutting_words_eligibility(bard, enemy, combat) is None) is (offered or automatic)
    url = f'/game/combat/{session.id}'
    rng, rolls = recorded_dice
    rng(d20=[] if automatic else [11], damage=[2, 3] if used else [])
    first_dice = [] if automatic else [(20, 11)]
    last_dice = [*first_dice, *([(6, 2), (4, 3)] if used else [])]
    initial_slots = deepcopy(caster.spell_slots)
    expected_slots = {**initial_slots, '4th': initial_slots['4th'] - 1}

    async def http(step, route, payload=None, *, user=host, status=200):
        return await request(client, f'words-{case}-{step}', url + route, user, payload, status=status)

    async def state():
        row = await saved_state(db_session, session, caster)
        await db_session.refresh(bard)
        await db_session.refresh(combat)
        return row, deepcopy(combat.turn_states), deepcopy(bard.class_resources), list(rolls)

    proposed = await http('actual-proposal', '/spell-roll', body)
    assert not rolls
    confirm = {'pending_spell_id': proposed['pending_spell_id']}
    initial = await http('actual-paid-confirmation', '/spell-confirm', confirm)
    opened = await state()
    assert caster.spell_slots == expected_slots
    assert session.game_state['enemies'][0]['spell_slots'] == {keyed_slot: 0}
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert bard.class_resources['bardic_inspiration_remaining'] == 2
    assert get_turn_state(combat, caster.id)['action_used'] and get_turn_state(combat, ENEMY)['reaction_used']
    assert not get_turn_state(combat, bard.id).get('reaction_used')
    assert rolls == first_dice
    raw = get_turn_state(combat, bard.id).get('pending_spell_reaction')
    observed = {'pending_save': initial['pending_save'], 'raw_prompt': raw, 'dice': list(rolls),
        'enemy_hp': session.game_state['enemies'][0]['hp_current'], 'caster_slots': caster.spell_slots,
        'bard_charges': bard.class_resources['bardic_inspiration_remaining'],
        'enemy_slots': session.game_state['enemies'][0]['spell_slots'],
        'resolved_check': counter_events(initial, ENEMY),
        'z_ft': [combat.entity_positions[identity].get('z', 0) for identity in (caster.id, ENEMY, bard.id)]}
    capture(f'words-{case}-after-paid-cast', observed)

    decision = None
    if offered:
        assert initial['pending_save'] and raw and raw['type'] == WORDS_CHECK, observed
        assert not observed['resolved_check']
        one_window, = windows(session).values()
        assert not one_window.outcome
        assert await http('same-original-waiting', '/spell-confirm', confirm) == initial
        owner = await http('eligible-bard-board', '', user=guest)
        unrelated = await http('original-caster-no-private-choice', '')
        prompt = owner['turn_states'][bard.id]['pending_spell_reaction']
        assert prompt['pending_reaction_id'] == raw['pending_reaction_id']
        assert prompt['type'] == prompt['trigger'] == WORDS_CHECK and prompt['caster_id'] == ENEMY
        assert prompt['reactor_character_id'] == bard.id
        assert prompt['check_roll'] == {'d20': 11, 'rolls': [11], 'modifier': 3, 'feature_bonus': 0, 'total': 14}
        assert not {'dc', 'success', 'outcome'}.intersection(prompt)
        assert not {'dc', 'success', 'outcome'}.intersection(prompt['check_roll'])
        option, = [option for option in prompt['options'] if option['type'] == WORDS_CHECK]
        assert option['inspiration_die'] == 'd6'
        assert prompt['pending_reaction_id'] not in str(initial) and prompt['pending_reaction_id'] not in str(unrelated)
        assert await state() == opened and rolls == first_dice
        decision = choice(bard, combat, prompt, WORDS_CHECK if used else 'decline')
        if used:
            await http('caster-cannot-use-bards-charge', '/reaction', decision, status=403)
            await http('wrong-counter-caster', '/reaction', {**decision, 'target_id': caster.id}, user=guest, status=409)
            await http('wrong-prompt-id', '/reaction', {**decision, 'pending_reaction_id': str(uuid4())},
                       user=guest, status=409)
            await http('forged-d6', '/reaction', {**decision, 'cutting_words_roll': 6}, user=guest, status=422)
            assert await state() == opened and rolls == first_dice
        if case == 'hearing-lost-while-waiting':
            enemies = deepcopy(session.game_state['enemies'])
            enemies[0]['conditions'] = ['deafened']
            session.game_state = {**session.game_state, 'enemies': enemies}
            await db_session.commit()
            changed = await state()
            assert cutting_words_eligibility(bard, enemies[0], combat)
            after = await http('current-board-after-losing-hearing', '', user=guest)
            refreshed = after['turn_states'][bard.id]['pending_spell_reaction']
            assert not refreshed['options'] and not refreshed['available_reactions'] and refreshed['can_decline']
            await http('cannot-cut-inaudible-check', '/reaction', {**decision, 'reaction_type': WORDS_CHECK},
                       user=guest, status=409)
            assert await state() == changed and rolls == first_dice
        done = await http('actual-words-choice', '/reaction', decision, user=guest)
    else:
        assert not initial['pending_save'] and not raw and not windows(session)
        done = initial

    terminal = await state()
    assert not done['pending_save'] and not windows(session) and rolls == last_dice
    assert caster.spell_slots == expected_slots and session.game_state['enemies'][0]['spell_slots'] == {keyed_slot: 0}
    assert session.game_state['enemies'][0]['hp_current'] == (76 if used else 100)
    assert done['damage'] == (24 if used else 0)
    assert bard.class_resources['bardic_inspiration_remaining'] == 2 - int(used)
    assert bool(get_turn_state(combat, bard.id).get('reaction_used')) is used
    assert not get_turn_state(combat, bard.id).get('pending_spell_reaction')
    result, = counter_events(done, ENEMY)
    assert result['automatic'] is automatic
    assert (result['d20'], result['dc'], result['total'], result['success']) == (
        None if automatic else 11, None if automatic else 14, None if automatic else 14 - 2 * int(used), not used)
    paid, = [event for event in done['dice_result']['counterspell_events'] if event['kind'] == 'paid']
    assert paid['caster_id'] == ENEMY and paid['slot_level'] == (4 if automatic else 3)
    if used:
        cut, = result['cutting_words']
        assert (cut['actor_id'], cut['die'], cut['roll'], cut['uses_remaining']) == (bard.id, 'd6', 2, 1)
        assert result['cutting_words_reduction'] == 2
        shared = done['dice_result']['dice']
        assert shared['base_roll']['rolls'] == [3]
        assert [(row['target_id'], row['damage']) for row in shared['missiles']] == [(ENEMY, 4)] * 6
    else:
        assert not result.get('cutting_words') and not result.get('cutting_words_reduction')
    origin(session, combat, f"spell-confirm:{confirm['pending_spell_id']}", caster.id,
           SpellConfirmRequest(**confirm).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'}))
    if decision:
        origin(session, combat, f"reaction:{decision['pending_reaction_id']}", bard.id,
               reaction_command_payload(ReactionRequest(**decision)))
        await http('changed-terminal-answer', '/reaction', {**decision,
            'reaction_type': 'decline' if used else WORDS_CHECK}, user=guest, status=409)
        for index in (1, 2):
            assert await http(f'same-terminal-answer-{index}', '/reaction', decision, user=guest) == done
    parents = [await http(f'same-terminal-parent-{index}', '/spell-confirm', confirm) for index in (1, 2)]
    assert parents[0] == parents[1] and not parents[0]['pending_save']
    assert counter_events(parents[0], ENEMY) == [result] and parents[0]['damage'] == done['damage']
    assert await http('same-original-proposal', '/spell-roll', body) == proposed
    assert await state() == terminal and rolls == last_dice
    capture(f'words-{case}-terminal', {'hp': session.game_state['enemies'][0]['hp_current'], 'dice': rolls,
        'counter': result, 'caster_slots': caster.spell_slots, 'enemy_slots': session.game_state['enemies'][0]['spell_slots'],
        'uses_left': bard.class_resources['bardic_inspiration_remaining'],
        'reaction_used': bool(get_turn_state(combat, bard.id).get('reaction_used'))})
