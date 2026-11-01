"""Real reaction prompts, confirmation, payment and recovery use physical components."""
from copy import deepcopy

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle as unarmored_shield_battle, choice  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_ai_scorching_ray import ai_rays as ai_rays_source, cast as ai_cast  # noqa: F401
from tests.integration.test_ray_damage_reactions import start, prompt, KINDS

pytestmark = pytest.mark.integration
FULL = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}


@pytest.fixture
async def shield_battle(db_session, unarmored_shield_battle):
    # This module isolates hand requirements; its wearer must actually know
    # shields. War Caster alone never grants armor/shield proficiency.
    ward = unarmored_shield_battle[-1]
    ward.char_class, ward.subclass, ward.level = 'Warlock', 'Hexblade', 5
    await db_session.commit()
    return unarmored_shield_battle


@pytest.fixture
async def ai_rays(db_session, ai_rays_source):
    # These tests exercise human component choices; AI Counterspell now resolves
    # automatically unless the companion is explicitly assigned to a human.
    from services.character_control_service import set_character_control
    session, _, _, ward, _ = ai_rays_source
    set_character_control(session, ward, user_id=session.user_id)
    await db_session.commit()
    return ai_rays_source


async def test_existing_ai_spell_counterspell_honors_selected_slot_and_receipt(client, db_session,
        ai_rays, combat_server_dice, combat_reaction_intent):
    session, _, headers, ward, decision = ai_rays
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 1, '4th': 1}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await ai_cast(client, ai_rays)
    assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
    request = await combat_reaction_intent(session.id, {'character_id': ward.id,
        'reaction_type': 'counterspell', 'spell_slot_level': 4})
    url = f'/game/combat/{session.id}/reaction'
    result = await client.post(url, headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert (await client.post(url, headers=headers, json=request)).json() == result.json()
    await db_session.refresh(ward)
    assert ward.spell_slots == {'3rd': 1, '4th': 0} and ward.hp_current == 100
    changed = await client.post(url, headers=headers, json={**request, 'spell_slot_level': 3})
    assert changed.status_code == 409 and decision.await_count == 1


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('reaction', ['shield', 'absorb_elements'])
async def test_saved_reaction_rechecks_hands_and_can_decline_without_cost(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, reaction):
    _, _, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[10 if reaction == 'shield' else 15], damage=[3])
    mode = 'shield_then_absorb' if reaction == 'shield' else 'absorb_elements'
    url, _, _, waiting, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode=mode)
    assert waiting.get('pending_defense') or waiting.get('pending_movement'), waiting
    saved = await prompt(client, url, headers, ward)
    assert reaction in {item['type'] for item in saved['options']}
    original = choice(ward, combat, saved, reaction)
    ward.equipment = deepcopy(FULL)
    await db_session.commit()
    restored = await prompt(client, url, headers, ward)
    assert restored['can_react'] and restored['options'] == []
    if restored['resolution_stage'] == 'before_damage':
        assert restored['damage_without_reaction'] == restored['incoming_damage']
    rejected = await client.post(url+'/reaction', headers=headers, json=original)
    assert rejected.status_code == 409 and '空手' in rejected.text, rejected.text
    await db_session.refresh(ward); await db_session.refresh(combat)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 3
    assert not combat.turn_states[ward.id].get('reaction_used')
    declined = await client.post(url+'/reaction', headers=headers, json=choice(ward, combat, restored, 'decline'))
    assert declined.status_code == 200, declined.text
    assert not declined.json().get('pending_defense') and not declined.json().get('pending_movement')
    await db_session.refresh(ward)
    assert ward.hp_current < 100 and ward.spell_slots['1st'] == 3
    assert (await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, restored, 'decline'))).json() == declined.json()


