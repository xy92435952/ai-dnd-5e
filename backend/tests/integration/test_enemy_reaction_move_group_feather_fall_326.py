"""One hostile spell can protect two creatures entering ledges in the same reaction step."""
from copy import deepcopy

import pytest

from models import Module
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.game_combat_setup_service import _authored_battlefield
from services.instant_counterspell_service import windows
from tests.integration import test_enemy_reaction_dragged_feather_fall_263 as active
from tests.integration.test_enemy_ally_reaction_dragged_feather_fall_276 import _add_rescuers
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]
SECOND = 'second-hostile-reaction-passenger-326'
SECOND_EDGE = {'x': 4, 'y': 5, 'z': 20}


async def place_second_passenger(db, fixture, edge):
    _, session, combat, _, carrier, _, _, _, _, queues, _ = fixture
    module = await db.get(Module, session.module_id)
    parsed = deepcopy(module.parsed_content)
    cells = parsed['scenes'][0]['battlefield']['cells']
    original = next(cell for cell in cells if (cell['x'], cell['y']) == (4, 7))
    cells.append({**original, 'x': edge['x'], 'y': edge['y'], 'label': 'Second passenger ledge'})
    module.parsed_content = parsed
    combat.grid_data = {**combat.grid_data, **_authored_battlefield(module, session.game_state)}
    first = session.game_state['enemies'][0]
    second = {**deepcopy(first), 'id': SECOND, 'name': 'Other dragged guard',
        'conditions': ['grappled'], 'condition_durations': {'grappled': {'source_id': carrier.id}},
        'spell_slots': {'1st': 0, '2nd': 0}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], second]}
    combat.entity_positions = {**combat.entity_positions, SECOND: {**edge, 'x': edge['x'] + 1}}
    combat.turn_order = [*combat.turn_order, {'character_id': SECOND, 'name': second['name'],
        'initiative': 0, 'is_enemy': True, 'is_player': False}]
    if edge != SECOND_EDGE:
        combat.turn_states = {**combat.turn_states, SECOND: {'reaction_used': True}}
    queues[6].extend(value for _, value in active.ACTUAL_FALL_DICE)
    await db.commit()


@pytest.mark.parametrize('mode', ['rescue', 'empty', 'allow', 'counter', 'range'])
async def test_a_hostile_caster_can_protect_both_dragged_reaction_passengers(
        client, db_session, authored_reaction_drop, monkeypatch, mode):
    start_move = active.start_reaction_move
    rescuers = []
    second_edge = {**SECOND_EDGE, 'x': 5} if mode == 'range' else SECOND_EDGE
    rule = {'slots': (0, int(mode != 'empty'))}
    if mode == 'range':
        rule['offset'] = (13, 0)  # 65 feet to the first ledge and 60 feet to the second.

    async def setup(client, fixture):
        rescuers.extend(await _add_rescuers(db_session, fixture, (rule,), active.PASSENGER_DROP))
        await place_second_passenger(db_session, fixture, second_edge)
        return await start_move(client, fixture)

    monkeypatch.setattr(active, 'start_reaction_move', setup)
    observed = mode in {'allow', 'counter'}
    battle = await active.start_battle(db_session, client, authored_reaction_drop,
        slot=False, observes=observed)
    ally, = rescuers
    await active.snapshot(db_session, battle)
    target_ids = {battle.hostile_id, SECOND}
    if observed:
        assert battle.opened['pending_counterspell'] and not battle.opened.get('reaction_prompt')
        assert sorted(battle.rolls[len(battle.original_rolls):]) == sorted(active.ATTACK_DICE)
        window, = windows(battle.session).values()
        assert (window.caster_id, window.reactor_id, window.stack[0].spell_level) == (ally, battle.observer.id, 2)
        assert set(window.cast_state['payment']['target_ids']) == target_ids
        for target, position in ((battle.hostile_id, active.PASSENGER_DROP), (SECOND, second_edge)):
            assert battle.combat.entity_positions[target] == position
        assert_ally(battle, ally, {'1st': 0, '2nd': 0}, reacted=True)
        board = await active.native(client, battle.url, '', battle.host)
        hidden = await active.native(client, battle.url, '', battle.guest)
        assert not hidden['turn_states'].get(battle.observer.id, {}).get('pending_spell_reaction')
        prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
        decision = choice(battle.observer, battle.combat, prompt,
            'counterspell' if mode == 'counter' else 'decline',
            **({'spell_slot_level': 3} if mode == 'counter' else {}))
        await active.native(client, battle.url, '/reaction', battle.guest, decision, status=403)
        saved = await active.snapshot(db_session, battle)
        assert await active.assert_replays(client, battle, pending=True) == battle.opened
        assert await active.snapshot(db_session, battle) == saved
        if mode == 'counter':
            original_positions = battle.combat.entity_positions
            battle.combat.entity_positions = {**original_positions, SECOND: {**second_edge, 'x': 3}}
            await db_session.commit()
            await active.native(client, battle.url, '/reaction', battle.host, decision, status=409)
            await active.snapshot(db_session, battle)
            assert battle.observer.spell_slots == {'3rd': 1}
            assert sorted(battle.rolls[len(battle.original_rolls):]) == sorted(active.ATTACK_DICE)
            battle.combat.entity_positions = original_positions
            await db_session.commit()
            assert await active.snapshot(db_session, battle) == saved
        answer = await active.native(client, battle.url, '/reaction', battle.host, decision)
        assert set(answer['reaction_effect']['target_ids']) == target_ids
        assert answer['reaction_effect']['outcome'] == ('countered' if mode == 'counter' else 'resolved')
        if mode == 'allow':
            assert all(name in answer['narration'] for name in answer['reaction_effect']['target_names'])
        assert await active.native(client, battle.url, '/reaction', battle.host, decision) == answer

    settled = await active.snapshot(db_session, battle)
    protected_ids = target_ids if mode in {'rescue', 'allow'} else {SECOND} if mode == 'range' else set()
    for identity, point, hp in ((battle.hostile_id, active.PASSENGER_DROP, 85), (SECOND, second_edge, 100)):
        protected = identity in protected_ids
        target = next(row for row in battle.session.game_state['enemies'] if row['id'] == identity)
        assert (battle.combat.entity_positions[identity], target['hp_current']) == (
            {**point, 'z': 20 if protected else 0}, hp if protected else hp - 7)
        assert is_falling_under_protection(battle.session, battle.combat, identity) is protected
        assert bool(get_turn_state(battle.combat, identity).get('reaction_used')) is (mode == 'range' and identity == SECOND)
    assert_ally(battle, ally, {'1st': 0, '2nd': 0}, reacted=mode != 'empty')
    assert not windows(battle.session)
    assert battle.observer.spell_slots == ({'3rd': int(mode != 'counter')} if observed else {})
    restored = await active.assert_replays(client, battle, pending=False)
    active.assert_movement(battle, restored, pending=False)
    damage = {row['target_id']: row for row in restored['reaction_effect']['hazards']
        if row.get('trigger') == 'fall_damage'}
    assert set(damage) == target_ids
    for identity, row in damage.items():
        if identity in protected_ids:
            assert row['protected'] and row.get('final_damage', 0) == 0
            assert set(row['feather_fall']['target_ids']) == protected_ids and row['feather_fall']['caster_id'] == ally
        else:
            assert row['final_damage'] == 7
    assert await active.snapshot(db_session, battle) == settled
    assert battle.rolls[len(battle.original_rolls):] == active.ATTACK_DICE + (
        active.ACTUAL_FALL_DICE * (2 - len(protected_ids)))
