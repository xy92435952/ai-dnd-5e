"""Real casting, pending cancellation, reaction choices and paid recovery."""
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ray_damage_reactions import start, prompt, KINDS
from tests.integration.test_mage_armor import fighter_battle, knight  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_ai_scorching_ray import ai_rays, cast as ai_cast  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401

pytestmark = pytest.mark.integration
PLATE = {'armor': [{'name': 'Plate'}], 'gear': ['Component Pouch']}


@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action'])
@pytest.mark.parametrize('equipment', [PLATE, {'shield': {'name': 'Shield'}}])
async def test_new_cast_rejected_before_any_cost_or_dice(client, db_session, spell_battle, route, equipment, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.equipment = deepcopy(equipment)
    await db_session.commit()
    before = deepcopy((caster.spell_slots, session.game_state, combat.turn_states))
    from unittest.mock import Mock
    from services import dnd_dice
    dice = Mock(side_effect=AssertionError('armor-ineligible spell must not roll'))
    monkeypatch.setattr(dnd_dice.random, 'randint', dice)
    if route == 'ready-action':
        body.update(entity_id=caster.id, action_type='spell', trigger='target_moves', target_id='target')
    result = await client.post(f'/game/combat/{session.id}/{route}', headers=headers, json=body)
    assert result.status_code == 400 and '熟练' in result.text, result.text
    await db_session.refresh(caster); await db_session.refresh(session); await db_session.refresh(combat)
    assert (caster.spell_slots, session.game_state, combat.turn_states) == before
    assert not dice.called


@pytest.mark.parametrize('fault', ['none', 'before_commit', 'after_commit'])
async def test_unpaid_proposal_cancel_receipt_survives_fault_and_armor_removal(client, db_session, spell_battle, monkeypatch, fault):
    session, caster, combat, headers, body = spell_battle
    url = f'/game/combat/{session.id}'
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    request = {'pending_spell_id': proposed.json()['pending_spell_id']}
    caster.equipment = deepcopy(PLATE)
    await db_session.commit()
    import api.combat.spell_rolls as endpoint
    commit = endpoint.commit_revisioned
    async def fail(db, session, **kwargs):
        if fault == 'after_commit':
            await commit(db, session, **kwargs)
        raise RuntimeError('armor cancellation response failure')
    if fault != 'none':
        monkeypatch.setattr(endpoint, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='armor cancellation'):
            await client.post(url+'/spell-confirm', headers=headers, json=request)
        monkeypatch.setattr(endpoint, 'commit_revisioned', commit)
    done = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert done.status_code == 200 and done.json()['cancelled'] and '熟练' in done.json()['narration'], done.text
    await db_session.refresh(caster); await db_session.refresh(combat); await db_session.refresh(session)
    assert caster.spell_slots['1st'] == 3 and session.game_state['enemies'][0]['hp_current'] == 100
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert not combat.turn_states[caster.id].get('action_used')
    caster.equipment = {'gear': ['Component Pouch']}
    await db_session.commit()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == done.json()
    again = await client.post(url+'/spell-roll', headers=headers, json={**body, 'request_id': str(uuid4())})
    assert again.status_code == 200, again.text
    accepted = await client.post(url+'/spell-confirm', headers=headers, json={'pending_spell_id': again.json()['pending_spell_id']})
    assert accepted.status_code == 200 and not accepted.json().get('cancelled'), accepted.text
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 2


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('reaction', ['shield', 'absorb_elements'])
async def test_changed_armor_disables_unpaid_reaction_but_decline_and_replay_work(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, reaction):
    _, _, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[10 if reaction == 'shield' else 15], damage=[3])
    url, _, _, _, _ = await start(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, kind=kind, mode='shield_then_absorb' if reaction == 'shield' else 'absorb_elements')
    saved = await prompt(client, url, headers, ward)
    request = choice(ward, combat, saved, reaction)
    ward.equipment = deepcopy(PLATE)
    await db_session.commit()
    restored = await prompt(client, url, headers, ward)
    assert restored['can_react'] and restored['options'] == []
    assert '没有重甲熟练' in restored['spell_casting_block_reason']
    rejected = await client.post(url+'/reaction', headers=headers, json=request)
    assert rejected.status_code == 409 and '熟练' in rejected.text, rejected.text
    await db_session.refresh(ward); await db_session.refresh(combat)
    assert ward.spell_slots['1st'] == 3 and not combat.turn_states[ward.id].get('reaction_used')
    declined = await client.post(url+'/reaction', headers=headers, json=choice(ward, combat, restored, 'decline'))
    assert declined.status_code == 200, declined.text
    assert (await client.post(url+'/reaction', headers=headers, json=choice(ward, combat, restored, 'decline'))).json() == declined.json()


