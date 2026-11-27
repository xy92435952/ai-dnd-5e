"""Exercise allied Feather Fall through native Banishment return commands."""

from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services import ai_combat_agent
from services.character_control_service import set_character_control
from services.combat_banishment_return_ai_service import identity as ai_return_receipt_key
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.concentration_identity_service import end_concentration_identity
from services.instant_counterspell_service import windows
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber  # noqa: F401
from tests.integration.test_enemy_banishment_return_feather_fall_261 import (
    END, FALL_DICE, LEDGE, exact_replay, persisted, prepare_return, request,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
ALLY = 'banishment-return-rescuer-278'
OTHER = 'banishment-return-other-wizard-278'
ALLY_POSITION = {'x': 10, 'y': 5, 'z': 20}


def install_enemy(battle, identity, *, slots, position, spells=('Feather Fall',),
        prepared=None, material=True, reacted=False):
    world = deepcopy(battle.session.game_state)
    world['enemies'].append({
        **deepcopy(battle.enemy), 'id': identity, 'name': identity, 'hp_current': 100,
        'conditions': [], 'condition_durations': {}, 'class_resources': {},
        'spell_slots': slots, 'known_spells': list(spells),
        'prepared_spells': list(spells if prepared is None else prepared),
        'equipment': {'gear': ['Small Feather']} if material else {},
    })
    battle.session.game_state = world
    combat = battle.combat
    combat.entity_positions = {**combat.entity_positions, identity: position}
    combat.turn_order = [*combat.turn_order, {
        'character_id': identity, 'name': identity, 'initiative': 1,
        'is_enemy': True, 'is_player': False,
    }]
    combat.turn_states = {**combat.turn_states,
        identity: {**get_turn_state(combat, identity), 'reaction_used': reacted}}


async def origin(db, battle, source, combat_turn_intent, monkeypatch):
    if source == 'manual':
        await db.commit()
        return END, {'request_id': str(uuid4()), 'combat_id': battle.combat.id,
            'character_id': battle.caster.id}, None
    end_concentration_identity(battle.caster)
    if source == 'turn-start':
        await db.commit()
        return '/end-turn', await combat_turn_intent(battle.session.id), None
    set_character_control(battle.session, battle.caster, user_id=None)
    await db.commit()
    planner = AsyncMock(return_value={'action_type': 'dodge', '_planned': True, 'reason': 'Wait.'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', planner)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    return '/ai-turn', {'combat_id': battle.combat.id,
        'expected_turn_token': turn_token(battle.combat)}, planner


def assert_enemy(battle, identity, position, slots, *, paid):
    enemy = next(row for row in battle.session.game_state['enemies'] if row['id'] == identity)
    assert (battle.combat.entity_positions[identity], enemy['hp_current'], enemy['spell_slots']) == (
        position, 100, slots)
    assert bool(get_turn_state(battle.combat, identity).get('reaction_used')) is paid


def assert_return(battle, *, protected=False, waiting=False, self_paid=False):
    height = 20 if protected or waiting else 0
    measured = (battle.combat.entity_positions[battle.target], battle.enemy['hp_current'], battle.rolls)
    expected = ({**LEDGE, 'z': height}, 100 if height else 93,
        [(20, 1)] + ([] if height else FALL_DICE))
    assert measured == expected, ('Original return did not receive its admitted ally rescue', measured)
    assert battle.enemy['spell_slots'] == {'1st': 0, '2nd': int(self_paid)}
    assert bool(get_turn_state(battle.combat, battle.target).get('reaction_used')) is self_paid
    assert ('prone' in (battle.enemy.get('conditions') or [])) is (not height)
    assert is_falling_under_protection(battle.session, battle.combat, battle.target) is protected
    assert battle.caster.concentration is None and battle.caster.spell_slots == {'4th': 1}
    if waiting:
        assert battle.event['status'] != 'complete'
        assert battle.event['fall_wait']
    else:
        assert battle.event['status'] == 'complete'
        assert not windows(battle.session)


@pytest.mark.parametrize('source', ['manual', 'turn-start'])
@pytest.mark.parametrize('eligibility', ['one', 'two-at-60', 'no-slot', '65-feet', 'spent',
    'no-material', 'unprepared', 'self'])
async def test_enemy_ally_return_respects_eligibility_and_self_priority(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, source, eligibility):
    battle = await prepare_return(client, db_session, authentic_absorber,
        'automatic' if eligibility == 'self' else 'exhausted', start_observer_turn=source == 'turn-start')
    difference = {'two-at-60': 60, '65-feet': 65}.get(eligibility, 0)
    point = {**ALLY_POSITION, 'z': LEDGE['z'] + difference}
    slots = {'1st': int(eligibility not in {'no-slot', 'two-at-60'}),
        '2nd': int(eligibility == 'two-at-60')}
    install_enemy(battle, ALLY, slots=slots, position=point,
        reacted=eligibility == 'spent', material=eligibility != 'no-material',
        prepared=['Mage Armor'] if eligibility == 'unprepared' else None)
    if eligibility == 'self':
        combat = battle.combat
        order = list(combat.turn_order)
        entry = order.pop()
        target_index = next(i for i, actor in enumerate(order) if actor['character_id'] == battle.target)
        order.insert(target_index, entry)
        combat.turn_order = order
    path, command, _ = await origin(db_session, battle, source, combat_turn_intent, monkeypatch)
    result = await request(client, battle, path, battle.host, command)
    final = await persisted(db_session, battle)
    assert not result.get('reaction_prompt') and not result.get('pending_counterspell')
    used_ally = eligibility in {'one', 'two-at-60'}
    assert_return(battle, protected=used_ally or eligibility == 'self', self_paid=eligibility == 'self')
    assert_enemy(battle, ALLY, point, {key: 0 if used_ally else value for key, value in slots.items()},
        paid=used_ally or eligibility == 'spent')
    assert await exact_replay(client, battle, path, battle.host, command) == result
    assert await request(client, battle, '/spell-confirm', battle.host, battle.confirm) == battle.confirmed
    assert await persisted(db_session, battle) == final


@pytest.mark.parametrize(('source', 'decision'), [
    ('manual', 'decline'), ('manual', 'counterspell'), ('turn-start', 'decline'),
    ('turn-start', 'counterspell'), ('ai', 'counterspell'), ('manual', 'countered-by-enemy'),
])
async def test_original_return_and_reaction_replay_with_distinct_enemy_caster(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, source, decision):
    battle = await prepare_return(client, db_session, authentic_absorber,
        'counterspell', start_observer_turn=source != 'manual')
    world = deepcopy(battle.session.game_state)
    world['enemies'][0]['spell_slots'] = {'1st': 0, '2nd': 0}
    battle.session.game_state = world
    install_enemy(battle, ALLY, slots={'1st': 1, '2nd': 1}, position=ALLY_POSITION)
    nested = decision == 'countered-by-enemy'
    if nested:
        install_enemy(battle, OTHER, slots={'3rd': 1}, position={'x': 16, 'y': 5, 'z': 20},
            spells=('Counterspell',))
    path, command, planner = await origin(db_session, battle, source, combat_turn_intent, monkeypatch)
    opening = await request(client, battle, path, battle.host, command)
    saved = await persisted(db_session, battle)
    assert opening.get('pending_counterspell'), (
        'Admitted ally did not open the observer window', source, battle.enemy['hp_current'], battle.rolls)
    assert not opening.get('reaction_prompt')
    assert_return(battle, waiting=True)
    assert_enemy(battle, ALLY, ALLY_POSITION, {'1st': 0, '2nd': 1}, paid=True)
    event_id = battle.event['id']
    token = turn_token(battle.combat)
    window, = windows(battle.session).values()
    assert (window.caster_id, window.reactor_id) == (ALLY, battle.observer.id)
    assert window.pending_snapshot['target_id'] == battle.target
    assert (window.stack[0].spell_level, window.stack[0].side) == (1, 'enemy')
    assert not (await request(client, battle, '', battle.host))['turn_states'][battle.observer.id].get(
        'pending_spell_reaction')
    view = await request(client, battle, '', battle.guest)
    prompt = view['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert (prompt['spell_name'], prompt['caster_id'], prompt['hazard_target_id'], prompt['pending_reaction_id']) == (
        '羽落术', ALLY, battle.target, window.reaction_id)
    assert [item['spell_slot_level'] for item in prompt['options'] if item['type'] == 'counterspell'] == [3]
    casts = decision != 'decline'
    answer = choice(battle.observer, battle.combat, prompt, 'counterspell' if casts else 'decline',
        **({'spell_slot_level': 3} if casts else {}))
    await request(client, battle, '/reaction', battle.host, answer, expected=403)
    if casts:
        await request(client, battle, '/reaction', battle.guest, {**answer, 'target_id': battle.target}, expected=409)
    assert await exact_replay(client, battle, path, battle.host, command) == opening
    assert await persisted(db_session, battle) == saved

    result = await request(client, battle, '/reaction', battle.guest, answer)
    final = await persisted(db_session, battle)
    assert not result.get('reaction_prompt') and not result.get('pending_counterspell')
    effect = result['reaction_effect']
    assert (effect['caster_id'], effect['target_ids'], effect['slot_level_number'], effect['outcome']) == (
        ALLY, [battle.target], 1, 'countered' if decision == 'counterspell' else 'resolved')
    assert_return(battle, protected=decision != 'counterspell')
    assert_enemy(battle, ALLY, ALLY_POSITION, {'1st': 0, '2nd': 1}, paid=True)
    if nested:
        assert_enemy(battle, OTHER, {'x': 16, 'y': 5, 'z': 20}, {'3rd': 0}, paid=True)
    assert battle.event['id'] == event_id and turn_token(battle.combat) == token
    assert battle.observer.spell_slots == {'3rd': int(not casts)}
    assert bool(get_turn_state(battle.combat, battle.observer.id).get('reaction_used')) is casts
    terminal = await exact_replay(client, battle, path, battle.host, command)
    assert not terminal.get('reaction_prompt') and not terminal.get('pending_counterspell')
    assert await exact_replay(client, battle, '/reaction', battle.guest, answer) == result
    assert await request(client, battle, '/spell-confirm', battle.host, battle.confirm) == battle.confirmed
    assert await persisted(db_session, battle) == final
    if planner:
        planner.assert_awaited_once()


async def test_paid_ai_weapon_hit_checks_rescuer_on_original_replay(
        client, db_session, authentic_absorber, monkeypatch):
    battle = await prepare_return(client, db_session, authentic_absorber, 'counterspell')
    world = deepcopy(battle.session.game_state)
    world['enemies'][0]['spell_slots'] = {'1st': 0, '2nd': 0}
    attacker = 'banishment-breaking-attacker-278'
    world['enemies'].append({'id': attacker, 'name': attacker, 'hp_current': 100,
        'derived': {'hp_max': 100, 'ac': 10, 'attack_bonus': 5, 'damage_dice': '1d6',
            'damage_type': 'slashing'}, 'multiattack': 1, 'conditions': []})
    battle.session.game_state = world
    install_enemy(battle, ALLY, slots={'1st': 1}, position=ALLY_POSITION)
    combat = battle.combat
    combat.entity_positions = {**combat.entity_positions, attacker: {'x': 7, 'y': 5, 'z': 20}}
    combat.turn_order = [{'character_id': attacker, 'name': attacker, 'is_enemy': True,
        'is_player': False}, *combat.turn_order]
    combat.current_turn_index = 0
    planner = AsyncMock(return_value={'action_type': 'attack', 'target_id': battle.caster.id})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', planner)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    queue = authentic_absorber[-2]
    queue(d20=[15, 1], damage=[5])
    await db_session.commit()
    token = turn_token(combat)
    command = {'combat_id': combat.id, 'expected_turn_token': token, 'request_id': str(uuid4())}

    opening = await request(client, battle, '/ai-turn', battle.host, command)
    if not opening.get('pending_counterspell'):
        opening = await request(client, battle, '/ai-turn', battle.host, command)
    waiting = await persisted(db_session, battle)
    assert opening.get('pending_counterspell') and opening.get('ai_return'), (
        'AI weapon hit did not open the paid ally rescue', battle.enemy['hp_current'], battle.rolls)
    assert battle.caster.concentration is None and battle.caster.spell_slots == {'4th': 1}
    assert combat.entity_positions[battle.target] == LEDGE and battle.enemy['hp_current'] == 100
    assert_enemy(battle, ALLY, ALLY_POSITION, {'1st': 0}, paid=True)
    window, = windows(battle.session).values()
    assert window.caster_id == ALLY and window.pending_snapshot['target_id'] == battle.target
    assert window.cast_state['return_origin']['key'] == ai_return_receipt_key(combat.id, token)
    assert await exact_replay(client, battle, '/ai-turn', battle.host, command) == opening
    view = await request(client, battle, '', battle.guest)
    prompt = view['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == ALLY and prompt['hazard_target_id'] == battle.target
    answer = choice(battle.observer, combat, prompt, spell_slot_level=3)

    positions = deepcopy(combat.entity_positions)
    combat.entity_positions = {**positions, ALLY: {**ALLY_POSITION, 'y': ALLY_POSITION['y'] + 1}}
    await db_session.commit()
    changed = await persisted(db_session, battle)
    await request(client, battle, '/reaction', battle.guest, answer, expected=409)
    await request(client, battle, '/ai-turn', battle.host, command, expected=409)
    assert await persisted(db_session, battle) == changed

    combat.entity_positions = positions
    await db_session.commit()
    assert await persisted(db_session, battle) == waiting
    queue(d20=[], damage=[3, 4])
    result = await request(client, battle, '/reaction', battle.guest, answer)
    final = await persisted(db_session, battle)
    effect = result['reaction_effect']
    assert (effect['caster_id'], effect['target_ids'], effect['outcome']) == (ALLY, [battle.target], 'countered')
    assert combat.entity_positions[battle.target] == {**LEDGE, 'z': 0} and battle.enemy['hp_current'] == 93
    assert battle.rolls[-2:] == FALL_DICE
    assert_enemy(battle, ALLY, ALLY_POSITION, {'1st': 0}, paid=True)
    assert await exact_replay(client, battle, '/reaction', battle.guest, answer) == result
    assert await persisted(db_session, battle) == final
    planner.assert_awaited_once()