@pytest.mark.parametrize('blocked', ['silenced', 'gagged', 'full_hands', 'grapple'])
async def test_unavailable_shield_is_never_offered_initially(client, db_session, shield_battle,
        combat_server_dice, blocked):
    from tests.integration.test_spell_hit_shield import start as start_shield
    session, caster, combat, headers, _, ward = shield_battle
    if blocked in {'silenced', 'gagged'}:
        ward.conditions = [blocked]
    else:
        ward.equipment = deepcopy(FULL) if blocked == 'full_hands' else {'shield': {'name': 'Shield'}}
        if blocked == 'grapple':
            caster.conditions = ['grappled']
            caster.condition_durations = {'grappled': {'source_id': ward.id}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    _, _, result = await start_shield(client, shield_battle)
    assert not result.get('pending_defense'), result
    await db_session.refresh(ward)
    assert ward.hp_current < 100 and ward.spell_slots['1st'] == 3


@pytest.mark.parametrize('kind', KINDS)
async def test_absorption_is_somatic_and_war_caster_allows_weapon_shield_hand(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind):
    _, _, combat, headers, _, ward = shield_battle
    ward.equipment, ward.feats, ward.conditions = deepcopy(FULL), ['War Caster'], ['silenced', 'gagged']
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url, _, _, _, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind)
    pending = await prompt(client, url, headers, ward)
    request = choice(ward, combat, pending, 'absorb_elements')
    result = await client.post(url+'/reaction', headers=headers, json=request)
    assert result.status_code == 200, result.text
    await db_session.refresh(ward)
    assert ward.spell_slots['1st'] == 2 and ward.hp_current == 91
    # Replay precedes component revalidation even after losing the exemption.
    ward.feats, ward.derived = [], {**ward.derived, 'feat_effects': {}}
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(ward)
    assert ward.spell_slots['1st'] == 2 and ward.hp_current == 91


@pytest.mark.parametrize('mode', ['empty_silenced', 'war_caster', 'full_hands', 'grapple'])
async def test_counterspell_live_prompt_uses_components_with_actual_grapple_targets(client,
        db_session, ai_rays, combat_server_dice, combat_reaction_intent, mode):
    session, combat, headers, ward, decision = ai_rays
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots, ward.conditions = {'3rd': 1}, ['silenced', 'gagged']
    if mode in {'full_hands', 'war_caster'}: ward.equipment = deepcopy(FULL)
    if mode == 'war_caster': ward.feats = ['War Caster']
    if mode == 'grapple':
        ward.equipment = {'shield': {'name': 'Shield'}}
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(conditions=['grappled'], condition_durations={'grappled': {'source_id': ward.id}})
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await ai_cast(client, ai_rays)
    allowed = mode in {'empty_silenced', 'war_caster'}
    assert bool(waiting.get('reaction_prompt')) is allowed, waiting
    if allowed:
        assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
        request = await combat_reaction_intent(session.id, {'character_id': ward.id, 'reaction_type': 'counterspell'})
        result = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=request)
        assert result.status_code == 200, result.text
    await db_session.refresh(ward)
    assert ward.spell_slots['3rd'] == int(not allowed)
    assert ward.hp_current == (100 if allowed else 82)
    assert decision.await_count == 1


async def test_counterspell_lost_components_preserve_trigger_and_decline_resumes_original_cast(
        client, db_session, ai_rays, combat_server_dice, combat_reaction_intent):
    session, combat, headers, ward, decision = ai_rays
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 1}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await ai_cast(client, ai_rays)
    assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
    request = await combat_reaction_intent(session.id, {'character_id': ward.id, 'reaction_type': 'counterspell'})
    ward.equipment = deepcopy(FULL)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    snapshot = (await client.get(url, headers=headers)).json()
    saved = snapshot['turn_states'][ward.id]['pending_spell_reaction']
    assert saved['can_react'] and saved['options'] == []
    rejected = await client.post(url+'/reaction', headers=headers, json=request)
    assert rejected.status_code == 409 and '空手' in rejected.text, rejected.text
    await db_session.refresh(ward)
    assert ward.spell_slots['3rd'] == 1
    declined = await client.post(url+'/reaction', headers=headers, json={**request, 'reaction_type': 'decline'})
    assert declined.status_code == 200, declined.text
    result = await ai_cast(client, ai_rays)
    assert result['damage'] == 18
    await db_session.refresh(ward); await db_session.refresh(session)
    assert ward.spell_slots['3rd'] == 1 and ward.hp_current == 82
    assert session.game_state['enemies'][0]['spell_slots']['2nd'] == 1 and decision.await_count == 1