async def test_battle_snapshot_explains_armor_without_inventory_or_mutation(client, db_session, spell_battle):
    session, caster, combat, headers, _ = spell_battle
    caster.equipment = deepcopy(PLATE)
    await db_session.commit()
    before = deepcopy((caster.equipment, session.game_state, combat.turn_states))
    for _ in range(2):
        result = await client.get(f'/game/combat/{session.id}', headers=headers)
        actor = result.json()['entities'][caster.id]
        assert '没有重甲熟练' in actor['spell_casting_block_reason']
        assert '没有重甲熟练' in actor['spell_material_status']['5e_2014:spell:magic-missile']
        assert 'equipment' not in actor and 'stat_block_armor' not in result.text
    await db_session.refresh(caster); await db_session.refresh(session); await db_session.refresh(combat)
    assert (caster.equipment, session.game_state, combat.turn_states) == before


@pytest.mark.parametrize('legacy', [False, True])
async def test_paid_ready_cast_keeps_working_after_donning_unproficient_armor(client, db_session,
        fighter_battle, combat_turn_intent, legacy):
    from models import Character
    from services.character_control_service import set_character_control
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers = fighter_battle
    url, request = await knight(db_session, fighter_battle)
    caster.char_class, caster.subclass = 'Wizard', None
    ally = Character(name='Ready ally', user_id=caster.user_id, session_id=session.id, is_player=True,
        char_class='Fighter', race='Human', level=1, hp_current=20, ability_scores=caster.ability_scores,
        derived=caster.derived, equipment={}, conditions=[], condition_durations={})
    db_session.add(ally); await db_session.flush()
    session.game_state = {**session.game_state, 'companion_ids': [ally.id]}
    set_character_control(session, ally, user_id=caster.user_id)
    combat.turn_order = [combat.turn_order[0], {'character_id': ally.id, 'name': ally.name, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 4, 'y': 6}}
    await db_session.commit()
    request.update(action_type='spell', trigger='target_moves', target_id=ally.id)
    declared = await client.post(url+'/ready-action', headers=headers, json=request)
    assert declared.status_code == 200, declared.text
    await db_session.refresh(caster); await db_session.refresh(combat)
    assert caster.spell_slots['1st'] == 2
    if legacy:
        states = deepcopy(combat.turn_states)
        states[caster.id]['ready_action'].pop('material_cost')
        combat.turn_states = states
    caster.equipment = deepcopy(PLATE)
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    moved = await post_with_ready_release(client, url, '/move', headers=headers,
        json={'entity_id': ally.id, 'to_x': 5, 'to_y': 6, **await combat_turn_intent(session.id)})
    assert moved.status_code == 200, moved.text
    await db_session.refresh(caster); await db_session.refresh(ally)
    assert caster.spell_slots['1st'] == 2 and caster.equipment == PLATE
    assert ally.condition_durations['mage_armor']['source_id'] == caster.id
    replay = await client.post(url+'/ready-action', headers=headers, json=request)
    assert replay.status_code == 200, replay.text
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 2


async def test_ai_companion_revalidates_armor_before_spending(client, db_session, fighter_battle, monkeypatch):
    from tests.integration.test_ai_control_handoff_budget import setup, control
    _, caster, _, headers = fighter_battle
    url, _ = await knight(db_session, fighter_battle)
    _, base, decisions = await setup(client, db_session, fighter_battle, monkeypatch)
    decisions.return_value = {'action_type': 'spell', 'action_name': '魔法护甲', 'spell_level': 1,
        'target_id': caster.id, '_planned': True}
    caster.char_class, caster.subclass, caster.equipment = 'Wizard', None, deepcopy(PLATE)
    await db_session.commit()
    await control(client, fighter_battle, 'ai')
    result = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 3 and 'mage_armor' not in caster.conditions


