"""Run a paid player Ready Thunderwave through the enemy's original AI move."""

from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from tests.integration import test_ready_thunderwave_enemy_tile_241 as ready
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import assert_public_response
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
TRIGGER = {'x': 7, 'y': 5, 'z': 20}
PUSH_ENTRY = {'x': 8, 'y': 5, 'z': 20}
LEDGE = {'x': 9, 'y': 5, 'z': 20}
WAVE_DICE = [(20, 1), (8, 4), (8, 4)]
FALL_DICE = [(6, 3), (6, 4)]


async def prepare_ledge(client, db, fixture, combat_turn_intent, monkeypatch, mode):
    session, combat, caster, observer, enemy_id, _, _, set_dice, _ = fixture
    original_request = ready.request

    async def place_ledge(client, label, url, headers, payload=None, *, status=200):
        if label == 'ready-wave-declaration':
            grid = deepcopy(combat.grid_data)
            grid.pop('9_5')
            grid['_authored_fall_cells'] = {'9_5': {
                'fall_from_z_ft': 20, 'landing_z_ft': 0, 'label': 'Twenty-foot ledge',
            }}
            combat.grid_data = grid
            combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 6, 'y': 5, 'z': 20},
                observer.id: {'x': 19, 'y': 5, 'z': 20}, enemy_id: PUSH_ENTRY.copy()}
            state = deepcopy(session.game_state)
            enemy, = state['enemies']
            enemy.update(known_spells=['Feather Fall'], prepared_spells=['Feather Fall'],
                equipment={'gear': ['Small Feather']}, spell_slots={
                    '1st': int(mode != 'exhausted'), '2nd': int(mode != 'exhausted'),
                })
            session.game_state = state
            set_dice(d20=[1], damage=[4, 4, 3, 4])
            await db.commit()
        return await original_request(client, label, url, headers, payload, status=status)

    monkeypatch.setattr(ready, 'request', place_ledge)
    monkeypatch.setattr(ready, 'TRIGGER_CELL', TRIGGER)
    return await ready.ready_wave_setup(client, db, fixture, combat_turn_intent, monkeypatch,
        trigger_rule='any_movement', mode=mode)


async def request(client, battle, path, headers, payload=None, *, status=200):
    result = await ready.request(client, path, battle.url + path, headers, payload, status=status)
    if status == 200:
        assert_public_response(result)
    return result


async def persisted(db, battle):
    for row in (battle.session, battle.combat, battle.caster, battle.observer):
        await db.refresh(row)
    logs = (await db.scalars(select(GameLog.id).where(
        GameLog.session_id == battle.session.id).order_by(GameLog.id))).all()
    return deepcopy((battle.session.game_state, battle.session.combat_revision,
        battle.combat.turn_states, battle.combat.entity_positions, battle.combat.current_turn_index,
        battle.caster.spell_slots, battle.caster.concentration, battle.observer.spell_slots,
        battle.draws, logs, battle.planner.await_count))


def assert_paid_wave(battle, result, *, height):
    assert result['actor_id'] == battle.caster.id and not result.get('actor_is_enemy')
    target, = result['target_results']
    assert (target['target_id'], target['save']['ability'], target['save']['d20'],
        target['save']['success'], target['damage']) == (battle.target, 'con', 1, False, 4)
    push = target['forced_movement']
    assert push['path'] == [PUSH_ENTRY, LEDGE] and push['distance_ft'] == 10
    assert push['to'] == {**LEDGE, 'z': height}
    if height == 0:
        fall, = push['hazards']
        assert (fall['trigger'], fall['rolled_damage'], fall['final_damage']) == ('fall_damage', 7, 7)
    caster_turn = get_turn_state(battle.combat, battle.caster.id)
    assert battle.caster.spell_slots == {'1st': 1}
    assert battle.caster.concentration is None and caster_turn['reaction_used']
    assert not caster_turn.get('ready_action')


def assert_fall(battle, *, height, hp, paid, protected, spare=1):
    enemy, = battle.session.game_state['enemies']
    assert battle.combat.entity_positions[enemy['id']] == {**LEDGE, 'z': height}
    assert (enemy['hp_current'], enemy['spell_slots']) == (hp, {'1st': 0, '2nd': spare})
    assert bool(get_turn_state(battle.combat, enemy['id']).get('reaction_used')) is paid
    assert is_falling_under_protection(battle.session, battle.combat, enemy['id']) is protected
    assert ('prone' in enemy.get('conditions', [])) is (height == 0)


