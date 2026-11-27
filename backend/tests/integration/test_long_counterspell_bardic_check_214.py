"""Real Mending interruption stacks retain the paid lower-slot check and its receipt."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState, GameLog
from services.bardic_inspiration_service import get_bardic_inspiration_die
from services.combat_class_feature_service import resolve_combat_class_feature
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_exploration_counterspell import pair, response_choice  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, setup
from tests.integration.test_long_casting_player import player_cast, start, view  # noqa: F401
from tests.integration.test_mending_executor import broken, world_tick
from tests.integration.test_mending_targets import companion
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
CHECK = 'bardic_counterspell_check'


async def give_bardic_die(db, session, wizard, combat):
    bard = await companion(db, session, wizard)
    bard.char_class, bard.level = 'Bard', 1
    bard.derived = calc_derived('Bard', 1, bard.ability_scores)
    bard.class_resources = {'bardic_inspiration_remaining': 1}
    resolve_combat_class_feature(feature='bardic_inspiration', player=bard, player_id=bard.id,
        combat=combat, turn_state=get_turn_state(combat, bard.id), combat_service=None, roll_dice_fn=None,
        target=wizard, target_id=wizard.id)
    assert bard.class_resources['bardic_inspiration_remaining'] == 0
    assert get_bardic_inspiration_die(wizard) == 'd6'


def ability(wizard):
    wizard.ability_scores = {**wizard.ability_scores, 'int': 16}
    wizard.derived = calc_derived('Wizard', 7, wizard.ability_scores)


async def check_event(db, session):
    findings = (await db.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    events, = [entry.dice_result['events'] for entry in findings
        if (entry.dice_result or {}).get('type') == 'long_casting_counterspell']
    settled, = [event for event in events if event['kind'] == 'resolved' and event['d20'] is not None]
    assert len([event for event in events if event['kind'] == 'paid']) == 2
    return settled


@pytest.mark.parametrize(('inspired', 'slot', 'use'), [
    (True, 3, True), (True, 3, False), (False, 3, False), (True, 4, False),
], ids=['inspired-use', 'inspired-decline', 'no-grant', 'automatic-with-grant'])
async def test_combat_mending_counterspell_paid_check(
        client, db_session, fighter_battle, recorded_dice, inspired, slot, use):
    db = db_session
    session, wizard, combat, headers = await setup(db, fighter_battle, enemy_slots={'3rd': 0, '4th': 1})
    ability(wizard)
    if inspired:
        await give_bardic_die(db, session, wizard, combat)
    await db.commit()
    dice, rolls = recorded_dice
    dice(d20=[9] if slot == 3 else [], damage=[2] if use else [])
    initial_slots = deepcopy(wizard.spell_slots)
    origin, first = await start(client, session, wizard, headers)
    assert first['awaiting_reaction'] and first['credited_rounds'] == 1
    original = await prompt(client, session, wizard, headers)
    assert original['spell_level'] == 4 and original['caster_id'] == 'target' and not rolls
    endpoint = f'/game/combat/{session.id}/reaction'
    paid = choice(wizard, combat, original, spell_slot_level=slot)
    label = f'combat-{inspired}-{slot}-{use}'
    opening = await request(client, f'{label}-pay', endpoint, headers, paid)
    assert await request(client, f'{label}-pay-replay', endpoint, headers, paid) == opening
    await db.refresh(wizard)
    await db.refresh(session)
    await db.refresh(combat)
    initial_slots['3rd' if slot == 3 else '4th'] -= 1
    assert wizard.spell_slots == initial_slots
    assert session.game_state['enemies'][0]['spell_slots']['4th'] == 0
    assert get_turn_state(combat, wizard.id)['reaction_used'] and get_turn_state(combat, 'target')['reaction_used']
    assert get_bardic_inspiration_die(wizard) == ('d6' if inspired else None)
    assert rolls == ([(20, 9)] if slot == 3 else [])
    capture(f'{label}-after-pay', {'awaiting': opening['awaiting_reaction'], 'rolls': rolls, 'slots': wizard.spell_slots})
    if inspired and slot == 3:
        assert opening['awaiting_reaction'] and opening['phase'] == 'casting'
        stored = read_gameplay_state(session).adjudication.long_castings[first['casting_id']]
        assert len(stored.counter_window.stack) == 3
        assert not broken(wizard)[0].get('repaired')
        pending = await prompt(client, session, wizard, headers)
        assert pending == await prompt(client, session, wizard, headers)
        assert pending['type'] == CHECK and pending['caster_id'] == 'target'
        assert 'success' not in pending['check_roll'] and pending['check_roll']['total'] == 12
        assert pending['pending_reaction_id'] != original['pending_reaction_id']
        command = choice(wizard, combat, pending, CHECK if use else 'decline')
        await request(client, f'{label}-wrong-target', endpoint, headers,
            {**command, 'target_id': wizard.id}, status=409)
        assert rolls == [(20, 9)]
        closed = await request(client, f'{label}-resolve', endpoint, headers, command)
        assert await request(client, f'{label}-resolve-replay', endpoint, headers, command) == closed
        assert not closed['awaiting_reaction']
        assert closed['counterspell_check']['total'] == (14 if use else 12)
    else:
        assert not opening['awaiting_reaction']
        closed = opening
    expected_phase = 'casting' if use or slot == 4 else 'interrupted'
    assert closed['phase'] == expected_phase
    endpoint = f'/game/sessions/{session.id}/casting/start'
    terminal = await request(client, f'{label}-terminal-origin', endpoint, headers, origin)
    assert terminal == await request(client, f'{label}-terminal-origin-replay', endpoint, headers, origin)
    assert terminal['phase'] == expected_phase and not terminal['awaiting_reaction']
    await db.refresh(wizard)
    await db.refresh(session)
    assert wizard.spell_slots == initial_slots and world_tick(session) == 0
    assert get_bardic_inspiration_die(wizard) == ('d6' if inspired and not use else None)
    assert rolls == ([(20, 9)] if slot == 3 else []) + ([(6, 2)] if use else [])
    if slot == 3:
        resolved = await check_event(db, session)
        assert resolved['d20'] == 9 and resolved['success'] is use


@pytest.mark.parametrize('use', [True, False], ids=['inspired-use', 'inspired-decline'])
async def test_exploration_mending_counterspell_paid_check(client, db_session, pair, recorded_dice, use):
    db = db_session
    session, wizard, peer, headers = pair
    ability(wizard)
    await give_bardic_die(db, session, wizard, CombatState(turn_states={}))
    await db.commit()
    dice, rolls = recorded_dice
    dice(d20=[9], damage=[2] if use else [])
    origin, first = await start(client, session, wizard, headers)
    endpoint = f'/game/sessions/{session.id}/casting/reaction'
    label = f'world-{use}'
    enemy = await response_choice(client, session, peer, headers, slot=4)
    first_paid = await request(client, f'{label}-upper-counter', endpoint, headers, enemy)
    assert first_paid['awaiting_reaction']
    paid = await response_choice(client, session, wizard, headers, slot=3)
    opening = await request(client, f'{label}-lower-counter', endpoint, headers, paid)
    assert opening == await request(client, f'{label}-lower-counter-replay', endpoint, headers, paid)
    await db.refresh(session)
    await db.refresh(wizard)
    await db.refresh(peer)
    assert wizard.spell_slots == {'3rd': 1, '4th': 1} and peer.spell_slots == {'3rd': 2, '4th': 0}
    assert world_tick(session) == 1 and set(budget(session).used) == {wizard.id, peer.id}
    assert rolls == [(20, 9)] and get_bardic_inspiration_die(wizard) == 'd6'
    capture(f'{label}-after-pay', {'awaiting': opening['awaiting_reaction'], 'rolls': rolls, 'slots': wizard.spell_slots})
    assert opening['awaiting_reaction'] and opening['credited_rounds'] == first['credited_rounds'] == 1
    assert not (await view(client, session, peer, headers))['reaction']
    pending = (await view(client, session, wizard, headers))['reaction']
    assert pending['type'] == CHECK and pending['target_id'] == peer.id and pending['check_roll']['total'] == 12
    command = {**paid, 'request_id': str(uuid4()), 'pending_reaction_id': pending['pending_reaction_id'],
        'reaction_type': CHECK if use else 'decline', 'spell_slot_level': None, 'target_id': peer.id}
    await request(client, f'{label}-wrong-target', endpoint, headers, {**command, 'target_id': wizard.id}, status=409)
    assert rolls == [(20, 9)]
    closed = await request(client, f'{label}-resolve', endpoint, headers, command)
    assert closed == await request(client, f'{label}-resolve-replay', endpoint, headers, command)
    phase = 'casting' if use else 'interrupted'
    assert closed['phase'] == phase and not closed['awaiting_reaction']
    terminal = await request(client, f'{label}-terminal-origin', f'/game/sessions/{session.id}/casting/start', headers, origin)
    assert terminal['phase'] == phase and not terminal['awaiting_reaction']
    await db.refresh(session)
    await db.refresh(wizard)
    assert world_tick(session) == 1 and wizard.spell_slots == {'3rd': 1, '4th': 1}
    assert get_bardic_inspiration_die(wizard) == (None if use else 'd6')
    assert rolls == [(20, 9)] + ([(6, 2)] if use else [])
    result = await check_event(db, session)
    assert result['d20'] == 9 and result['success'] is use
