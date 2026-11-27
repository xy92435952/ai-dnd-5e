"""All long-check participants choose against the same concealed result."""
import pytest

from services.bardic_inspiration_service import get_bardic_inspiration_die
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, setup
from tests.integration.test_long_casting_player import start
from tests.integration.test_long_counterspell_bardic_check_214 import ability, give_bardic_die
from tests.integration.test_long_counterspell_cutting_words_215 import CHECK, observer
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_long_paid_check_gives_blind_bardic_then_two_legal_cutting_choices(
        client, db_session, fighter_battle, recorded_dice):
    db = db_session
    session, wizard, combat, headers = await setup(db, fighter_battle, enemy_slots={'4th': 1})
    ability(wizard)
    await give_bardic_die(db, session, wizard, combat)
    first = await observer(db, session, wizard)
    second = await observer(db, session, wizard)
    session.game_state = {**session.game_state, 'companion_ids': [first.id, second.id]}
    combat.entity_positions = {**combat.entity_positions, first.id: {'x': 5, 'y': 6}, second.id: {'x': 5, 'y': 7}}
    combat.turn_order = [*combat.turn_order, {'character_id': first.id, 'is_player': True},
        {'character_id': second.id, 'is_player': True}]
    await db.commit()
    dice, rolls = recorded_dice
    dice(d20=[9], damage=[6, 3, 4])
    origin, begun = await start(client, session, wizard, headers)
    endpoint = f'/game/combat/{session.id}/reaction'
    initial = await prompt(client, session, wizard, headers)
    paid = choice(wizard, combat, initial, spell_slot_level=3)
    assert (await request(client, 'joint-long-paid', endpoint, headers, paid))['awaiting_reaction']
    expected_rolls = [(20, 9)]
    base_roll = {'d20': 9, 'rolls': [9], 'modifier': 3, 'feature_bonus': 0, 'total': 12}
    seats = ((wizard, 'bardic_counterspell_check', 6), (first, CHECK, 3), (second, CHECK, 4))
    trigger_ids = {initial['pending_reaction_id']}
    for index, (actor, kind, value) in enumerate(seats):
        pending = await prompt(client, session, actor, headers)
        assert pending['type'] == kind
        assert pending['check_roll'] == base_roll and pending['pending_reaction_id'] not in trigger_ids
        trigger_ids.add(pending['pending_reaction_id'])
        command = choice(actor, combat, pending, kind)
        answer = await request(client, f'joint-long-choice-{index}', endpoint, headers, command)
        assert answer == await request(client, f'joint-long-choice-{index}-replay', endpoint, headers, command)
        expected_rolls += [(6, value)]
        assert rolls == expected_rolls
        if index < 2:
            assert answer['awaiting_reaction'] and 'counterspell_check' not in answer
            await db.refresh(session)
            casting = read_gameplay_state(session).adjudication.long_castings[begun['casting_id']]
            assert len(casting.counter_window.stack) == 3
        assert pending['target_id'] == wizard.id
    assert answer['phase'] == 'casting' and not answer['awaiting_reaction']
    check = answer['counterspell_check']
    assert check['d20'] == 9 and check['total'] == 14 and check['success']
    assert check['bardic_inspiration']['roll'] == 6
    assert [cut['roll'] for cut in check['cutting_words']] == [3, 4] and check['cutting_words_reduction'] == 4
    done = await request(client, 'joint-long-origin', f'/game/sessions/{session.id}/casting/start', headers, origin)
    assert done['phase'] == 'casting' and not done['awaiting_reaction']
    await db.refresh(wizard)
    await db.refresh(combat)
    assert wizard.spell_slots == {'3rd': 1, '4th': 1} and get_bardic_inspiration_die(wizard) is None
    for actor in (first, second):
        await db.refresh(actor)
        assert actor.class_resources['bardic_inspiration_remaining'] == 1
        assert get_turn_state(combat, actor.id)['reaction_used']
