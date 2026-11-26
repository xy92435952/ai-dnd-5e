"""Two socket peers finish separate Shields on a readied attack and linked push."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import MoveRequest, ReactionRequest, ReadyActionRequest
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as choose_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_sequential_ray_shield_real_asgi_197 import owned_prompt
from tests.integration.test_reaction_pushing import select as pushing_choice
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_linked_ready_push_two_shields_resume_across_socket_owners(
        client, app, engine, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, fighter, combat, headers, _, observer = shield_battle
    url, _, decision = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    hold, visitor = [await human_ready_source(db_session, session, combat, identity=str(uuid4())) for _ in range(2)]
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    fighter.char_class, fighter.subclass, fighter.level = 'Fighter', 'Battle Master', 5
    fighter.ability_scores = {**scores, 'str': 16, 'con': 14}
    fighter.derived = calc_derived('Fighter', 5, fighter.ability_scores, 'Battle Master')
    fighter.known_spells, fighter.prepared_spells, fighter.cantrips, fighter.spell_slots = [], [], [], {}
    fighter.class_resources = {'maneuvers_known': ['pushing'], 'superiority_dice_remaining': 3}
    fighter.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    for wizard in (hold, observer, visitor):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
        wizard.ability_scores = deepcopy(scores)
        wizard.derived = calc_derived('Wizard', 5, scores)
        wizard.equipment, wizard.class_resources = {}, {}
        set_character_control(session, wizard, user_id=fighter.user_id)
    hold.name = 'Readied Ray Wizard'
    hold.known_spells = hold.prepared_spells = ['Scorching Ray']
    hold.cantrips, hold.spell_slots = [], {'2nd': 1}
    observer.name, visitor.name = 'Host Counterspell Wizard', 'Guest Counterspell Wizard'
    for wizard in (observer, visitor):
        wizard.known_spells = wizard.prepared_spells = ['Counterspell']
        wizard.spell_slots = {'3rd': 1}

    guest = User(id=str(uuid4()), username=f'linked-push-ray-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = fighter.user_id, True
    visitor.user_id, visitor.is_player = guest.id, True
    set_character_control(session, visitor, user_id=guest.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=fighter.user_id, character_id=fighter.id,
        role='host', last_seen_at=now), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=visitor.id, role='player', last_seen_at=now)])

    enemies = deepcopy(session.game_state['enemies'])
    mover = enemies[0]
    mover_id = mover['id']
    mover.update(name='Moving Shield Wizard', char_class='Wizard', level=5, size='Medium',
        equipment={}, class_resources={}, conditions=[], condition_durations={}, concentration=None,
        ability_scores=scores, known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    mover['derived']['ac'] = 15
    rival = enemy_row('backup', 'Second Shield Wizard', shield=True)
    session.game_state = {**session.game_state, 'enemies': [mover, rival]}
    combat.grid_data = {'width': 24, 'height': 20}
    combat.entity_positions = {fighter.id: {'x': 6, 'y': 4}, hold.id: {'x': 6, 'y': 5},
        observer.id: {'x': 19, 'y': 5}, mover_id: {'x': 8, 'y': 5},
        visitor.id: {'x': 16, 'y': 18}, 'backup': {'x': 16, 'y': 19}}
    combat.turn_order = [combat.turn_order[0], {'character_id': hold.id, 'name': hold.name, 'is_player': True},
        combat.turn_order[1], combat.turn_order[2],
        {'character_id': visitor.id, 'name': visitor.name, 'is_player': True},
        {'character_id': 'backup', 'name': rival['name'], 'is_enemy': True}]
    combat.current_turn_index = 0
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 10, 10, 16], damage=[3, 5, 3, 4, 1, 6])
    declare_weapon = await combat_turn_intent(session.id, {'entity_id': fighter.id, 'action_type': 'attack',
        'target_id': mover_id, 'trigger': 'target_moves'})
    await request(client, 'linked-push-ray-ready-weapon', url+'/ready-action', headers, declare_weapon)
    await request(client, 'linked-push-ray-end-fighter', url+'/end-turn', headers, await combat_turn_intent(session.id))
    declaration = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell',
        'target_id': mover_id, 'trigger': 'target_moves', 'trigger_match': 'leaves_reach',
        'spell_name': 'Scorching Ray', 'spell_level': 2, 'ray_targeting': 'sequential'})
    await request(client, 'linked-push-ray-ready', url+'/ready-action', headers, declaration)
    for index in (2, 3):
        ended = await request(client, f'linked-push-ray-end-{index}', url+'/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == index
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    entered = await request(client, 'linked-push-ray-actual-ai-turn', url+'/ai-turn', headers, ai)
    assert entered['pending_movement'] and entered['reaction_prompt']['trigger'] == 'readied_attack'
    await db_session.refresh(combat)
    assert combat.entity_positions[mover_id] == {'x': 7, 'y': 4}
    move = MoveRequest.model_validate(movement_frame(combat, mover_id, 0)['request'])
    release_weapon = ready_choice(fighter, combat, entered['reaction_prompt'], 'ready_attack')
    weapon = await request(client, 'linked-push-ray-weapon-release', url+'/reaction', headers, release_weapon)
    assert weapon['reaction_prompt']['maneuver_stage'] == 'hit'
    push = pushing_choice(fighter, combat, weapon['reaction_prompt'], distance=5)
    host_token = headers['Authorization'].removeprefix('Bearer ')
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        moved = await request(client, 'linked-push-ray-pushing-choice', url+'/reaction', headers, push)
        assert moved.get('pending_movement') and moved['reaction_prompt']['target_id'] == mover_id
        assert moved['reaction_prompt']['trigger'] == 'readied_spell'
        launch = ready_choice(hold, combat, moved['reaction_prompt'], 'ready_spell')
        offsets = [len(host.messages), len(viewer.messages)]
        opened = await request(client, 'linked-push-ray-release', url+'/reaction', headers, launch)
        assert opened['pending_counterspell'] and opened['pending_movement']
        first = owned_prompt(host, viewer, offsets, 'host', 'linked-push-ray-first-shield-asgi')
        assert first['caster_id'] == mover_id and first['reactor_character_id'] == observer.id
        before = [(20, 19), (8, 3), (20, 1), (8, 5)]
        assert rolls == before + [(20, 10)]

        decline = counter_choice(observer, combat, first, 'decline')
        offsets = [len(host.messages), len(viewer.messages)]
        picking = await request(client, 'linked-push-ray-host-decline', url+'/reaction', headers, decline)
        assert picking['pending_movement'] and not picking['pending_counterspell']
        second = owned_prompt(host, viewer, offsets, 'host', 'linked-push-ray-second-pick-asgi')
        assert second['trigger'] == 'ray_target_choice' and second['ray_progress']['current'] == 2
        assert second['reactor_character_id'] == hold.id and rolls == before + [(20, 10)]

        selection = choose_ray(hold, combat, second, 'ray_target', 'backup')
        offsets = [len(host.messages), len(viewer.messages)]
        waiting = await request(client, 'linked-push-ray-select-second', url+'/reaction', headers, selection)
        assert waiting['pending_counterspell'] and waiting['pending_movement'] and waiting['reaction_prompt'] is None
        shield = owned_prompt(host, viewer, offsets, 'guest', 'linked-push-ray-second-shield-asgi')
        assert shield['caster_id'] == 'backup' and shield['reactor_character_id'] == visitor.id
        assert first['instant_spell_id'] != shield['instant_spell_id']
        for entity in (session, combat):
            await db_session.refresh(entity)
        current = windows(session)[shield['instant_spell_id']].cast_state
        assert current['movement_owner_id'] == mover_id and current['movement_position'] == {'x': 8, 'y': 4}
        assert current['movement_depth'] == 1 and current['parent_frame']['target_id'] == mover_id
        assert current['target_position'] == {'x': 16, 'y': 19}
        assert current['ray_selection']['key'] == f"reaction:{selection['pending_reaction_id']}"
        assert current['linked_pushing_move_receipt'] == f'move:{move.request_id}'
        movement_origin = next(origin for origin in current['movement_receipts']
            if origin['key'] == current['linked_pushing_move_receipt'])
        assert movement_origin['actor_id'] == mover_id and movement_origin['payload'] == move_command_payload(move)
        saved_origins = {origin['key']: origin for origin in current['movement_receipts']}
        for command in (declare_weapon, declaration):
            origin = saved_origins[f"ready:{command['request_id']}"]
            assert origin['actor_id'] == command['entity_id']
            assert origin['payload'] == ReadyActionRequest(**command).model_dump(exclude_none=True)
        for command in (release_weapon, push, launch, decline, selection):
            origin = saved_origins[f"reaction:{command['pending_reaction_id']}"]
            assert origin['actor_id'] == command['character_id']
            assert origin['payload'] == reaction_command_payload(ReactionRequest(**command))
        frames = current['movement_parent']['frames']
        assert [(row['owner_id'], row['depth']) for row in frames] == [(mover_id, 1), (mover_id, 0)]
        assert [row['hp_current'] for row in session.game_state['enemies']] == [89, 100]
        assert [row['spell_slots'] for row in session.game_state['enemies']] == [{'1st': 0}, {'1st': 0}]
        assert combat.entity_positions[mover_id] == {'x': 8, 'y': 4}
        assert rolls == before + [(20, 10), (20, 10)]
        old = await request(client, 'linked-push-ray-first-replay', url+'/reaction', headers, decline)
        assert old['pending_counterspell'] and old['reaction_prompt'] is None
        assert old['reaction_effect']['caster_id'] == mover_id and old['reaction_effect']['hit_blocked']

        counter = counter_choice(visitor, combat, shield, 'counterspell', spell_slot_level=3)
        await request(client, 'linked-push-ray-host-forbidden', url+'/reaction', headers, counter, status=403)
        offsets = [len(host.messages), len(viewer.messages)]
        restored = await request(client, 'linked-push-ray-guest-counter', url+'/reaction', guest_headers, counter)
        assert restored['pending_movement'] and not restored['pending_counterspell'] and restored['reaction_prompt'] is None
        third = owned_prompt(host, viewer, offsets, 'host', 'linked-push-ray-third-pick-asgi')
        assert third['trigger'] == 'ray_target_choice' and third['ray_progress']['current'] == 3
        assert third['reactor_character_id'] == hold.id
        assert rolls == before + [(20, 10), (20, 10), (6, 3), (6, 4)]
        last = choose_ray(hold, combat, third, 'ray_target', mover_id)
        await request(client, 'linked-push-ray-guest-forbidden', url+'/reaction', guest_headers, last, status=403)
        complete = await request(client, 'linked-push-ray-choose-third', url+'/reaction', headers, last)
        assert not complete['pending_movement'] and not complete.get('pending_counterspell')
        assert await request(client, 'linked-push-ray-exact-third', url+'/reaction', headers, last) == complete
        capture('linked-push-ray-full-asgi', {'host': host.messages, 'guest': viewer.messages})

    await db_session.refresh(session)
    terminal = combat_receipt(session, f'move:{move.request_id}').response
    assert not terminal.get('pending_movement') and terminal['movement_used'] == 1
    weapon_row, = terminal['ready_action_results']
    assert weapon_row['damage'] == 11
    push_result = weapon_row['maneuver_effect']
    assert push_result['distance_ft'] == 5 and push_result['path'] == [{'x': 8, 'y': 4}]
    child, = push_result['ready_action_results']
    detail = child['dice_detail']
    assert [(row['target_id'], row['damage']) for row in detail['rays']] == [(mover_id, 0), ('backup', 7), (mover_id, 7)]
    assert [row['attack_roll']['d20'] for row in detail['rays']] == [10, 10, 16]
    assert [row['attack_roll']['target_ac'] for row in detail['rays']] == [20, 15, 20]
    assert [(effect['caster_id'], effect['ray_index'], effect['counterspelled']) for effect in detail['enemy_shields']] == [
        (mover_id, 1, False), ('backup', 2, True)]
    for actor_headers, action, shield_id in ((headers, decline, mover_id), (guest_headers, counter, 'backup')):
        reply = await request(client, f'linked-push-ray-final-replay-{shield_id}', url+'/reaction', actor_headers, action)
        assert not reply['pending_movement'] and not reply.get('pending_counterspell')
        assert reply['reaction_effect']['caster_id'] == shield_id
    for entity in (session, combat, fighter, hold, observer, visitor):
        await db_session.refresh(entity)
    assert [row['hp_current'] for row in session.game_state['enemies']] == [82, 93]
    assert combat.entity_positions[mover_id] == {'x': 8, 'y': 4} and decision.await_count == 1
    assert fighter.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[fighter.id]['reaction_used']
    assert hold.spell_slots == {'2nd': 0} and observer.spell_slots == {'3rd': 1} and visitor.spell_slots == {'3rd': 0}
    assert rolls == before + [(20, 10), (20, 10), (6, 3), (6, 4), (20, 16), (6, 1), (6, 6)]
