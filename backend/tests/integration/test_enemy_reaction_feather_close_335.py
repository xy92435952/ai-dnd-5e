"""Terminate each paid hostile Feather Fall receipt with its maneuver movement."""

from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import finish_combat_clock
from tests.integration import test_enemy_ai_auto_maneuver_dragged_feather_fall_266 as automatic
from tests.integration import test_enemy_reaction_dragged_feather_fall_263 as active
from tests.integration.test_authored_module_import import auth
from tests.integration.test_enemy_ally_reaction_dragged_feather_fall_276 import _start_active
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally, slots
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


async def _close(db, battle):
    positions = deepcopy(battle.combat.entity_positions)
    await finish_combat_clock(db, battle.session, battle.combat)
    assert movement_frame(battle.combat, battle.carrier.id, 0) is None
    assert not windows(battle.session)
    await db.delete(battle.combat)
    await db.commit()
    await db.refresh(battle.session)
    assert not battle.session.combat_active
    return positions, deepcopy(battle.session.game_state)


def _assert_terminal(receipts, positions):
    pending = ('reaction_prompt', 'pending_movement', 'pending_counterspell', 'pending_damage',
        'pending_defense', 'pending_save', 'pending_concentration', 'ai_turn_resumable')
    stale = []
    for label, result in receipts.items():
        assert result['combat_over'] and result.get('combat') is None
        assert result['entity_positions'] == positions
        stale.extend(f'{label}.{key}' for key in pending if result.get(key))
        move = result.get('reaction_movement_result') or (result.get('maneuver_effect') or {}).get('movement')
        assert move, label
        assert move['cost_ft'] == move['distance_ft'] == 5
        for path, part in (
            ('reaction_movement_result', result.get('reaction_movement_result')),
            ('dice_result.movement', (result.get('dice_result') or {}).get('movement')),
            ('maneuver_effect', result.get('maneuver_effect')),
            ('maneuver_effect.movement', (result.get('maneuver_effect') or {}).get('movement')),
        ):
            if not part:
                continue
            stale.extend(f'{label}.{path}.{key}' for key in pending if part.get(key))
            if path != 'maneuver_effect' and part.get('stop_reason') != 'combat_ended':
                stale.append(f'{label}.{path}.stop_reason={part.get("stop_reason")}')
    assert not stale, ', '.join(stale)


