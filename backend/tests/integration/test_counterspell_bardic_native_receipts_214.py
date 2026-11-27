"""An actual Bard grant modifies one paid native Counterspell after the original d20."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.combat.schemas import ClassFeatureRequest, ReactionRequest, SpellConfirmRequest
from services.bardic_inspiration_service import get_bardic_inspiration_die
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_counterspell_check_210 import install_target_counter, origin
from tests.integration.test_exploration_trap_absorb_receipts_212 import add_observer
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401
from tests.integration.test_world_banishment_absorb_164 import saved_state


pytestmark = pytest.mark.integration
BARDIC_CHECK = 'bardic_counterspell_check'


def counter_events(payload, caster_id):
    return [event for event in (payload.get('dice_result') or {}).get('counterspell_events', [])
            if event['kind'] == 'resolved' and event['caster_id'] == caster_id]


@pytest.mark.parametrize('case,slot,d20,bardic_d6,expected_total,damage', [
    ('die-changes-outcome', 3, 9, 2, 14, 12),
    ('decline-keeps-failure', 3, 9, None, 12, 0),
    ('used-die-remains-short', 3, 9, 1, 13, 0),
    ('not-yet-announced-success', 3, 12, None, 15, 12),
    ('no-inspiration', 3, 9, None, 12, 0),
    ('automatic-upcast', 4, None, None, None, 12),
])
async def test_paid_native_counterspell_uses_exact_bardic_child_and_original_spell(
        client, db_session, counter_battle, combat_turn_intent, recorded_dice, monkeypatch,
        case, slot, d20, bardic_d6, expected_total, damage):
    session, caster, combat, host, spell_args = counter_battle
    if directory := os.environ.get('C214_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    inspired = case != 'no-inspiration'
    optional_check = inspired and slot == 3
    use = bardic_d6 is not None
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    assert caster.derived['ability_modifiers']['int'] == 3
    await install_target_counter(db_session, session)
    bard, guest = await add_observer(db_session, session, caster)
    bard.name, bard.char_class, bard.subclass, bard.level = 'Guest Bard', 'Bard', None, 1
    scores = {'str': 10, 'dex': 12, 'con': 12, 'int': 10, 'wis': 10, 'cha': 16}
    bard.ability_scores, bard.derived = scores, calc_derived('Bard', 1, scores)
    bard.known_spells, bard.prepared_spells, bard.spell_slots, bard.equipment = [], [], {}, {}
    bard.class_resources = {'bardic_inspiration_remaining': 1}
    combat.turn_order = [{'character_id': bard.id, 'name': bard.name, 'is_player': True}, *combat.turn_order]
    combat.entity_positions = {**combat.entity_positions, bard.id: {'x': 4, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    rng, rolls = recorded_dice
    rng(d20=[d20] if d20 is not None else [], damage=([bardic_d6] if use else []) + ([3] if damage else []))
    initial_dice = [] if d20 is None else [(20, d20)]
    final_dice = [*initial_dice, *([(6, bardic_d6)] if use else []), *([(4, 3)] if damage else [])]

    async def http(step, route, payload=None, *, auth=host, status=200):
        return await request(client, f'{case}-{step}', url + route, auth, payload, status=status)

    async def state():
        frozen = await saved_state(db_session, session, caster)
        await db_session.refresh(bard)
        await db_session.refresh(combat)
        return frozen, deepcopy(combat.turn_states), deepcopy(bard.class_resources), list(rolls)

    grant = None
    if inspired:
        grant = await combat_turn_intent(session.id, {'entity_id': bard.id,
            'feature_name': 'bardic_inspiration', 'target_id': caster.id})
        granted = await http('actual-bard-grant', '/class-feature', grant, auth=guest)
        assert await http('same-native-grant', '/class-feature', grant, auth=guest) == granted
        await state()
        assert bard.class_resources['bardic_inspiration_remaining'] == 0
        assert get_bardic_inspiration_die(caster) == 'd6'
        before_die = deepcopy(caster.class_resources['bardic_inspiration'])
        assert before_die['uses_remaining'] == 1 and before_die['source_character_id'] == bard.id
        origin(session, combat, f"feature:{grant['request_id']}", bard.id, ClassFeatureRequest(**grant).model_dump())
    assert rolls == []
    finished_turn = await http('actual-bard-turn-end', '/end-turn', await combat_turn_intent(session.id), auth=guest)
    assert finished_turn['next_turn_index'] == 1
    await state()
    assert turn_token(combat).endswith(caster.id)
    root_body = {**spell_args, 'expected_turn_token': turn_token(combat)}
    proposed = await http('actual-spell-roll', '/spell-roll', root_body)
    confirmation = {'pending_spell_id': proposed['pending_spell_id']}
    begun = await http('actual-spell-confirm', '/spell-confirm', confirmation)
    assert begun['pending_save'] and rolls == []
    before = await state()
    assert caster.spell_slots == {'1st': 2, '2nd': 2, '3rd': 2, '4th': 1}
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 0}
    board = await http('available-original-counter', '')
    outer = board['turn_states'][caster.id]['pending_spell_reaction']
    assert outer['caster_id'] == 'target' and outer['spell_level'] == 4
    assert await http('confirm-at-original-window', '/spell-confirm', confirmation) == begun
    assert await state() == before
    counter = choice(caster, combat, outer, spell_slot_level=slot)
    paid = await http('actual-paid-counter', '/reaction', counter)
    paid_state = await state()
    expected_slots = {'1st': 2, '2nd': 2, '3rd': 2 - int(slot == 3), '4th': int(slot == 3)}
    assert caster.spell_slots == expected_slots and get_turn_state(combat, caster.id)['reaction_used']
    assert get_bardic_inspiration_die(caster) == ('d6' if inspired else None)
    assert get_turn_state(combat, caster.id)['action_used']
    raw_prompt = get_turn_state(combat, caster.id).get('pending_spell_reaction')
    paid_facts = {'pending_save': paid['pending_save'], 'dice': list(rolls),
        'hp': session.game_state['enemies'][0]['hp_current'], 'payer_slots': caster.spell_slots,
        'enemy_slots': session.game_state['enemies'][0]['spell_slots'], 'raw_prompt': raw_prompt,
        'inspiration_die': get_bardic_inspiration_die(caster),
        'resolved_payer_events': counter_events(paid, caster.id)}
    capture(f'{case}-after-first-payment', paid_facts)

    decision = None
    if optional_check:
        assert paid['pending_save'] and raw_prompt and raw_prompt['type'] == BARDIC_CHECK, paid_facts
        assert raw_prompt['pending_reaction_id'] != counter['pending_reaction_id']
        assert paid_facts['hp'] == 100 and rolls == initial_dice and not paid_facts['resolved_payer_events']
        assert caster.class_resources['bardic_inspiration'] == before_die
        one_window, = windows(session).values()
        assert not one_window.outcome
        owner = await http('holder-view-of-bardic', '')
        stranger = await http('giver-view-of-bardic', '', auth=guest)
        shown = owner['turn_states'][caster.id]['pending_spell_reaction']
        assert shown['type'] == shown['trigger'] == BARDIC_CHECK
        assert shown['caster_id'] == 'target' and shown['reactor_id'] == caster.id
        assert shown['pending_reaction_id'] == raw_prompt['pending_reaction_id']
        assert shown['check_roll'] == {'d20': d20, 'rolls': [d20], 'modifier': 3,
                                      'feature_bonus': 0, 'total': d20 + 3}
        assert not {'dc', 'success', 'outcome'}.intersection(shown)
        assert not {'dc', 'success', 'outcome'}.intersection(shown['check_roll'])
        option, = [item for item in shown['options'] if item['type'] == BARDIC_CHECK]
        assert option['inspiration_die'] == 'd6'
        assert shown['pending_reaction_id'] not in str(stranger) and BARDIC_CHECK not in str(stranger)
        assert await http('same-paid-counter-while-bardic', '/reaction', counter) == paid
        still_root = await http('same-root-while-bardic', '/spell-confirm', confirmation)
        assert still_root['pending_save'] and not counter_events(still_root, caster.id)
        decision = choice(caster, combat, shown, BARDIC_CHECK if use else 'decline')
        if case == 'die-changes-outcome':
            await http('giver-cannot-choose-holders-die', '/reaction', decision, auth=guest, status=403)
            await http('stale-check-id', '/reaction', {**decision, 'pending_reaction_id': str(uuid4())}, status=409)
            await http('wrong-original-target', '/reaction', {**decision, 'target_id': bard.id}, status=409)
            await http('changed-original-counter-ring', '/reaction', {**counter, 'spell_slot_level': 4}, status=409)
            await http('forged-client-die', '/reaction', {**decision, 'bardic_inspiration_roll': 6}, status=422)
            await http('extra-slot-cannot-be-paid', '/reaction', {**decision, 'spell_slot_level': 3}, status=422)
        assert await state() == paid_state and rolls == initial_dice
        done = await http('actual-bardic-choice', '/reaction', decision)
    else:
        assert not paid['pending_save'] and not raw_prompt
        done = paid

    terminal = await state()
    if decision:
        origin(session, combat, f"reaction:{decision['pending_reaction_id']}", caster.id,
               reaction_command_payload(ReactionRequest(**decision)))
    assert not done['pending_save'] and not windows(session)
    assert caster.spell_slots == expected_slots and session.game_state['enemies'][0]['spell_slots'] == {'4th': 0}
    assert session.game_state['enemies'][0]['hp_current'] == 100 - damage and done['damage'] == damage
    assert not get_turn_state(combat, caster.id).get('pending_spell_reaction') and rolls == final_dice
    assert get_bardic_inspiration_die(caster) == ('d6' if inspired and not use else None)
    if inspired:
        assert bard.class_resources['bardic_inspiration_remaining'] == 0
    result, = counter_events(done, caster.id)
    assert result['automatic'] is (slot == 4)
    assert (result['dc'], result['d20'], result['total'], result['success']) == (
        (None if slot == 4 else 14), d20, expected_total, bool(damage))
    if use:
        meta = result['bardic_inspiration']
        assert (meta['die'], meta['roll'], meta['total_before'], meta['total_after']) == (
            'd6', bardic_d6, d20 + 3, expected_total)
        assert meta['uses_remaining'] == 0 and meta['source_character_id'] == bard.id
    else:
        assert not result.get('bardic_inspiration')
    assert [event['slot_level'] for event in done['dice_result']['counterspell_events'] if event['kind'] == 'paid'] == [4, slot]
    origin(session, combat, f"reaction:{counter['pending_reaction_id']}", caster.id,
           reaction_command_payload(ReactionRequest(**counter)))
    origin(session, combat, f"spell-confirm:{confirmation['pending_spell_id']}", caster.id,
           SpellConfirmRequest(**confirmation).model_dump(exclude={'damage_values', 'bardic_inspiration_roll'}))

    if decision:
        await http('changed-terminal-bardic-choice', '/reaction', {**decision,
            'reaction_type': 'decline' if use else BARDIC_CHECK}, status=409)
        for index in (1, 2):
            assert await http(f'same-terminal-bardic-{index}', '/reaction', decision) == done
    parents = [await http(f'same-terminal-root-{index}', '/spell-confirm', confirmation) for index in (1, 2)]
    assert parents[0] == parents[1] and not parents[0]['pending_save'] and parents[0]['damage'] == damage
    parents = [await http(f'same-terminal-paid-counter-{index}', '/reaction', counter) for index in (1, 2)]
    assert parents[0] == parents[1] and not parents[0]['pending_save'] and parents[0]['damage'] == damage
    assert counter_events(parents[0], caster.id) == [result]
    assert await http('same-original-proposal', '/spell-roll', root_body) == proposed
    assert await state() == terminal and rolls == final_dice
    capture(f'{case}-final', {'hp': session.game_state['enemies'][0]['hp_current'], 'dice': rolls,
        'resolved': result, 'player_slots': caster.spell_slots,
        'enemy_slots': session.game_state['enemies'][0]['spell_slots'],
        'inspiration_die': get_bardic_inspiration_die(caster), 'grant_was_native': grant is not None})
