"""An actual guest's active rays alternate with host-owned defenses."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import peers
from tests.integration.test_ready_sequential_ray_shield_real_asgi_197 import owned_prompt
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_active_ray_shield_preserves_third_ray_and_host_concentration_asgi(
        client, app, engine, db_session, shield_battle, recorded_dice, monkeypatch):
    session, caster, combat, headers, body, observer = shield_battle
    host_id = caster.user_id
    guest = User(id=str(uuid4()), username=f'active-ray-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.host_user_id, session.is_multiplayer = host_id, True
    caster.user_id, caster.is_player = guest.id, True
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Scorching Ray']
    caster.equipment, caster.spell_slots = {}, {'2nd': 2}
    observer.char_class, observer.subclass, observer.level = 'Fighter', 'Eldritch Knight', 13
    observer.derived = calc_derived('Fighter', 13, observer.ability_scores, subclass=observer.subclass)
    observer.spell_slots, observer.equipment = {'3rd': 1}, {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.class_resources = {'indomitable_remaining': 1}
    observer.concentration = 'Bless'
    set_character_control(session, caster, user_id=guest.id)
    set_character_control(session, observer, user_id=host_id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([SessionMember(session_id=session.id, user_id=host_id,
        character_id=observer.id, role='host', last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=caster.id, role='player', last_seen_at=now)])
    first = enemy_row('target', 'First Ray Target', shield=True)
    second = enemy_row('second-shield', 'Second Ray Shield Wizard', shield=True)
    session.game_state = {**session.game_state, 'enemies': [first, second]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5},
        'target': {'x': 7, 'y': 5}, 'second-shield': {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'second-shield', 'name': second['name'], 'is_enemy': True}]
    await db_session.commit()
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    host_token, guest_token = headers['Authorization'].removeprefix('Bearer '), create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    url = f'/game/combat/{session.id}'

    async with peers(app, engine, monkeypatch, session.id, [host_token, guest_token]) as (host, viewer):
        rng, rolls = recorded_dice
        rng(d20=[14, 10, 14, 1, 20], damage=[2, 3, 1, 6])
        body.update(spell_name='Scorching Ray', spell_level=2, ray_targeting='sequential', target_ids=['target'])
        proposed = await request(client, 'active-guest-ray-roll', url + '/spell-roll', guest_headers, body)
        confirm = {'pending_spell_id': proposed['pending_spell_id']}
        begun = await request(client, 'active-guest-ray-confirm', url + '/spell-confirm', guest_headers, confirm)
        own = begun['reaction_prompt']
        assert own['trigger'] == 'ray_target_choice' and own['ray_progress'] == {'current': 2, 'total': 3}
        assert rolls == [(20, 14), (6, 2), (6, 3)]
        choose = pick_ray(caster, combat, own, 'ray_target', 'second-shield')
        offsets = [len(host.messages), len(viewer.messages)]
        shield = await request(client, 'active-guest-second-ray', url + '/reaction', guest_headers, choose)
        assert shield['pending_counterspell'] and shield['reaction_prompt'] is None
        counter = owned_prompt(host, viewer, offsets, 'host', 'active-guest-npc-shield-asgi')
        assert counter['caster_id'] == 'second-shield' and counter['reactor_character_id'] == observer.id
        decline = counter_choice(observer, combat, counter, 'decline')
        await request(client, 'active-guest-cannot-counter', url + '/reaction', guest_headers, decline, status=403)
        offsets = [len(host.messages), len(viewer.messages)]
        bridged = await request(client, 'active-host-decline-shield', url + '/reaction', headers, decline)
        assert bridged['pending_save'] and not bridged.get('pending_counterspell') and bridged['reaction_prompt'] is None
        third = owned_prompt(host, viewer, offsets, 'guest', 'active-guest-third-ray-asgi')
        assert third['trigger'] == 'ray_target_choice' and third['ray_progress'] == {'current': 3, 'total': 3}
        assert [(ray['target_id'], ray['damage']) for ray in third['ray_results']] == [('target', 5), ('second-shield', 0)]
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
        assert any(option['target_id'] == observer.id for option in third['options'])
        pick_third = pick_ray(caster, combat, third, 'ray_target', observer.id)
        await request(client, 'active-host-cannot-pick-guest-ray', url + '/reaction', headers, pick_third, status=403)
        offsets = [len(host.messages), len(viewer.messages)]
        aftermath = await request(client, 'active-guest-third-target', url + '/reaction', guest_headers, pick_third)
        assert aftermath['pending_concentration'] and not aftermath.get('pending_counterspell')
        assert aftermath['reaction_prompt'] is None
        save = owned_prompt(host, viewer, offsets, 'host', 'active-host-concentration-asgi')
        assert save['reactor_character_id'] == observer.id and save['trigger'] == 'failed_saving_throw'
        assert any(item['type'] == 'indomitable' for item in save['options'])
        await db_session.refresh(observer)
        assert observer.hp_current == 93 and observer.class_resources['indomitable_remaining'] == 1
        preserved = await request(client, 'active-guest-confirm-during-save', url + '/spell-confirm', guest_headers, confirm)
        assert preserved['pending_concentration'] and preserved['reaction_prompt'] is None
        indomitable = {'character_id': observer.id, 'combat_id': combat.id,
            'pending_reaction_id': save['pending_reaction_id'], 'reaction_type': 'indomitable'}
        await request(client, 'active-guest-cannot-use-host-save', url + '/reaction', guest_headers, indomitable, status=403)
        done = await request(client, 'active-host-indomitable', url + '/reaction', headers, indomitable)
        assert not done.get('pending_counterspell') and not done.get('pending_concentration')
        final = await request(client, 'active-guest-terminal-confirm', url + '/spell-confirm', guest_headers, confirm)
        assert await request(client, 'active-guest-exact-confirm', url + '/spell-confirm', guest_headers, confirm) == final
        assert await request(client, 'active-host-exact-indomitable', url + '/reaction', headers, indomitable) == done
        assert [(ray['target_id'], ray['damage']) for ray in final['dice_detail']['rays']] == [
            ('target', 5), ('second-shield', 0), (observer.id, 7)]
        effect, = final['dice_detail']['enemy_shields']
        assert effect['caster_id'] == 'second-shield' and effect['ray_index'] == 2 and effect['hit_blocked']
        for entity in (session, caster, observer):
            await db_session.refresh(entity)
        assert observer.hp_current == 93 and observer.concentration == 'Bless'
        assert observer.class_resources['indomitable_remaining'] == 0 and observer.spell_slots == {'3rd': 1}
        assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {'target': 95, 'second-shield': 100}
        assert caster.spell_slots == {'2nd': 1}
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10), (20, 14), (6, 1), (6, 6), (20, 1), (20, 20)]
        capture('active-sequential-ray-actual-transcript', {'host': host.messages, 'guest': viewer.messages})