async def test_hostile_backup_feather_fall_closes_the_paid_maneuver_and_prior_counter(
        client, db_session, authored_reaction_drop, monkeypatch):
    watchers = []
    original_start = active.start_reaction_move

    async def install_backup_watcher(client, fixture):
        _, session, combat, _, _, observer, *_ = fixture
        user = User(id=str(uuid4()), username='reaction_close_backup_watcher', password_hash='unused')
        watcher = Character(id=str(uuid4()), user_id=user.id, session_id=session.id,
            name='Rear bridge observer', race='Human', char_class='Wizard', level=5,
            hp_current=30, ability_scores=dict(observer.ability_scores), derived=dict(observer.derived),
            proficient_saves=['int', 'wis'], known_spells=['Counterspell'], prepared_spells=['Counterspell'],
            spell_slots={'3rd': 1}, equipment={}, is_player=True)
        db_session.add_all([user, watcher])
        await db_session.flush()
        db_session.add(SessionMember(session_id=session.id, user_id=user.id, character_id=watcher.id, role='player'))
        set_character_control(session, watcher, user_id=user.id)
        combat.entity_positions = {**combat.entity_positions,
            watcher.id: {'x': 0, 'y': 10, 'z': 20}, observer.id: {'x': 15, 'y': 7, 'z': 20}}
        combat.grid_data = {**combat.grid_data, '3_8': 'wall'}
        combat.turn_order = [*combat.turn_order, {'character_id': watcher.id, 'name': watcher.name,
            'initiative': 0, 'is_player': True, 'is_enemy': False}]
        await db_session.commit()
        watchers.append((watcher, auth(user)))
        return await original_start(client, fixture)

    monkeypatch.setattr(active, 'start_reaction_move', install_backup_watcher)
    battle, (backup,) = await _start_active(db_session, client, authored_reaction_drop, monkeypatch,
        {'slots': (0, 1)}, self_cast=True, observes=True)
    (watcher, watcher_auth), = watchers
    await active.snapshot(db_session, battle)
    first, = windows(battle.session).values()
    assert (first.caster_id, first.reactor_id) == (battle.hostile_id, battle.observer.id)
    board = await active.native(client, battle.url, '', battle.host)
    original_prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    counter = choice(battle.observer, battle.combat, original_prompt, 'counterspell', spell_slot_level=3)
    original_counter = await active.native(client, battle.url, '/reaction', battle.host, counter)
    await active.snapshot(db_session, battle)
    successor, = windows(battle.session).values()
    assert (successor.caster_id, successor.reactor_id) == (backup, watcher.id)
    assert successor.cast_state['fall_snapshot']['event'] == first.cast_state['fall_snapshot']['event']
    assert original_counter['pending_counterspell'] and original_counter['reaction_effect']['outcome'] == 'countered'
    watcher_board = await active.native(client, battle.url, '', watcher_auth)
    assert watcher_board['turn_states'][watcher.id]['pending_spell_reaction']['caster_id'] == backup
    active.assert_movement(battle, battle.opened, pending=True)
    active.assert_enemy(battle, paid=True, landed=False, protected=False)
    assert_ally(battle, backup, slots(0, 0), reacted=True)
    assert get_turn_state(battle.combat, battle.observer.id)['reaction_used']
    assert not get_turn_state(battle.combat, watcher.id).get('reaction_used')

    positions, saved = await _close(db_session, battle)
    commands = {'damage': ('/damage-roll', battle.host, battle.damage),
        'move': ('/reaction', battle.guest, battle.move), 'counter': ('/reaction', battle.host, counter)}
    results = {label: await active.native(client, battle.url, *command) for label, command in commands.items()}
    for label, command in commands.items():
        assert await active.native(client, battle.url, *command) == results[label]
    assert results['damage']['total_damage'] == battle.damage_result['total_damage'] == 15
    assert results['damage']['maneuver_damage'] == battle.damage_result['maneuver_damage']
    assert results['counter']['reaction_effect'] == original_counter['reaction_effect']
    assert results['move']['reaction_effect']['path'] == [{'x': 4, 'y': 6}]
    assert results['move']['reaction_effect']['stop_reason'] == 'combat_ended'
    await db_session.refresh(battle.session)
    await db_session.refresh(watcher)
    assert battle.session.game_state == saved and battle.rolls == [*battle.original_rolls, *active.ATTACK_DICE]
    assert battle.hostile['hp_current'] == 85 and battle.hostile['spell_slots'] == slots(0, 1)
    assert battle.carrier.hp_current == 30 and battle.hero.class_resources['superiority_dice_remaining'] == 2
    assert battle.observer.spell_slots == {'3rd': 0} and watcher.spell_slots == {'3rd': 1}
    _assert_terminal(results, positions)


async def test_hostile_feather_fall_closes_the_original_automatic_ai_maneuver(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = await automatic.open_turn(db_session, client, authored_reaction_drop, monkeypatch, observes=True)
    await automatic.snapshot(db_session, battle)
    assert battle.opened['pending_counterspell'] and battle.opened['pending_movement']
    automatic.assert_movement(battle, battle.opened, waiting=True)
    automatic.assert_hostile(battle, slots=slots(0, 1), paid=True, landed=False, protected=False)
    window, = windows(battle.session).values()
    assert (window.caster_id, window.reactor_id) == (battle.hostile, battle.observer.id)

    positions, saved = await _close(db_session, battle)
    replay = await automatic.native(client, battle.url, '/ai-turn', battle.host, battle.command)
    assert await automatic.native(client, battle.url, '/ai-turn', battle.host, battle.command) == replay
    assert replay['damage'] == battle.opened['damage'] == 15
    assert replay['attack_result'] == battle.opened['attack_result']
    assert replay['maneuver_results'] == battle.opened['maneuver_results']
    await db_session.refresh(battle.session)
    assert battle.session.game_state == saved and battle.rolls == [*battle.initial, *automatic.ATTACK_DICE]
    assert battle.session.game_state['enemies'][0]['hp_current'] == 85
    assert battle.session.game_state['enemies'][0]['spell_slots'] == slots(0, 1)
    assert battle.attacker.class_resources['superiority_dice_remaining'] == 2
    assert battle.observer.spell_slots == {'3rd': 1} and battle.carrier.hp_current == 10
    battle.plan.assert_awaited_once()
    _assert_terminal({'ai-turn': replay}, positions)
