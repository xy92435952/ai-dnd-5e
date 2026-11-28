"""Keep a dragged hostile's original fall open for an eligible backup caster."""

from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_ai_ordinary_dragged_feather_fall_267 import prepare_ai_drag
from tests.integration.test_enemy_dragged_feather_fall_262 import prepare_enemy_drag, request, snapshot
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, CARRIER_DROP, PASSENGER_DROP


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]


def enemy(battle, identity):
    return next(row for row in battle.session.game_state['enemies'] if row['id'] == identity)


@pytest.mark.parametrize('source,ending,steps,layout', [
    ('human', 'backup', 1, 'passenger'),
    ('ai', 'backup', 2, 'passenger'),
    ('human', 'no-slot', 1, 'passenger'),
    ('human', 'decline', 1, 'passenger'),
    ('ai', 'counterspell', 2, 'passenger'),
    ('human', 'automatic-first', 1, 'both'),
    ('ai', 'decline', 1, 'both'),
    ('human-dash', 'backup', 2, 'passenger'),
    ('ai-dash', 'backup', 2, 'passenger'),
])
async def test_dragged_hostile_keeps_its_paid_move_while_backup_feather_fall_is_attempted(
        client, db_session, authored_reaction_drop, monkeypatch, source, ending, steps, layout):
    fixture = authored_reaction_drop
    human, dashing = source.startswith('human'), source.endswith('-dash')
    alternate = fixture[6]
    if human:
        battle = await prepare_enemy_drag(db_session, fixture, 'counterspell', layout=layout, safe_steps=steps-1)
        path, actor, command, observer, plan = '/move', battle.guest, battle.move, battle.host, None
    else:
        battle, command, plan, observer = await prepare_ai_drag(
            db_session, fixture, monkeypatch, 'counterspell', layout=layout, steps=steps)
        path, actor = '/ai-turn', battle.host
    session, combat = battle.session, battle.combat
    target = battle.target_id
    backup_id = str(uuid4())
    backup_slots = int(ending != 'no-slot')
    backup_point = {'x': 2, 'y': 6, 'z': 20} if dashing and not human else {'x': 4, 'y': 9, 'z': 20}
    if dashing and not human:
        plan.return_value = {**plan.return_value, 'action_type': 'dash', 'target_id': backup_id}
    world = deepcopy(session.game_state)
    first_enemy, = world['enemies']
    world['enemies'].append({
        **deepcopy(first_enemy), 'id': backup_id, 'name': 'Backup ledge wizard',
        'conditions': [], 'condition_durations': {}, 'spell_slots': {'1st': 0, '2nd': backup_slots}})
    session.game_state = world
    combat.entity_positions = {**combat.entity_positions, backup_id: backup_point}
    combat.turn_order = [{'character_id': backup_id, 'name': 'Backup ledge wizard', 'is_enemy': True},
        *combat.turn_order]
    combat.current_turn_index += 1
    command['expected_turn_token'] = turn_token(combat)
    if human:
        states = deepcopy(combat.turn_states)
        states[battle.carrier.id].pop('disengaged', None)
        combat.turn_states = states
    further_choice = ending in {'decline', 'counterspell'}
    if further_choice:
        # Only the second observer's line to the falling caster is blocked.
        combat.grid_data = {**combat.grid_data, '3_8': 'wall'}
        combat.entity_positions = {**combat.entity_positions, alternate.id: {'x': 1, 'y': 10, 'z': 20}}
        alternate.char_class, alternate.level = 'Wizard', 5
        alternate.known_spells = alternate.prepared_spells = ['Counterspell']
        alternate.spell_slots = {'3rd': 1}
        if human:
            set_character_control(session, alternate, user_id=battle.carrier.user_id)
    if ending == 'automatic-first':
        set_character_control(session, battle.observer, user_id=None, policy='automatic')
    token = turn_token(combat)
    await db_session.commit()

    if dashing and human:
        saved_allowance = get_turn_state(combat, battle.carrier.id)
        original_allowance = saved_allowance['movement_max']
        dash_allowance = original_allowance + saved_allowance.get('base_movement_max', original_allowance)
        dash = {'request_id': str(uuid4()), 'combat_id': combat.id, 'expected_turn_token': token,
            'entity_id': battle.carrier.id, 'action_text': 'Dash'}
        dashed = await request(client, battle, '/action', actor, dash)
        assert dashed['action'] == 'dash'
        assert dashed['turn_state']['movement_max'] == dash_allowance

    opening = await request(client, battle, path, actor, command)
    await snapshot(db_session, battle)
    if ending != 'automatic-first':
        assert opening['pending_movement'] and opening['pending_counterspell']
        assert not opening.get('reaction_prompt')
        assert opening['entity_positions'][target] == PASSENGER_DROP
        window, = windows(session).values()
        assert (window.caster_id, window.reactor_id) == (target, battle.observer.id)
        fall = window.cast_state['fall_snapshot']['event']
        paid_request = movement_frame(combat, battle.carrier.id, 0)['request']
        assert enemy(battle, target)['spell_slots'] == {'1st': 0, '2nd': 1}
        assert enemy(battle, backup_id)['spell_slots'] == {'1st': 0, '2nd': backup_slots}
        assert battle.rolls == battle.original_rolls
        assert await request(client, battle, path, actor, command) == opening
        observer_board = await request(client, battle, '', observer)
        prompt = observer_board['turn_states'][battle.observer.id]['pending_spell_reaction']
        first = choice(battle.observer, combat, prompt, spell_slot_level=3)
        await request(client, battle, '/reaction', actor, first, status=403)
        first_reply = await request(client, battle, '/reaction', observer, first)
        await snapshot(db_session, battle)
        assert first_reply['reaction_effect']['outcome'] == 'countered'
        if further_choice:
            assert first_reply['pending_movement'] and first_reply['pending_counterspell'], (
                combat.entity_positions[target], enemy(battle, target)['hp_current'], battle.rolls)
            assert not first_reply.get('reaction_prompt')
            second_window, = windows(session).values()
            assert (second_window.caster_id, second_window.reactor_id) == (backup_id, alternate.id)
            assert second_window.cast_state['fall_snapshot']['event'] == fall
            assert second_window.turn_token == token == turn_token(combat)
            assert movement_frame(combat, battle.carrier.id, 0)['request'] == paid_request
            assert enemy(battle, backup_id)['spell_slots'] == {'1st': 0, '2nd': 0}
            assert battle.rolls == battle.original_rolls
            actor_view = await request(client, battle, '', actor)
            observer_view = await request(client, battle, '', observer)
            prompt = actor_view['turn_states'][alternate.id]['pending_spell_reaction']
            assert prompt['pending_reaction_id'] == second_window.reaction_id
            assert not observer_view['turn_states'][alternate.id].get('pending_spell_reaction')
            assert await request(client, battle, '/reaction', observer, first) == first_reply
            continued = await request(client, battle, path, actor, command)
            if not human:
                assert continued['reaction_prompt']['pending_reaction_id'] == second_window.reaction_id
            assert continued['pending_movement'] and continued['pending_counterspell']
            second = choice(alternate, combat, prompt, ending,
                **({'spell_slot_level': 3} if ending == 'counterspell' else {}))
            await request(client, battle, '/reaction', observer, second, status=403)
            await request(client, battle, '/reaction', actor, {**second, 'target_id': target}, status=409)
            second_reply = await request(client, battle, '/reaction', actor, second)
            assert second_reply['reaction_effect']['caster_id'] == backup_id
            assert second_reply['reaction_effect']['outcome'] == ('resolved' if ending == 'decline' else 'countered')
            await db_session.refresh(alternate)
            assert alternate.spell_slots == {'3rd': int(ending == 'decline')}
        await snapshot(db_session, battle)

    protected = ending not in {'no-slot', 'counterspell'}
    carrier_fell = layout == 'both'
    carrier_height = 0 if carrier_fell else 20
    target_height = 20 if protected else 0
    measured = (combat.entity_positions[target], enemy(battle, target)['hp_current'], enemy(battle, backup_id)['spell_slots'])
    assert measured == ({**PASSENGER_DROP, 'z': target_height}, 100 if protected else 93, {'1st': 0, '2nd': 0})
    assert bool(get_turn_state(combat, backup_id).get('reaction_used')) is bool(backup_slots)
    assert enemy(battle, target)['spell_slots'] == {'1st': 0, '2nd': 1}
    assert combat.entity_positions[backup_id] == backup_point and not windows(session)
    assert is_falling_under_protection(session, combat, target) is protected
    assert combat.entity_positions[battle.carrier.id] == {**CARRIER_DROP, 'z': carrier_height}
    assert battle.carrier.hp_current == (23 if carrier_fell else 30)
    assert battle.rolls[len(battle.original_rolls):] == ACTUAL_FALL_DICE * (int(not protected) + int(carrier_fell))
    assert battle.observer.spell_slots == {'3rd': 0}
    terminal = await request(client, battle, path, actor, command)
    final = await snapshot(db_session, battle)
    assert not terminal['pending_movement'] and terminal['movement_stop']['reason'] == 'fall'
    assert get_turn_state(combat, battle.carrier.id)['movement_used'] == 2 * steps
    if dashing:
        state = get_turn_state(combat, battle.carrier.id)
        assert state['action_used'] and state['movement_max'] == (dash_allowance if human else 24)
        if human:
            assert await request(client, battle, '/action', actor, dash) == dashed
    drag, = terminal['grapple_drag']['targets']
    assert (drag['target_id'], drag['steps'], drag['distance_ft']) == (target, steps, 5 * steps)
    assert terminal['entity_positions'][target]['z'] == target_height
    if plan is not None:
        plan.assert_awaited_once()
    if ending != 'automatic-first':
        old = await request(client, battle, '/reaction', observer, first)
        assert (old['reaction_effect']['outcome'], old['pending_movement'], old['pending_counterspell']) == (
            'countered', False, False)
        if further_choice:
            assert await request(client, battle, '/reaction', actor, second) == second_reply
        else:
            assert old == first_reply
    assert await request(client, battle, path, actor, command) == terminal
    assert await snapshot(db_session, battle) == final