@pytest.mark.parametrize('reaction', ['shield', 'absorb_elements'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_reaction_commit_fault_does_not_recheck_paid_components_or_charge_invalid_retry(client,
        db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, reaction, after_commit):
    from sqlalchemy.ext.asyncio import AsyncSession
    _, _, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[10 if reaction == 'shield' else 15], damage=[3])
    url, _, _, _, _ = await start(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
        kind='character', mode='shield_then_absorb' if reaction == 'shield' else 'absorb_elements')
    saved = await prompt(client, url, headers, ward)
    request = choice(ward, combat, saved, reaction)
    original = AsyncSession.commit
    async def fail(db):
        if after_commit: await original(db)
        raise RuntimeError('reaction component commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='reaction component commit fault'):
            await client.post(url+'/reaction', headers=headers, json=request)
    await db_session.refresh(ward); await db_session.refresh(combat)
    assert ward.spell_slots['1st'] == 3 - int(after_commit)
    assert bool(combat.turn_states[ward.id].get('reaction_used')) is after_commit
    ward.equipment = deepcopy(FULL)
    await db_session.commit()
    retry = await client.post(url+'/reaction', headers=headers, json=request)
    assert retry.status_code == (200 if after_commit else 409), retry.text
    if not after_commit:
        result = await client.post(url+'/reaction', headers=headers, json=choice(ward, combat, saved, 'decline'))
        assert result.status_code == 200, result.text
    else:
        assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == retry.json()
    await db_session.refresh(ward)
    assert ward.spell_slots['1st'] == 3 - int(after_commit)


async def test_multiplayer_current_controller_can_decline_invalid_components(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, caster, combat, headers, _, ward = shield_battle
    guest = User(username='reaction-components-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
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
    ward.equipment = deepcopy(FULL)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers, json=request)).status_code == 403
    denied = await client.post(url+'/reaction', headers=guest_headers, json=request)
    assert denied.status_code == 409 and '空手' in denied.text, denied.text
    result = await client.post(url+'/reaction', headers=guest_headers, json={**request, 'reaction_type': 'decline'})
    assert result.status_code == 200, result.text
    assert (await client.post(url+'/reaction', headers=guest_headers,
        json={**request, 'reaction_type': 'decline'})).json() == result.json()
    await db_session.refresh(ward)
    assert ward.spell_slots['1st'] == 3 and ward.hp_current == 82


@pytest.mark.parametrize('after_commit', [False, True])
async def test_counterspell_commit_fault_respects_paid_receipt_before_components(client, db_session,
        ai_rays, combat_server_dice, combat_reaction_intent, monkeypatch, after_commit):
    from services import state_revision_service as endpoint
    session, combat, headers, ward, decision = ai_rays
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 1}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await ai_cast(client, ai_rays)
    assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
    request = await combat_reaction_intent(session.id, {'character_id': ward.id, 'reaction_type': 'counterspell'})
    url = f'/game/combat/{session.id}/reaction'
    original = endpoint.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('counterspell component commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(endpoint, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='counterspell component commit fault'):
            await client.post(url, headers=headers, json=request)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots['3rd'] == 1 - int(after_commit)
    assert bool(combat.turn_states[ward.id].get('reaction_used')) is after_commit
    ward.equipment = deepcopy(FULL)
    await db_session.commit()
    retry = await client.post(url, headers=headers, json=request)
    assert retry.status_code == (200 if after_commit else 409), retry.text
    if after_commit:
        assert (await client.post(url, headers=headers, json=request)).json() == retry.json()
    else:
        declined = await client.post(url, headers=headers, json={**request, 'reaction_type': 'decline'})
        assert declined.status_code == 200, declined.text
        assert (await ai_cast(client, ai_rays))['damage'] == 18
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.spell_slots['3rd'] == 1 - int(after_commit)
    assert ward.hp_current == (100 if after_commit else 82)
    assert session.game_state['enemies'][0]['spell_slots']['2nd'] == 1
    assert decision.await_count == 1
