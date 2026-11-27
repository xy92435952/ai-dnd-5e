"""Exercise a returned NPC's own Feather Fall through the native combat API."""

from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, CombatState, GameLog, Session
from services.combat_banishment_service import LEDGER_KEY
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_banishment_return_feather_fall_176 import assert_public
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
LEDGE = {'x': 8, 'y': 5, 'z': 20}
FALL_DICE = [(6, 3), (6, 4)]
END = '/concentration/end'


@dataclass
class Battle:
    session: Session
    combat: CombatState
    caster: Character
    observer: Character
    target: str
    host: dict
    guest: dict
    rolls: list
    confirm: dict
    confirmed: dict

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'

    @property
    def enemy(self):
        return next(row for row in self.session.game_state['enemies'] if row['id'] == self.target)

    @property
    def event(self):
        cast, = self.combat.grid_data[LEDGER_KEY]['casts'].values()
        return cast['targets'][self.target]['return_event']


async def request(client, battle, path, headers, body=None, *, expected=200):
    if body is None:
        response = await client.get(battle.url + path, headers=headers)
    else:
        response = await client.post(battle.url + path, headers=headers, json=body)
    assert response.status_code == expected, (path, response.status_code, response.json().get('detail'))
    result = response.json()
    if expected == 200:
        assert_public(result)
    return result


async def persisted(db, battle):
    for obj in (battle.session, battle.combat, battle.caster, battle.observer):
        await db.refresh(obj)
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == battle.session.id)
        .order_by(GameLog.id))).all()
    return deepcopy((battle.session.game_state, battle.session.combat_revision, battle.session.session_revision,
        battle.combat.turn_states, battle.combat.entity_positions, battle.combat.grid_data, turn_token(battle.combat),
        battle.caster.concentration, battle.caster.spell_slots, battle.observer.spell_slots, battle.rolls, logs))


async def prepare_return(client, db, fixture, mode, *, start_observer_turn=False):
    session, combat, caster, observer, target, host, guest, queue, rolls = fixture
    caster.level = 9
    caster.derived = calc_derived('Wizard', 9, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Banishment']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'4th': 2}
    if mode not in {'decline', 'counterspell'}:
        observer.known_spells = observer.prepared_spells = []
        observer.spell_slots = {}
    if start_observer_turn:
        by_id = {row['character_id']: row for row in combat.turn_order}
        combat.turn_order = [by_id[caster.id], by_id[observer.id], by_id[target]]
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 6, 'y': 5, 'z': 20},
        observer.id: {'x': 19, 'y': 5, 'z': 20}, target: LEDGE.copy()}
    combat.grid_data = {**combat.grid_data, '_authored_fall_cells': {'8_5': {
        'fall_from_z_ft': 20, 'landing_z_ft': 0, 'label': 'Twenty-foot return ledge',
    }}}
    state = deepcopy(session.game_state)
    enemy, = state['enemies']
    available = int(mode != 'exhausted')
    enemy.update(known_spells=['Feather Fall'], prepared_spells=['Feather Fall'],
        equipment={'gear': ['Small Feather']}, spell_slots={'1st': available, '2nd': available})
    session.game_state = state
    queue(d20=[1], damage=[3, 4])
    rolls.clear()
    await db.commit()

    battle = Battle(session, combat, caster, observer, target, host, guest, rolls, {}, {})
    declaration = {'request_id': str(uuid4()), 'combat_id': str(combat.id), 'caster_id': caster.id,
        'entity_id': caster.id, 'expected_turn_token': turn_token(combat), 'spell_name': '驱逐术',
        'spell_level': 4, 'target_id': target}
    opening = await request(client, battle, '/spell-roll', host, declaration)
    battle.confirm = {'pending_spell_id': opening['pending_spell_id']}
    battle.confirmed = await request(client, battle, '/spell-confirm', host, battle.confirm)
    await persisted(db, battle)
    assert session.combat_active and target not in combat.entity_positions
    assert caster.spell_slots == {'4th': 1} and caster.concentration == '驱逐术'
    assert battle.rolls == [(20, 1)]
    assert await request(client, battle, '/spell-confirm', host, battle.confirm) == battle.confirmed
    return battle


def assert_fall(battle, *, paid, protected, waiting=False):
    height = 20 if waiting or protected else 0
    assert battle.combat.entity_positions[battle.target] == {**LEDGE, 'z': height}
    assert battle.enemy['hp_current'] == (100 if height else 93)
    assert battle.enemy['spell_slots'] == {'1st': 0, '2nd': int(paid)}
    assert ('prone' in (battle.enemy.get('conditions') or [])) is (height == 0)
    assert bool(get_turn_state(battle.combat, battle.target).get('reaction_used')) is paid
    assert is_falling_under_protection(battle.session, battle.combat, battle.target) is protected
    assert battle.rolls == [(20, 1)] + ([] if height else FALL_DICE)
    assert battle.caster.concentration is None and battle.caster.spell_slots == {'4th': 1}
    assert battle.session.combat_active


