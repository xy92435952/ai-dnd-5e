"""Real turns connect an upcast Shield, Magic Missile immunity, and expiry."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from api.auth import create_token
from api.combat.schemas import ReactionRequest
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_c207_control_presence import engine  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_missiles_mixed_shields_real_asgi_195 import guest_prompt, peers
from tests.integration.test_spell_hit_shield import choice, shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_player_upcast_shield_blocks_a_hit_and_remains_until_next_turn(
        client, app, engine, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, attacker, combat, host_headers, _, ward = shield_battle
    before = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    after = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for missile_caster in (before, after):
        missile_caster.name = 'Missile caster'
        missile_caster.known_spells = ['Magic Missile']
        missile_caster.spell_slots = {'1st': 2}
    guest = User(id=str(uuid4()), username=f'shield-lifecycle-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, attacker.user_id
    ward.user_id, ward.is_player = guest.id, True
    ward.level = 7
    ward.known_spells = ward.prepared_spells = ['Shield']
    ward.spell_slots = {'1st': 3, '4th': 1}
    set_character_control(session, ward, user_id=guest.id)
    combat.turn_order = [
        {'character_id': attacker.id, 'name': attacker.name, 'is_player': True},
        {'character_id': before.id, 'name': before.name},
        {'character_id': ward.id, 'name': ward.name, 'is_player': True},
        {'character_id': after.id, 'name': after.name},
        combat.turn_order[-1],
    ]
    combat.entity_positions = {**combat.entity_positions,
        before.id: {'x': 5, 'y': 6}, after.id: {'x': 5, 'y': 7}}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=attacker.user_id, character_id=attacker.id, role='host',
                      last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ward.id, role='player',
                      last_seen_at=now),
    ])
    await db_session.commit()
    ward_id, sid, combat_id = ward.id, session.id, combat.id
    guest_token = create_token(guest.id, guest.username)
    guest_headers = {'Authorization': f'Bearer {guest_token}'}
    host_token = host_headers['Authorization'].removeprefix('Bearer ')
    url = f'/game/combat/{sid}'
    configure_dice, dice = recorded_dice
    configure_dice(d20=[10], damage=[3])

    async def prepare(caster, label, name, level):
        body = await combat_turn_intent(sid, {
            'caster_id': caster.id, 'target_ids': [ward_id], 'spell_name': name, 'spell_level': level,
        })
        prepared = await request(client, f'{label}-prepare', url+'/spell-roll', host_headers, body)
        assert await request(client, f'{label}-prepare-replay', url+'/spell-roll', host_headers, body) == prepared
        return {'pending_spell_id': prepared['pending_spell_id']}

    async def done_turn(owner, label, next_index):
        body = await combat_turn_intent(sid)
        finished = await request(client, label, url+'/end-turn', owner, body)
        assert finished['next_turn_index'] == next_index
        assert await request(client, f'{label}-exact-replay', url+'/end-turn', owner, body) == finished
        await db_session.refresh(ward)
        await db_session.refresh(combat)

    async with peers(app, engine, monkeypatch, sid, [host_token, guest_token]) as (host, viewer):
        initial = await prepare(attacker, 'hit', 'Fire Bolt', 0)
        offsets = [len(host.messages), len(viewer.messages)]
        waiting = await request(client, 'hit-wait', url+'/spell-confirm', host_headers, initial)
        assert waiting['pending_defense'] and waiting['reaction_prompt'] is None
        prompt = guest_prompt(host, viewer, offsets, 'hit-guest-asgi')
        assert prompt['attack_roll'] == 17 and prompt['player_ac'] == 15
        assert dice == [(20, 10)]
        assert [option['spell_slot_level'] for option in prompt['options']] == [1, 4]
        assert [option['resulting_ac'] for option in prompt['available_reactions']] == [20, 20]
        own = await request(client, 'hit-guest-reload', url, guest_headers)
        foreign = await request(client, 'hit-host-reload', url, host_headers)
        assert own['turn_states'][ward_id]['pending_attack_reaction']['pending_reaction_id'] == prompt['pending_reaction_id']
        assert prompt['pending_reaction_id'] not in str(foreign)
        assert await request(client, 'hit-wait-replay', url+'/spell-confirm', host_headers, initial) == waiting

        shield_choice = {**choice(ward, combat, prompt), 'spell_slot_level': 4}
        await request(client, 'hit-host-forbidden', url+'/reaction', host_headers, shield_choice, status=403)
        assert ward.hp_current == 100 and ward.spell_slots == {'1st': 3, '4th': 1}
        shielded = await request(client, 'shield-paid', url+'/reaction', guest_headers, shield_choice)
        effect = shielded['reaction_effect']
        assert effect['hit_blocked'] and effect['new_ac'] == 20
        assert (effect['slot_used'], effect['slot_level']) == ('4th', 4)
        assert shielded['damage'] == 0 and shielded['dice_result']['attack']['d20'] == 10
        assert dice == [(20, 10)]
        current = await request(client, 'hit-final', url+'/spell-confirm', host_headers, initial)
        assert not current['pending_defense'] and current['damage'] == 0
        assert await request(client, 'shield-paid-exact-replay', url+'/reaction', guest_headers, shield_choice) == shielded
        await db_session.refresh(session)
        receipt_key = f"reaction:{shield_choice['pending_reaction_id']}"
        paid_receipt = combat_receipt(session, receipt_key)
        assert paid_receipt.actor_character_id == ward_id and paid_receipt.combat_id == combat_id
        assert paid_receipt.follow_spell_receipt == f"spell-confirm:{initial['pending_spell_id']}"
        signed = reaction_command_payload(ReactionRequest.model_validate(shield_choice))
        assert paid_receipt.fingerprint == combat_command_fingerprint(signed)
        await request(client, 'shield-altered-slot', url+'/reaction', guest_headers,
                      {**shield_choice, 'spell_slot_level': 1}, status=409)

        await done_turn(host_headers, 'attacker-ends', 1)
        assert ward.conditions.count('shield_spell') == 1
        assert ward.condition_durations['shield_spell'] == {
            'rounds': 1, 'expires_on': 'turn_start', 'applied_turn_token': f'1:0:{attacker.id}',
            'spell_level': 4,
        }
        assert ward.hp_current == 100 and ward.spell_slots == {'1st': 3, '4th': 0}
        assert combat.turn_states[ward_id]['reaction_used']
        protected = await prepare(before, 'missiles-before-expiry', 'Magic Missile', 1)
        blocked = await request(client, 'missiles-immune', url+'/spell-confirm', host_headers, protected)
        assert not blocked['pending_defense'] and blocked['damage'] == 0
        assert blocked['dice_result']['attack'] is None and blocked['dice_detail']['spell_blocked']
        assert 'base_roll' not in blocked['dice_detail'] and dice == [(20, 10)]

        await done_turn(host_headers, 'shield-owners-next-turn-starts', 2)
        assert turn_token(combat) == f'1:2:{ward_id}'
        assert 'shield_spell' not in ward.conditions and 'shield_spell' not in ward.condition_durations
        assert not combat.turn_states[ward_id].get('reaction_used')
        await done_turn(guest_headers, 'shield-owner-ends', 3)

        exposed = await prepare(after, 'missiles-after-expiry', 'Magic Missile', 1)
        offsets = [len(host.messages), len(viewer.messages)]
        awaiting = await request(client, 'missiles-new-defense', url+'/spell-confirm', host_headers, exposed)
        assert awaiting['pending_defense'] and awaiting['reaction_prompt'] is None
        new_prompt = guest_prompt(host, viewer, offsets, 'missiles-guest-asgi')
        assert new_prompt['trigger'] == 'magic_missile'
        assert new_prompt['pending_reaction_id'] != prompt['pending_reaction_id']
        assert dice == [(20, 10)]
        decline = choice(ward, combat, new_prompt, 'decline')
        applied = await request(client, 'missiles-decline', url+'/reaction', guest_headers, decline)
        assert applied['damage'] == 12 and applied['target_new_hp'] == 88
        assert applied['dice_result']['attack'] is None
        assert dice == [(20, 10), (4, 3)]
        exposed_final = await request(client, 'missiles-exposed-final', url+'/spell-confirm', host_headers, exposed)
        assert exposed_final['damage'] == 12 and not exposed_final['pending_defense']
        for label, route, owner, payload, expected in [
            ('hit-final-exact-replay', 'spell-confirm', host_headers, initial, current),
            ('missiles-immune-exact-replay', 'spell-confirm', host_headers, protected, blocked),
            ('missiles-exposed-exact-replay', 'spell-confirm', host_headers, exposed, exposed_final),
            ('missiles-decline-exact-replay', 'reaction', guest_headers, decline, applied),
        ]:
            assert await request(client, label, f'{url}/{route}', owner, payload) == expected

        await db_session.refresh(session)
        revision_before_replay = session.combat_revision
        old = await request(client, 'shield-old-original-replay', url+'/reaction', guest_headers, shield_choice)
        # The stored outcome is fixed; the reply also projects the defender's current turn.
        assert {**old, 'turn_state': shielded['turn_state']} == shielded
        assert shielded['turn_state']['reaction_used'] and not old['turn_state']['reaction_used']
        assert old['turn_state']['turn_start_token'] == f'1:2:{ward_id}'
        assert old['turn_state']['turn_start_hp'] == 100
        await db_session.refresh(session)
        assert combat_receipt(session, receipt_key) == paid_receipt
        assert session.combat_revision == revision_before_replay

    for actor in (ward, before, after, combat):
        await db_session.refresh(actor)
    assert ward.hp_current == 88 and ward.spell_slots == {'1st': 3, '4th': 0}
    assert before.spell_slots == after.spell_slots == {'1st': 1}
    assert 'shield_spell' not in ward.conditions and not combat.turn_states[ward_id].get('reaction_used')
    assert dice == [(20, 10), (4, 3)]
    capture('shield-lifecycle-final-state', {'combat_id': combat_id, 'ward_id': ward_id,
        'ward_slots': ward.spell_slots, 'ward_hp': ward.hp_current, 'conditions': ward.conditions,
        'reaction_used': bool(combat.turn_states[ward_id].get('reaction_used')),
        'missile_slots': [before.spell_slots, after.spell_slots], 'dice': dice})
