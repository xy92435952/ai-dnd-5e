"""Native stale-resource projection and no-fee escape for a paid Counterspell."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.combat.schemas import ClassFeatureRequest, ReactionRequest, SpellConfirmRequest
from services.bardic_inspiration_service import get_bardic_inspiration_die
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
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


@pytest.mark.parametrize('case', ['revoked-grant', 'wrong-paid-fingerprint'])
async def test_invalidated_counterspell_bardic_check_never_presents_a_false_use(
        client, db_session, counter_battle, combat_turn_intent, recorded_dice, monkeypatch,
        case):
    slot, d20, bardic_d6, damage = 3, 9, None, 0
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

    assert paid['pending_save'] and raw_prompt['type'] == BARDIC_CHECK
    assert rolls == [(20, 9)]
    decision = choice(caster, combat, raw_prompt, BARDIC_CHECK)
    receipt_key = f"reaction:{counter['pending_reaction_id']}"
    fingerprint = combat_receipt(session, receipt_key).fingerprint
    if case == 'revoked-grant':
        caster.class_resources = {key: value for key, value in caster.class_resources.items()
                                  if key != 'bardic_inspiration'}
    else:
        editable = read_gameplay_state(session)
        editable.adjudication.combat_commands[receipt_key].fingerprint = '0' * 64
        write_gameplay_state(session, editable)
    await db_session.commit()
    invalid = await state()
    projected = {
        'snapshot': await http('projected-stale-snapshot', ''),
        'root': await http('projected-stale-confirm', '/spell-confirm', confirmation),
    }
    if case == 'revoked-grant':
        projected['paid'] = await http('projected-stale-paid-reaction', '/reaction', counter)
    else:
        await http('invalid-receipt-cannot-replay', '/reaction', counter, status=409)
    await http('unavailable-use-rejected', '/reaction', decision, status=409)
    decline = {**decision, 'reaction_type': 'decline'}
    if case == 'wrong-paid-fingerprint':
        await http('invalid-receipt-cannot-decline', '/reaction', decline, status=409)
    assert await state() == invalid and rolls == [(20, 9)]

    def visible_options(node):
        if isinstance(node, dict):
            if (node.get('type') == BARDIC_CHECK
                    and node.get('pending_reaction_id') == raw_prompt['pending_reaction_id']):
                yield {key: node.get(key) for key in ('options', 'available_reactions', 'can_decline')}
            for value in node.values():
                yield from visible_options(value)
        elif isinstance(node, list):
            for value in node:
                yield from visible_options(value)

    views = {surface: list(visible_options(payload)) for surface, payload in projected.items()}
    capture(f'{case}-option-projection', views)
    if case == 'wrong-paid-fingerprint':
        editable = read_gameplay_state(session)
        editable.adjudication.combat_commands[receipt_key].fingerprint = fingerprint
        write_gameplay_state(session, editable)
        await db_session.commit()
    done = await http('original-check-still-declinable', '/reaction', decline)
    _, _, _, final_rolls = await state()
    result, = counter_events(done, caster.id)
    assert not done['pending_save'] and done['damage'] == 0 and result['total'] == 12
    assert final_rolls == [(20, 9)] and not windows(session)
    assert caster.spell_slots == expected_slots
    assert get_bardic_inspiration_die(caster) == ('d6' if case == 'wrong-paid-fingerprint' else None)
    assert all(options and all(not item['options'] and not item['available_reactions'] and item['can_decline']
        for item in options) for options in views.values()), views
