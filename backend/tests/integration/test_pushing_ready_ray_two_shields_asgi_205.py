"""A paid Pushing Attack retains both Shield choices over two real websocket peers."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_pushing_indomitable_hazards import battle, pushing_battle, trip_battle  # noqa: F401
from tests.integration.test_ray_target_choice import choice as choose_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_sequential_ray_shield_real_asgi_197 import owned_prompt
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_pushing_readied_ray_two_shields_reach_separate_operators(
        client, app, engine, db_session, pushing_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, combat, hero, observer, headers, url, attack_body = pushing_battle
    hold, visitor = [await human_ready_source(db_session, session, combat, identity=str(uuid4())) for _ in range(2)]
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

    guest = User(id=str(uuid4()), username=f'push-ray-guest-{uuid4().hex[:8]}', password_hash='unused')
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
    mover = enemies[0]
    target_id = mover['id']
    mover.update(name='Pushed Shield Wizard', char_class='Wizard', level=5, size='Medium',
        equipment={}, class_resources={}, conditions=[], condition_durations={}, concentration=None,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    mover['derived']['ac'] = 15
    rival = enemy_row('rival', 'Second Shield Wizard', shield=True)
    session.game_state = {**session.game_state, 'enemies': [*enemies, rival]}
    combat.grid_data = {}
    combat.entity_positions = {**combat.entity_positions,
        target_id: {'x': 5, 'y': 6}, hold.id: {'x': 7, 'y': 6}, observer.id: {'x': 15, 'y': 19},
        visitor.id: {'x': 20, 'y': 6}, 'rival': {'x': 9, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'rival', 'name': rival['name'], 'is_enemy': True},
        {'character_id': visitor.id, 'name': visitor.name, 'is_player': True},
        {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 10, 10, 16], damage=[3, 3, 3, 3, 4, 1, 6])
    declaration = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell',
        'target_id': target_id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': 'Scorching Ray', 'spell_level': 2, 'ray_targeting': 'sequential'})
    await request(client, 'push-ray-two-shields-ready', url+'/ready-action', headers, declaration)
    await request(client, 'push-ray-two-shields-end-ready', url+'/end-turn', headers, await combat_turn_intent(session.id))
    await db_session.refresh(combat)
    attack = await request(client, 'push-ray-two-shields-weapon', url+'/attack-roll', headers,
        {**attack_body, 'target_id': target_id, 'expected_turn_token': turn_token(combat)})
    push_choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': target_id, 'maneuver_distance_ft': 15,
        'pending_reaction_id': attack['reaction_prompt']['pending_reaction_id']}
    picked_push = await request(client, 'push-ray-two-shields-maneuver', url+'/reaction', headers, push_choice)
    assert picked_push['maneuver']['save_result']['d20'] == 1
    damage = {'pending_attack_id': attack['pending_attack_id']}
    host_token = headers['Authorization'].removeprefix('Bearer ')
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        paid = await request(client, 'push-ray-two-shields-original-damage', url+'/damage-roll', headers, damage)
        assert paid['total_damage'] == 12 and paid['pending_movement'] and paid['pending_pushing']
        launch = ready_choice(hold, combat, paid['reaction_prompt'], 'ready_spell')
        offsets = [len(host.messages), len(viewer.messages)]
        opened = await request(client, 'push-ray-two-shields-release', url+'/reaction', headers, launch)
        assert opened['pending_counterspell'] and opened['pending_movement'] and opened['pending_pushing']
        first = owned_prompt(host, viewer, offsets, 'host', 'push-ray-two-shields-first-shield-asgi')
        assert first['caster_id'] == target_id and first['reactor_character_id'] == observer.id
        push_dice = [(20, 19), (20, 1), (6, 3), (6, 3), (10, 3)]
        assert rolls == push_dice + [(20, 10)]

        decline = counter_choice(observer, combat, first, 'decline')
        offsets = [len(host.messages), len(viewer.messages)]
        picking = await request(client, 'push-ray-two-shields-host-declines', url+'/reaction', headers, decline)
        assert picking['pending_pushing'] and picking['pending_movement'] and not picking['pending_counterspell']
        second = owned_prompt(host, viewer, offsets, 'host', 'push-ray-two-shields-second-pick-asgi')
        assert second['trigger'] == 'ray_target_choice' and second['ray_progress']['current'] == 2
        assert second['reactor_character_id'] == hold.id and rolls == push_dice + [(20, 10)]

        selection = choose_ray(hold, combat, second, 'ray_target', 'rival')
        offsets = [len(host.messages), len(viewer.messages)]
        waiting = await request(client, 'push-ray-two-shields-select-second', url+'/reaction', headers, selection)
        assert waiting['pending_counterspell'] and waiting['pending_movement'] and waiting['pending_pushing']
        assert waiting['reaction_prompt'] is None
        shield = owned_prompt(host, viewer, offsets, 'guest', 'push-ray-two-shields-second-shield-asgi')
        assert shield['caster_id'] == 'rival' and shield['reactor_character_id'] == visitor.id
        assert first['instant_spell_id'] != shield['instant_spell_id']
        for entity in (session, combat):
            await db_session.refresh(entity)
        current = windows(session)[shield['instant_spell_id']].cast_state
        assert current['movement_owner_id'] == target_id and current['target_position'] == {'x': 9, 'y': 5}
        assert current['ray_selection']['key'] == f"reaction:{selection['pending_reaction_id']}"
        assert current['pushing_damage_receipt'] == f"damage:{damage['pending_attack_id']}"
        assert [row['hp_current'] for row in session.game_state['enemies']] == [88, 100]
        assert [row['spell_slots'] for row in session.game_state['enemies']] == [{'1st': 0}, {'1st': 0}]
        assert combat.entity_positions[target_id] == {'x': 5, 'y': 7}
        assert rolls == push_dice + [(20, 10), (20, 10)]
        old = await request(client, 'push-ray-two-shields-first-replay', url+'/reaction', headers, decline)
        assert old['pending_counterspell'] and old['reaction_prompt'] is None
        assert old['reaction_effect']['caster_id'] == target_id and old['reaction_effect']['hit_blocked']

        counter = counter_choice(visitor, combat, shield, 'counterspell', spell_slot_level=3)
        await request(client, 'push-ray-two-shields-host-forbidden', url+'/reaction', headers, counter, status=403)
        offsets = [len(host.messages), len(viewer.messages)]
        restored = await request(client, 'push-ray-two-shields-guest-counter', url+'/reaction', guest_headers, counter)
        assert restored['pending_pushing'] and restored['pending_movement'] and not restored['pending_counterspell']
        assert restored['reaction_prompt'] is None
        third = owned_prompt(host, viewer, offsets, 'host', 'push-ray-two-shields-third-pick-asgi')
        assert third['trigger'] == 'ray_target_choice' and third['ray_progress']['current'] == 3
        assert third['reactor_character_id'] == hold.id
        assert rolls == push_dice + [(20, 10), (20, 10), (6, 3), (6, 4)]
        last = choose_ray(hold, combat, third, 'ray_target', target_id)
        await request(client, 'push-ray-two-shields-guest-forbidden', url+'/reaction', guest_headers, last, status=403)
        complete = await request(client, 'push-ray-two-shields-choose-third', url+'/reaction', headers, last)
        assert not any(complete.get(flag) for flag in ('pending_pushing', 'pending_movement', 'pending_counterspell'))
        assert await request(client, 'push-ray-two-shields-exact-third', url+'/reaction', headers, last) == complete
        capture('push-ray-two-shields-full-asgi', {'host': host.messages, 'guest': viewer.messages})

    terminal = await request(client, 'push-ray-two-shields-final-damage', url+'/damage-roll', headers, damage)
    assert await request(client, 'push-ray-two-shields-exact-final-damage', url+'/damage-roll', headers, damage) == terminal
    route = terminal['maneuver_effect']
    assert terminal['total_damage'] == 12 and route['distance_ft'] == 15
    assert route['path'] == [{'x': 5, 'y': 7}, {'x': 5, 'y': 8}, {'x': 5, 'y': 9}]
    child, = route['ready_action_results']
    detail = child['dice_detail']
    assert [(row['target_id'], row['damage']) for row in detail['rays']] == [(target_id, 0), ('rival', 7), (target_id, 7)]
    assert [row['attack_roll']['d20'] for row in detail['rays']] == [10, 10, 16]
    assert [row['attack_roll']['target_ac'] for row in detail['rays']] == [20, 15, 20]
    assert [(effect['caster_id'], effect['ray_index'], effect['counterspelled']) for effect in detail['enemy_shields']] == [
        (target_id, 1, False), ('rival', 2, True)]
    for actor_headers, action, shield_id in ((headers, decline, target_id), (guest_headers, counter, 'rival')):
        reply = await request(client, f'push-ray-two-shields-final-replay-{shield_id}',
            url+'/reaction', actor_headers, action)
        assert not any(reply.get(flag) for flag in ('pending_pushing', 'pending_movement', 'pending_counterspell'))
        assert reply['reaction_effect']['caster_id'] == shield_id
    for entity in (session, hero, hold, observer, visitor):
        await db_session.refresh(entity)
    assert [row['hp_current'] for row in session.game_state['enemies']] == [81, 93]
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert hold.spell_slots == {'2nd': 0} and observer.spell_slots == {'3rd': 1} and visitor.spell_slots == {'3rd': 0}
    assert rolls == push_dice + [(20, 10), (20, 10), (6, 3), (6, 4), (20, 16), (6, 1), (6, 6)]