async def assert_terminal_replays(client, db, battle):
    original = await request(client, battle, '/ai-turn', battle.host, battle.ai)
    assert not original.get('pending_movement') and not original.get('pending_counterspell')
    closed = await persisted(db, battle)
    assert await request(client, battle, '/ai-turn', battle.host, battle.ai) == original
    assert await request(client, battle, '/ready-action', battle.host, battle.declaration) == battle.declared
    release = await request(client, battle, '/reaction', battle.host, battle.release)
    assert not release.get('pending_movement') and not release.get('pending_counterspell')
    assert await request(client, battle, '/reaction', battle.host, battle.release) == release
    assert release.get('reaction_prompt') is None
    assert await persisted(db, battle) == closed
    assert battle.planner.await_count == 1
    result, = original['ready_action_results']
    assert not result.get('awaiting_damage')
    return result


@pytest.mark.parametrize('mode', ['automatic', 'exhausted'])
async def test_enemy_ai_move_ready_wave_automatic_pays_only_the_falling_creature(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, mode):
    battle = await prepare_ledge(client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, mode)
    await persisted(db_session, battle)
    paid = mode == 'automatic'
    assert_fall(battle, height=20 if paid else 0, hp=96 if paid else 89,
        paid=paid, protected=paid, spare=int(paid))
    terminal = await assert_terminal_replays(client, db_session, battle)
    assert_paid_wave(battle, terminal, height=20 if paid else 0)
    assert battle.draws == WAVE_DICE + ([] if paid else FALL_DICE)


@pytest.mark.parametrize('mode', ['decline', 'counter'])
async def test_enemy_ai_move_ready_wave_observer_restores_the_original_paid_commands(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, mode):
    battle = await prepare_ledge(client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, mode)
    waiting = await persisted(db_session, battle)
    assert battle.stage.get('pending_counterspell') and battle.stage.get('pending_movement'), {
        'target': battle.session.game_state['enemies'][0]['hp_current'], 'dice': battle.draws,
    }
    assert battle.stage.get('reaction_prompt') is None
    assert_fall(battle, height=20, hp=96, paid=True, protected=False)
    assert battle.draws == WAVE_DICE and battle.observer.spell_slots == {'3rd': 1}

    host = await request(client, battle, '', battle.host)
    guest = await request(client, battle, '', battle.guest)
    assert not host['turn_states'][battle.observer.id].get('pending_spell_reaction')
    prompt = guest['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert (prompt['spell_name'], prompt['spell_level'], prompt['caster_id']) == ('羽落术', 1, battle.target)
    assert any(option['type'] == 'counterspell' and option['spell_slot_level'] == 3
        for option in prompt['options'])

    ai = await request(client, battle, '/ai-turn', battle.host, battle.ai)
    assert ai.get('pending_movement') and ai.get('pending_counterspell')
    assert ai.get('reaction_prompt') is None
    assert await request(client, battle, '/ai-turn', battle.host, battle.ai) == ai
    assert await request(client, battle, '/reaction', battle.host, battle.release) == battle.stage
    assert await request(client, battle, '/ready-action', battle.host, battle.declaration) == battle.declared

    counters = mode == 'counter'
    answer = choice(battle.observer, battle.combat, prompt, 'counterspell' if counters else 'decline',
        **({'spell_slot_level': 3} if counters else {}))
    await request(client, battle, '/reaction', battle.host, answer, status=403)
    assert await persisted(db_session, battle) == waiting
    accepted = await request(client, battle, '/reaction', battle.guest, answer)
    assert accepted['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')
    assert not accepted.get('pending_movement') and not accepted.get('pending_counterspell')
    await db_session.refresh(battle.combat)
    await db_session.refresh(battle.observer)
    assert bool(get_turn_state(battle.combat, battle.observer.id).get('reaction_used')) is counters
    assert battle.observer.spell_slots == {'3rd': int(not counters)}

    terminal = await assert_terminal_replays(client, db_session, battle)
    assert_paid_wave(battle, terminal, height=0 if counters else 20)
    assert_fall(battle, height=0 if counters else 20, hp=89 if counters else 96,
        paid=True, protected=not counters)
    assert battle.observer.spell_slots == {'3rd': int(not counters)}
    assert battle.draws == WAVE_DICE + (FALL_DICE if counters else [])
    completed = await persisted(db_session, battle)
    assert await request(client, battle, '/reaction', battle.guest, answer) == accepted
    assert await persisted(db_session, battle) == completed