@pytest.mark.parametrize('swap', [False, True])
async def test_real_monster_spell_uses_original_armor_only(client, db_session, ai_rays, combat_server_dice, swap):
    from services.game_combat_setup_service import build_enemy_from_module
    session, combat, _, ward, decision = ai_rays
    enemy = build_enemy_from_module({'name': 'Armored mage', 'hp': 100, 'known_spells': ['灼热射线'],
        'spell_slots': {'2nd': 2}, 'equipment': {'armor': [{'name': 'Chain Mail'}]}})
    # Keep the actual builder-generated identity in both the encounter and turn.
    combat.turn_order = [{**combat.turn_order[0], 'character_id': enemy['id']}, *combat.turn_order[1:]]
    combat.entity_positions = {**combat.entity_positions, enemy['id']: combat.entity_positions['target']}
    if swap:
        enemy['equipment']['armor'] = [{'name': 'Plate'}]
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    ward.known_spells = []
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[3])
    response = await client.post(f'/game/combat/{session.id}/ai-turn', headers=ai_rays[2],
        json={'expected_turn_token': f"1:0:{enemy['id']}"})
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots']['2nd'] == (2 if swap else 1)
    assert decision.await_count == 1


@pytest.mark.parametrize('paid', [False, True])
async def test_counterspell_original_receipt_or_decline_after_armor_change(client, db_session,
        ai_rays, combat_server_dice, combat_reaction_intent, paid):
    from services.character_control_service import set_character_control
    session, combat, headers, ward, decision = ai_rays
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 1}
    set_character_control(session, ward, user_id=ward.user_id)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await ai_cast(client, ai_rays)
    assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
    request = await combat_reaction_intent(session.id, {'character_id': ward.id, 'reaction_type': 'counterspell'})
    url = f'/game/combat/{session.id}'
    if paid:
        result = await client.post(url+'/reaction', headers=headers, json=request)
        assert result.status_code == 200, result.text
    ward.equipment = deepcopy(PLATE)
    await db_session.commit()
    replay = await client.post(url+'/reaction', headers=headers, json=request)
    if paid:
        assert replay.json() == result.json()
    else:
        assert replay.status_code == 409 and '熟练' in replay.text, replay.text
        declined = await client.post(url+'/reaction', headers=headers, json={**request, 'reaction_type': 'decline'})
        assert declined.status_code == 200, declined.text
        assert (await ai_cast(client, ai_rays))['damage'] == 18
    await db_session.refresh(ward)
    assert ward.spell_slots['3rd'] == int(not paid) and decision.await_count == 1


@pytest.mark.parametrize('paid', [False, True])
async def test_feather_fall_unpaid_armor_recheck_and_paid_replay(client, db_session, falling, paid):
    session, caster, target, headers, url, request = falling
    if paid:
        result = await client.post(url+'/exploration-reaction', headers=headers, json=request)
        assert result.status_code == 200, result.text
    caster.equipment = deepcopy(PLATE)
    await db_session.commit()
    replay = await client.post(url+'/exploration-reaction', headers=headers, json=request)
    if paid:
        assert replay.json() == result.json()
    else:
        assert replay.status_code == 409 and '熟练' in replay.text, replay.text
        declined = await client.post(url+'/exploration-reaction', headers=headers, json={**request, 'reaction_type': 'decline'})
        assert declined.status_code == 200, declined.text
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == int(not paid)


async def test_multiplayer_armor_failure_and_receipt_follow_current_controller(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, caster, combat, headers, _, ward = shield_battle
    guest = User(username='armor-guest', password_hash='unused')
    db_session.add(guest); await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, role='host', character_id=caster.id),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url, _, _, _, _ = await start(client, db_session, shield_battle, combat_turn_intent, monkeypatch, kind='character')
    saved = await prompt(client, url, headers, ward)
    request = choice(ward, combat, saved, 'absorb_elements')
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url+'/reaction', headers=guest_headers, json=request)).status_code == 403
    await db_session.refresh(session); await db_session.refresh(ward)
    set_character_control(session, ward, user_id=guest.id)
    ward.equipment = deepcopy(PLATE)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers, json=request)).status_code == 403
    denied = await client.post(url+'/reaction', headers=guest_headers, json=request)
    assert denied.status_code == 409 and '熟练' in denied.text, denied.text
    decline = {**request, 'reaction_type': 'decline'}
    done = await client.post(url+'/reaction', headers=guest_headers, json=decline)
    assert done.status_code == 200, done.text
    assert (await client.post(url+'/reaction', headers=guest_headers, json=decline)).json() == done.json()
    assert (await client.post(url+'/reaction', headers=headers, json=decline)).status_code == 403
    await db_session.refresh(ward)
    assert ward.spell_slots['1st'] == 3 and ward.hp_current == 82
