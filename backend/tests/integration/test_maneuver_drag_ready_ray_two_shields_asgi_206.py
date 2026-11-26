"""A grapple, carrier movement, and two Shields keep their separate owners."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_grapple_rules_service import grapple_sources
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, hit_to_movement, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as choose_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_sequential_ray_shield_real_asgi_197 import owned_prompt
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_maneuver_drag_two_shields_resume_across_real_socket_owners(
        client, app, engine, db_session, maneuver_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, combat, hero, carrier, headers, attack, calls = maneuver_battle
    url = f'/game/combat/{session.id}'
    hold, observer, visitor = [await human_ready_source(db_session, session, combat, identity=str(uuid4()))
        for _ in range(3)]
    for wizard in (hold, observer, visitor):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
        wizard.ability_scores = {**wizard.ability_scores, 'int': 16}
        wizard.derived = calc_derived('Wizard', 5, wizard.ability_scores)
        wizard.equipment, wizard.class_resources = {}, {}
    hold.name = 'Readied Ray Wizard'
    hold.known_spells = hold.prepared_spells = ['Scorching Ray']
    hold.cantrips, hold.spell_slots = [], {'2nd': 1}
    observer.name, visitor.name = 'Host Counterspell Wizard', 'Guest Counterspell Wizard'
    for wizard in (observer, visitor):
        wizard.known_spells = wizard.prepared_spells = ['Counterspell']
        wizard.spell_slots = {'3rd': 1}
    set_character_control(session, carrier, user_id=hero.user_id)
    carrier.derived = {**carrier.derived, 'base_speed': 60}
    carrier.equipment = {}

    guest = User(id=str(uuid4()), username=f'drag-ray-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = hero.user_id, True
    visitor.user_id, visitor.is_player = guest.id, True
    set_character_control(session, visitor, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=now), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=visitor.id, role='player', last_seen_at=now)])

    enemies = deepcopy(session.game_state['enemies'])
    dragged = enemies[0]
    dragged_id = dragged['id']
    dragged.update(name='Dragged Shield Wizard', char_class='Wizard', level=5, size='Medium',
        equipment={}, class_resources={}, conditions=[], condition_durations={}, concentration=None,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    dragged['derived']['ac'] = 15
    rival = enemy_row('rival', 'Second Shield Wizard', shield=True)
    session.game_state = {**session.game_state, 'enemies': [*enemies, rival]}
    combat.grid_data = {}
    combat.entity_positions = {**combat.entity_positions, dragged_id: {'x': 6, 'y': 6},
        hold.id: {'x': 7, 'y': 5}, observer.id: {'x': 15, 'y': 18},
        visitor.id: {'x': 20, 'y': 5}, 'rival': {'x': 9, 'y': 4}}
    combat.turn_order = [*combat.turn_order[:2], {'character_id': observer.id, 'name': observer.name},
        {'character_id': visitor.id, 'name': visitor.name, 'is_player': True},
        {'character_id': 'rival', 'name': rival['name'], 'is_enemy': True},
        combat.turn_order[2], {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 2
    combat.turn_states = {**combat.turn_states, carrier.id: {**combat.turn_states[carrier.id], 'action_used': False}}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 19, 10, 10, 16], damage=[3, 3, 3, 3, 4, 1, 6])
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': dragged_id})
    grabbed = await request(client, 'drag-ray-native-grapple', url+'/grapple-shove', headers, grapple)
    assert grabbed['condition_result']['applied'] is True
    await request(client, 'drag-ray-end-carrier', url+'/end-turn', headers, await combat_turn_intent(session.id))
    declaration = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell',
        'target_id': dragged_id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': 'Scorching Ray', 'spell_level': 2, 'ray_targeting': 'sequential'})
    await request(client, 'drag-ray-ready', url+'/ready-action', headers, declaration)
    await request(client, 'drag-ray-end-ready', url+'/end-turn', headers, await combat_turn_intent(session.id))
    await db_session.refresh(combat)
    fixture = session, combat, hero, carrier, headers, {**attack, 'expected_turn_token': turn_token(combat)}, calls
    _, damage, move, original = await hit_to_movement(client, fixture)
    assert original['total_damage'] == 12
    host_token = headers['Authorization'].removeprefix('Bearer ')
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        moved = await request(client, 'drag-ray-original-move', url+'/reaction', headers, move)
        assert moved['pending_movement'] and moved['reaction_prompt']['target_id'] == dragged_id
        launch = ready_choice(hold, combat, moved['reaction_prompt'], 'ready_spell')
        offsets = [len(host.messages), len(viewer.messages)]
        opened = await request(client, 'drag-ray-release', url+'/reaction', headers, launch)
        assert opened['pending_counterspell'] and opened['pending_movement']
        first = owned_prompt(host, viewer, offsets, 'host', 'drag-ray-first-shield-asgi')
        assert first['caster_id'] == dragged_id and first['reactor_character_id'] == observer.id
        before = [(20, 19), (20, 1), (20, 19), (6, 3), (6, 3), (10, 3)]
        assert rolls == before + [(20, 10)]

        decline = counter_choice(observer, combat, first, 'decline')
        offsets = [len(host.messages), len(viewer.messages)]
        picking = await request(client, 'drag-ray-host-decline', url+'/reaction', headers, decline)
        assert picking['pending_movement'] and not picking['pending_counterspell']
        second = owned_prompt(host, viewer, offsets, 'host', 'drag-ray-second-pick-asgi')
        assert second['trigger'] == 'ray_target_choice' and second['ray_progress']['current'] == 2
        assert second['reactor_character_id'] == hold.id and rolls == before + [(20, 10)]

        selection = choose_ray(hold, combat, second, 'ray_target', 'rival')
        offsets = [len(host.messages), len(viewer.messages)]
        waiting = await request(client, 'drag-ray-select-second', url+'/reaction', headers, selection)
        assert waiting['pending_counterspell'] and waiting['pending_movement'] and waiting['reaction_prompt'] is None
        shield = owned_prompt(host, viewer, offsets, 'guest', 'drag-ray-second-shield-asgi')
        assert shield['caster_id'] == 'rival' and shield['reactor_character_id'] == visitor.id
        assert first['instant_spell_id'] != shield['instant_spell_id']
        for entity in (session, combat):
            await db_session.refresh(entity)
        current = windows(session)[shield['instant_spell_id']].cast_state
        assert current['movement_owner_id'] == carrier.id and current['movement_position'] == {'x': 4, 'y': 6}
        assert current['ready_target_id'] == dragged_id and current['ready_target_position'] == {'x': 5, 'y': 6}
        assert current['target_position'] == {'x': 9, 'y': 4}
        assert current['ray_selection']['key'] == f"reaction:{selection['pending_reaction_id']}"
        assert current['maneuver_move_receipt'] == f"reaction:{move['pending_reaction_id']}"
        assert [row['hp_current'] for row in session.game_state['enemies']] == [88, 100]
        assert [row['spell_slots'] for row in session.game_state['enemies']] == [{'1st': 0}, {'1st': 0}]
        assert combat.entity_positions[carrier.id] == {'x': 4, 'y': 6}
        assert combat.entity_positions[dragged_id] == {'x': 5, 'y': 6}
        assert rolls == before + [(20, 10), (20, 10)]
        old = await request(client, 'drag-ray-first-replay', url+'/reaction', headers, decline)
        assert old['pending_counterspell'] and old['reaction_prompt'] is None
        assert old['reaction_effect']['caster_id'] == dragged_id and old['reaction_effect']['hit_blocked']

        counter = counter_choice(visitor, combat, shield, 'counterspell', spell_slot_level=3)
        await request(client, 'drag-ray-host-forbidden', url+'/reaction', headers, counter, status=403)
        offsets = [len(host.messages), len(viewer.messages)]
        restored = await request(client, 'drag-ray-guest-counter', url+'/reaction', guest_headers, counter)
        assert restored['pending_movement'] and not restored['pending_counterspell'] and restored['reaction_prompt'] is None
        third = owned_prompt(host, viewer, offsets, 'host', 'drag-ray-third-pick-asgi')
        assert third['trigger'] == 'ray_target_choice' and third['ray_progress']['current'] == 3
        assert third['reactor_character_id'] == hold.id
        assert rolls == before + [(20, 10), (20, 10), (6, 3), (6, 4)]
        last = choose_ray(hold, combat, third, 'ray_target', dragged_id)
        await request(client, 'drag-ray-guest-forbidden', url+'/reaction', guest_headers, last, status=403)
        complete = await request(client, 'drag-ray-choose-third', url+'/reaction', headers, last)
        assert not complete['pending_movement'] and not complete.get('pending_counterspell')
        assert await request(client, 'drag-ray-exact-third', url+'/reaction', headers, last) == complete
        capture('drag-ray-full-asgi', {'host': host.messages, 'guest': viewer.messages})

    move_final = await request(client, 'drag-ray-final-move', url+'/reaction', headers, move)
    assert await request(client, 'drag-ray-exact-final-move', url+'/reaction', headers, move) == move_final
    damage_final = await request(client, 'drag-ray-final-damage', url+'/damage-roll', headers, damage)
    assert await request(client, 'drag-ray-exact-final-damage', url+'/damage-roll', headers, damage) == damage_final
    route = move_final['reaction_effect']
    assert damage_final['total_damage'] == 12 and route['distance_ft'] == route['cost_ft'] == 10
    assert route['path'] == [{'x': 4, 'y': 6}, {'x': 3, 'y': 6}]
    child, = route['ready_action_results']
    detail = child['dice_detail']
    assert [(row['target_id'], row['damage']) for row in detail['rays']] == [(dragged_id, 0), ('rival', 7), (dragged_id, 7)]
    assert [row['attack_roll']['d20'] for row in detail['rays']] == [10, 10, 16]
    assert [row['attack_roll']['target_ac'] for row in detail['rays']] == [20, 15, 20]
    assert [(effect['caster_id'], effect['ray_index'], effect['counterspelled']) for effect in detail['enemy_shields']] == [
        (dragged_id, 1, False), ('rival', 2, True)]
    for actor_headers, action, shield_id in ((headers, decline, dragged_id), (guest_headers, counter, 'rival')):
        reply = await request(client, f'drag-ray-final-replay-{shield_id}', url+'/reaction', actor_headers, action)
        assert not reply['pending_movement'] and not reply.get('pending_counterspell')
        assert reply['reaction_effect']['caster_id'] == shield_id
    for entity in (session, combat, hero, hold, observer, visitor):
        await db_session.refresh(entity)
    assert [row['hp_current'] for row in session.game_state['enemies']] == [81, 93]
    assert grapple_sources(session.game_state['enemies'][0]['condition_durations']) == [carrier.id]
    assert combat.entity_positions[carrier.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions[dragged_id] == {'x': 4, 'y': 6}
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert hold.spell_slots == {'2nd': 0} and observer.spell_slots == {'3rd': 1} and visitor.spell_slots == {'3rd': 0}
    assert rolls == before + [(20, 10), (20, 10), (6, 3), (6, 4), (20, 16), (6, 1), (6, 6)]