async def exact_replay(client, battle, path, headers, command):
    first = await request(client, battle, path, headers, command)
    assert await request(client, battle, path, headers, command) == first
    return first


@pytest.mark.parametrize('mode', ['automatic', 'exhausted'])
async def test_native_returning_npc_pays_only_for_its_own_feather_fall(
        client, db_session, authentic_absorber, mode):
    battle = await prepare_return(client, db_session, authentic_absorber, mode)
    token = turn_token(battle.combat)
    command = {'request_id': str(uuid4()), 'combat_id': battle.combat.id, 'character_id': battle.caster.id}
    result = await request(client, battle, END, battle.host, command)
    assert result['concentration_ended'] and not result.get('reaction_prompt')
    final = await persisted(db_session, battle)
    protected = mode == 'automatic'
    assert_fall(battle, paid=protected, protected=protected)
    assert battle.event['status'] == 'complete'
    assert turn_token(battle.combat) == token
    assert await exact_replay(client, battle, END, battle.host, command) == result
    assert await exact_replay(client, battle, '/spell-confirm', battle.host, battle.confirm) == battle.confirmed
    assert await persisted(db_session, battle) == final


@pytest.mark.parametrize(('source', 'decision'), [
    ('manual', 'decline'), ('manual', 'counterspell'), ('turn-start', 'decline'),
])
async def test_native_returning_npc_preserves_original_command_through_guest_counterspell(
        client, db_session, authentic_absorber, combat_turn_intent, source, decision):
    turn_start = source == 'turn-start'
    battle = await prepare_return(client, db_session, authentic_absorber, decision, start_observer_turn=turn_start)
    if turn_start:
        # Recover a saved concentration loss through the real turn-start drain.
        battle.caster.concentration = None
        await db_session.commit()
        path = '/end-turn'
        command = await combat_turn_intent(battle.session.id)
    else:
        path = END
        command = {'request_id': str(uuid4()), 'combat_id': battle.combat.id, 'character_id': battle.caster.id}
    opening = await request(client, battle, path, battle.host, command)
    waiting = await persisted(db_session, battle)
    assert opening.get('pending_counterspell'), (source, decision, battle.enemy['hp_current'], battle.rolls)
    assert not opening.get('reaction_prompt')
    assert_fall(battle, paid=True, protected=False, waiting=True)
    old_event = battle.event['id']
    assert battle.event['status'] != 'complete'
    window, = windows(battle.session).values()
    assert window.caster_id == battle.target and window.reactor_id == battle.observer.id
    assert (window.stack[0].spell_level, window.stack[0].side) == (1, 'enemy')
    token = turn_token(battle.combat)
    if turn_start:
        assert battle.combat.turn_order[battle.combat.current_turn_index]['character_id'] == battle.observer.id
        assert battle.observer.id != battle.target

    foreign = await request(client, battle, '', battle.host)
    assert not foreign['turn_states'][battle.observer.id].get('pending_spell_reaction')
    observer_view = await request(client, battle, '', battle.guest)
    prompt = observer_view['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert (prompt['spell_name'], prompt['caster_id'], prompt['pending_reaction_id']) == (
        '羽落术', battle.target, window.reaction_id)
    options = [option['spell_slot_level'] for option in prompt['options'] if option['type'] == 'counterspell']
    assert options == [3]
    counters = decision == 'counterspell'
    answer = choice(battle.observer, battle.combat, prompt, decision, **({'spell_slot_level': 3} if counters else {}))
    await request(client, battle, '/reaction', battle.host, answer, expected=403)
    await request(client, battle, '/reaction', battle.guest, {**answer, 'target_id': battle.caster.id}, expected=409)
    assert await exact_replay(client, battle, path, battle.host, command) == opening
    assert await persisted(db_session, battle) == waiting

    result = await request(client, battle, '/reaction', battle.guest, answer)
    final = await persisted(db_session, battle)
    assert not result.get('reaction_prompt') and not result.get('pending_counterspell')
    assert result['reaction_effect']['outcome'] == ('countered' if counters else 'resolved')
    assert_fall(battle, paid=True, protected=not counters)
    assert battle.event['id'] == old_event and battle.event['status'] == 'complete'
    assert turn_token(battle.combat) == token
    assert battle.observer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(battle.combat, battle.observer.id).get('reaction_used')) is counters
    terminal = await exact_replay(client, battle, path, battle.host, command)
    assert not terminal.get('reaction_prompt') and not terminal.get('pending_counterspell')
    assert await exact_replay(client, battle, '/reaction', battle.guest, answer) == result
    assert await exact_replay(client, battle, '/spell-confirm', battle.host, battle.confirm) == battle.confirmed
    assert await persisted(db_session, battle) == final
