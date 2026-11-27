"""A Lore Bard can change the frozen check of a paid foe in a real Mending stack."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog
from schemas.gameplay import WorldEntity
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.exploration_counter_context import budget
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_exploration_counterspell import response_choice
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, setup
from tests.integration.test_long_casting_player import player_cast, start, view  # noqa: F401
from tests.integration.test_mending_executor import broken, world_tick
from tests.integration.test_mending_targets import companion, scene
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request as native_request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


CHECK = 'cutting_words_counterspell_check'
JUNIOR = '01-junior-counterer'
ROOM = 'mending-room'
pytestmark = pytest.mark.integration


def npc(actor_id, level, *, deafened=False):
    return {'id': actor_id, 'name': actor_id, 'source_monster_id': f'{actor_id}-body',
        'hp_current': 40, 'char_class': 'Wizard', 'level': 7,
        'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
        'spell_slots': {level: 1}, 'conditions': ['deafened'] if deafened else [],
        'equipment': {}, 'class_resources': {},
        'derived': {'ac': 10, 'hp_max': 40, 'spell_ability': 'int', 'ability_modifiers': {'int': 3}}}


async def observer(db, session, wizard):
    bard = await companion(db, session, wizard)
    bard.user_id, bard.is_player, bard.name = session.user_id, True, 'Lore observer'
    bard.char_class, bard.subclass, bard.level = 'Bard', 'Lore', 4
    bard.derived = calc_derived('Bard', 4, bard.ability_scores, 'Lore')
    bard.hp_current, bard.conditions, bard.equipment = 12, [], {}
    bard.known_spells = bard.prepared_spells = []
    bard.class_resources = {'bardic_inspiration_remaining': 2}
    session.game_state = {**session.game_state, 'companion_ids': [bard.id]}
    set_character_control(session, bard, user_id=session.user_id)
    return bard


async def casting_setup(db, mode, battle, world, deafened):
    if mode == 'combat':
        session, wizard, combat, headers = await setup(db, battle, enemy_slots={'4th': 1})
        senior = deepcopy(session.game_state['enemies'][0])
    else:
        session, wizard, headers = world
        wizard.level = 7
        wizard.derived = calc_derived('Wizard', 7, wizard.ability_scores)
        wizard.known_spells = wizard.prepared_spells = ['Counterspell']
        wizard.spell_slots = {'3rd': 2, '4th': 1}
        combat = None
        senior = npc('00-senior-counterer', '4th')
    bard = await observer(db, session, wizard)
    junior = npc(JUNIOR, '3rd', deafened=deafened)
    session.game_state = {**session.game_state, 'enemies': [senior, junior]}
    if combat is not None:
        combat.entity_positions = {**combat.entity_positions,
            JUNIOR: {'x': 6, 'y': 6}, bard.id: {'x': 5, 'y': 6}}
        combat.turn_order = [*combat.turn_order, {'character_id': JUNIOR, 'is_enemy': True},
            {'character_id': bard.id, 'is_player': True}]
    else:
        session.game_state = {**session.game_state, 'location_graph': {'current_location_id': ROOM}}
        state = read_gameplay_state(session)
        for enemy in (senior, junior):
            body_id = enemy['source_monster_id']
            state.world.entities[body_id] = WorldEntity(id=body_id, kind='npc', name=enemy['name'], location_id=ROOM)
        write_gameplay_state(session, state)
        scene(session, wizard, {senior['source_monster_id']: {'x': 6, 'y': 5},
            junior['source_monster_id']: {'x': 6, 'y': 6}, bard.id: {'x': 5, 'y': 6}})
    await db.commit()
    return session, wizard, bard, combat, headers, senior['id']


@pytest.fixture
def casting_mode(request):
    mode = request.param
    battle = request.getfixturevalue('fighter_battle') if mode == 'combat' else None
    world = request.getfixturevalue('player_cast') if mode == 'exploration' else None
    return mode, battle, world


@pytest.mark.parametrize('casting_mode', ['combat', 'exploration'], indirect=True)
@pytest.mark.parametrize('decision', ['use', 'decline', 'deafened'])
async def test_paid_foe_check_can_wait_for_lore_observer(
        client, db_session, recorded_dice, casting_mode, decision):
    db = db_session
    mode, battle, world = casting_mode
    session, wizard, bard, combat, headers, senior = await casting_setup(
        db, mode, battle, world, decision == 'deafened')
    dice, rolls = recorded_dice
    dice(d20=[11], damage=[2] if decision == 'use' else [])
    origin, first = await start(client, session, wizard, headers)
    assert first['awaiting_reaction'] and first['credited_rounds'] == 1 and rolls == []
    if combat is not None:
        original = await prompt(client, session, wizard, headers)
        assert original['caster_id'] == senior and original['spell_level'] == 4
        paid = choice(wizard, combat, original, spell_slot_level=4)
        endpoint = f'/game/combat/{session.id}/reaction'
    else:
        paid = await response_choice(client, session, wizard, headers, slot=4)
        endpoint = f'/game/sessions/{session.id}/casting/reaction'
    label = f'{mode}-{decision}'
    opening = await native_request(client, f'{label}-paid', endpoint, headers, paid)
    assert opening == await native_request(client, f'{label}-paid-replay', endpoint, headers, paid)
    await db.refresh(session)
    await db.refresh(wizard)
    await db.refresh(bard)
    assert wizard.spell_slots == {'3rd': 2, '4th': 0}
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 0}
    assert session.game_state['enemies'][1]['spell_slots'] == {'3rd': 0}
    assert bard.class_resources['bardic_inspiration_remaining'] == 2 and not broken(wizard)[0].get('repaired')
    assert rolls == [(20, 11)]
    capture(f'{label}-after-paid', {'awaiting': opening['awaiting_reaction'], 'phase': opening['phase'],
        'dice': rolls, 'bard_uses': bard.class_resources['bardic_inspiration_remaining']})
    if decision != 'deafened':
        assert opening['awaiting_reaction'] and opening['phase'] == 'casting'
        casting = read_gameplay_state(session).adjudication.long_castings[first['casting_id']]
        assert len(casting.counter_window.stack) == 4
        if combat is not None:
            pending = await prompt(client, session, bard, headers)
            command = choice(bard, combat, pending, CHECK if decision == 'use' else 'decline')
            board = await native_request(client, f'{label}-board', f'/game/combat/{session.id}', headers)
            assert not board['turn_states'][wizard.id].get('pending_spell_reaction')
        else:
            pending = (await view(client, session, bard, headers))['reaction']
            assert not (await view(client, session, wizard, headers))['reaction']
            command = {**paid, 'request_id': str(uuid4()), 'character_id': bard.id,
                'pending_reaction_id': pending['pending_reaction_id'], 'target_id': pending['target_id'],
                'reaction_type': CHECK if decision == 'use' else 'decline', 'spell_slot_level': None}
        assert pending['type'] == CHECK and pending['target_id'] == JUNIOR
        assert pending['check_roll']['d20'] == 11 and pending['check_roll']['total'] == 14
        assert 'success' not in pending['check_roll']
        await native_request(client, f'{label}-wrong-target', endpoint, headers,
            {**command, 'target_id': wizard.id}, status=409)
        assert rolls == [(20, 11)]
        closed = await native_request(client, f'{label}-settle', endpoint, headers, command)
        assert closed == await native_request(client, f'{label}-settle-replay', endpoint, headers, command)
    else:
        closed = opening
    phase = 'casting' if decision == 'use' else 'interrupted'
    assert closed['phase'] == phase and not closed['awaiting_reaction']
    root_endpoint = f'/game/sessions/{session.id}/casting/start'
    root = await native_request(client, f'{label}-terminal-root', root_endpoint, headers, origin)
    assert root == await native_request(client, f'{label}-terminal-root-replay', root_endpoint, headers, origin)
    assert root['phase'] == phase and not root['awaiting_reaction'] and root['credited_rounds'] == 1
    await db.refresh(session)
    await db.refresh(wizard)
    await db.refresh(bard)
    assert wizard.spell_slots == {'3rd': 2, '4th': 0}
    assert bard.class_resources['bardic_inspiration_remaining'] == (1 if decision == 'use' else 2)
    assert rolls == [(20, 11)] + ([(6, 2)] if decision == 'use' else [])
    if combat is not None:
        await db.refresh(combat)
        assert bool(get_turn_state(combat, bard.id).get('reaction_used')) is (decision == 'use')
        assert world_tick(session) == 0
    else:
        assert (bard.id in budget(session).used) is (decision == 'use')
        assert world_tick(session) == 1
    logs = (await db.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    events, = [entry.dice_result['events'] for entry in logs
        if (entry.dice_result or {}).get('type') == 'long_casting_counterspell']
    assert len([event for event in events if event['kind'] == 'paid']) == 3
    check, = [event for event in events if event['kind'] == 'resolved' and event['caster_id'] == JUNIOR]
    assert check['d20'] == 11 and check['total'] == (12 if decision == 'use' else 14)
    assert check['success'] is (decision != 'use')
