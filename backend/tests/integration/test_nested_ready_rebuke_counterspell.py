"""Released Ready spells retain nested movement and return-command roots."""
from copy import deepcopy

import pytest

from services.combat_ready_action_service import build_ready_spell_payload
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_banishment_return_hazards import turn_hazard_battle, hazard_battle  # noqa: F401
from tests.integration import test_nested_movement_rebuke_counterspell as nested
from tests.integration import test_return_rebuke_counterspell as arrival

pytestmark = pytest.mark.integration


async def replace_weapon(db, session, combat, source, ward):
    ready = build_ready_spell_payload(actor_id=source, actor_name='Prepared mage', target_id=ward.id,
        target_name=ward.name, spell_name='魔法飞弹', spell_level=1,
        slot_already_consumed=True, slot_key='1st', slots_remaining=1)
    enemies = list({e['id']: deepcopy(e) for e in session.game_state['enemies']}.values())
    enemy = next(e for e in enemies if e['id'] == source)
    enemy.update(known_spells=['Magic Missile'], spell_slots={'1st': 1}, level=7,
        concentration=ready['concentration_spell_name'])
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_states = {**combat.turn_states, source: {'ready_action': ready}}
    await db.commit()


@pytest.fixture
def ready_parent_battle(request):
    return request.getfixturevalue(request.param)


@pytest.mark.parametrize('ready_parent_battle,kind,reenter', [
    ('maneuver_battle', 'reaction', False), ('maneuver_battle', 'normal', False),
    ('maneuver_battle', 'maneuver', False), ('maneuver_battle', 'normal', True),
    ('pushing_battle', 'pushing', False), ('pushing_battle', 'pushing', True)], indirect=['ready_parent_battle'])
async def test_ready_spell_rebuke_returns_through_every_movement_parent(client, db_session, ready_parent_battle,
        combat_server_dice, monkeypatch, kind, reenter):
    weapon, push = nested.arm_passenger_ready_weapon, nested.arm_ready
    async def arm_weapon(db, fixture, ward, source):
        await weapon(db, fixture, ward, source)
        await replace_weapon(db, fixture[0], fixture[1], source, ward)
    async def arm_push(db, fixture, *, target):
        await push(db, fixture, target=target)
        await replace_weapon(db, fixture[0], fixture[1], 'archer', target)
    monkeypatch.setattr(nested, 'arm_passenger_ready_weapon', arm_weapon)
    monkeypatch.setattr(nested, 'arm_ready', arm_push)
    await nested.test_nested_rebuke_returns_to_original_root_once(client, db_session, ready_parent_battle,
        combat_server_dice, monkeypatch, kind, reenter, 'counterspell')


@pytest.mark.parametrize('root', ['turn', 'command'])
async def test_ready_spell_rebuke_returns_to_banishment_command(client, db_session, turn_hazard_battle,
        combat_server_dice, monkeypatch, root):
    prepare, setup = arrival.prepare, arrival.setup
    async def arm_return(db, fixture):
        s, hero, ward, combat, _, _ = fixture
        # The arrival helper copies this entry onto the enemy before releasing.
        ready = build_ready_spell_payload(actor_id=hero.id, actor_name='Prepared mage', target_id=ward.id,
            target_name=ward.name, spell_name='魔法飞弹', spell_level=1,
            slot_already_consumed=True, slot_key='1st', slots_remaining=1)
        combat.turn_states = {**combat.turn_states, hero.id: {'ready_action': ready}}
        enemies = deepcopy(s.game_state['enemies'])
        enemies[0].update(known_spells=['Magic Missile'], spell_slots={'1st': 1}, level=7,
            concentration=ready['concentration_spell_name'])
        s.game_state = {**s.game_state, 'enemies': enemies}
        await db.commit()
    async def turn(db, fixture):
        result = await prepare(db, fixture)
        await arm_return(db, fixture)
        return result
    async def command(db, fixture, *args):
        result = await setup(db, fixture, *args)
        await arm_return(db, fixture)
        return result
    monkeypatch.setattr(arrival, 'prepare', turn)
    monkeypatch.setattr(arrival, 'setup', command)
    await arrival.test_arrival_finishes_once_after_rebuke_counter(client, db_session, turn_hazard_battle,
        combat_server_dice, root, 'counterspell')
