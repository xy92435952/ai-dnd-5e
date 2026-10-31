"""Persisted casts survive catalog renames without changing original receipts."""
from copy import deepcopy

import pytest
from sqlalchemy.orm.attributes import flag_modified

from services.spell_service import SPELL_REGISTRY
from tests.integration.test_spell_identity_casting import legacy_battle, sid
from tests.integration.test_third_caster_endpoints import created_knight  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_ai_scorching_ray import ai_rays  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


def rename(monkeypatch, old='魔法飞弹', new='新译飞弹'):
    spell = deepcopy(SPELL_REGISTRY[old])
    monkeypatch.delitem(SPELL_REGISTRY, old)
    monkeypatch.setitem(SPELL_REGISTRY, new, spell)


async def historical_record(db, combat, actor_id, key):
    await db.refresh(combat)
    states = deepcopy(combat.turn_states)
    states[actor_id][key].pop('spell_identity', None)
    combat.turn_states = states
    flag_modified(combat, 'turn_states')
    await db.commit()


@pytest.mark.parametrize('legacy', [True, False])
async def test_pending_confirm_after_catalog_rename_keeps_receipt_and_cost(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice, monkeypatch, legacy):
    hero, combat, headers, body = await legacy_battle(db_session, created_knight, sample_session, sample_user)
    url = f'/game/combat/{sample_session.id}'
    combat_server_dice(damage=[3])
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    if legacy:
        await historical_record(db_session, combat, hero.id, 'pending_spell')
    rename(monkeypatch)
    await db_session.refresh(combat)
    original = deepcopy(combat.turn_states[hero.id]['pending_spell'])
    assert original['spell_name'] == '魔法飞弹'
    assert (await client.get(url, headers=headers)).status_code == 200
    assert (await client.post(url + '/spell-roll', headers=headers, json=body)).json() == prepared.json()
    assert (await client.post(url + '/spell-roll', headers=headers,
        json={**body, 'spell_name': '新译飞弹'})).status_code == 409
    confirmed = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=confirmed)
    assert result.status_code == 200, result.text
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirmed)).json() == result.json()
    await db_session.refresh(hero)
    await db_session.refresh(sample_session)
    assert hero.spell_slots == {'1st': 1}
    assert sample_session.game_state['enemies'][0]['hp_current'] == 188
    assert hero.known_spells == ['旧飞弹', 'Shield', 'Burning Hands']


@pytest.mark.parametrize('broken', ['missing', 'conflict'])
async def test_invalid_saved_identity_preserves_pending_before_cost(client, db_session,
        created_knight, sample_session, sample_user, monkeypatch, broken):
    hero, combat, headers, body = await legacy_battle(db_session, created_knight, sample_session, sample_user)
    url = f'/game/combat/{sample_session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await db_session.refresh(combat)
    if broken == 'missing':
        monkeypatch.delitem(SPELL_REGISTRY, '魔法飞弹')
    else:
        states = deepcopy(combat.turn_states)
        states[hero.id]['pending_spell']['spell_identity']['spell_id'] = sid('Shield')
        combat.turn_states = states
        flag_modified(combat, 'turn_states')
        await db_session.commit()
    before = deepcopy(combat.turn_states)
    result = await client.post(url + '/spell-confirm', headers=headers,
        json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert result.status_code == 409, result.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.turn_states == before and hero.spell_slots == {'1st': 2}


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('rename_at', ['held', 'defense'])
@pytest.mark.parametrize('legacy', [True, False])
async def test_ready_rename_preserves_paid_hold_defense_and_move_receipts(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, caster_kind, rename_at, legacy):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source = await prepare(client, db_session, shield_battle, combat_turn_intent,
        caster_kind=caster_kind, missile=True)
    if legacy:
        await historical_record(db_session, combat, source, 'ready_action')
    await db_session.refresh(combat)
    ready = deepcopy(combat.turn_states[source]['ready_action'])
    await db_session.refresh(caster)
    original_hold = caster.concentration if caster_kind == 'character' else session.game_state['enemies'][0]['concentration']
    assert original_hold and '魔法飞弹' in original_hold
    if rename_at == 'held':
        rename(monkeypatch)
    combat_server_dice(damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['pending_movement'], waiting.text
    if rename_at == 'defense':
        rename(monkeypatch)
    assert (await client.get(url, headers=headers)).status_code == 200
    answer = choice(ward, combat, waiting.json()['reaction_prompt'], 'decline')
    result = await client.post(url + '/reaction', headers=headers, json=answer)
    assert result.status_code == 200, result.text
    assert result.json()['damage'] == 12, result.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == result.json()
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == result.json()['movement_result']
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert ward.hp_current == 88
    actor = caster if caster_kind == 'character' else session.game_state['enemies'][0]
    assert (actor.spell_slots if caster_kind == 'character' else actor['spell_slots']) == {'1st': 2}
    assert (actor.concentration if caster_kind == 'character' else actor['concentration']) is None
    assert ready['spell_name'] == '魔法飞弹'
    assert combat.turn_states[source]['reaction_used']
    assert 'ready_action' not in combat.turn_states[source]


@pytest.mark.parametrize('legacy', [True, False])
@pytest.mark.parametrize('rays', [True, False])
async def test_paid_ai_defense_uses_saved_identity_and_original_dice(client, db_session,
        ai_rays, combat_server_dice, monkeypatch, legacy, rays):
    session, combat, headers, ward, decision = ai_rays
    old_name = '灼热射线' if rays else '魔法飞弹'
    decision.return_value.update(action_name=old_name, spell_level=2 if rays else 1)
    if not rays:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(known_spells=[old_name], spell_slots={'1st': 2})
        session.game_state = {**session.game_state, 'enemies': enemies}
        await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:target'})
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    await db_session.refresh(combat)
    states = deepcopy(combat.turn_states)
    saved = states['target']['ai_spell_continuation']['hit_resolution']
    original_roll = deepcopy(saved['attack_roll'])
    if legacy:
        saved.pop('spell_identity', None)
        combat.turn_states = states
        flag_modified(combat, 'turn_states')
        await db_session.commit()
    rename(monkeypatch, old_name, '改名后的法术')
    # Persisted resolution is paid; later learning changes must not void it.
    await db_session.refresh(session)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['known_spells'] = []
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    prompt = snapshot.json()['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, 'decline')
    result = await client.post(url + '/reaction', headers=headers, json=answer)
    assert result.status_code == 200, result.text
    for _ in range(3):
        if not result.json().get('pending_defense'):
            break
        snapshot = await client.get(url, headers=headers)
        prompt = snapshot.json()['turn_states'][ward.id]['pending_attack_reaction']
        result = await client.post(url + '/reaction', headers=headers,
            json=choice(ward, combat, prompt, 'decline'))
        assert result.status_code == 200, result.text
    assert result.json()['damage'] == (18 if rays else 12)
    replay = await client.post(url + '/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and replay.json()['damage'] == result.json()['damage']
    assert not replay.json()['pending_defense']
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == (82 if rays else 88)
    assert session.game_state['enemies'][0]['spell_slots']['2nd' if rays else '1st'] == 1
    assert decision.await_count == 1
    if rays:
        assert result.json()['dice_result']['dice']['rays'][0]['attack_roll']['d20'] == original_roll['d20']


@pytest.mark.parametrize('legacy', [True, False])
async def test_counterspell_decline_resumes_original_declaration_after_rename(client, db_session,
        ai_shield_battle, combat_server_dice, combat_reaction_intent, monkeypatch, legacy):
    from services.character_control_service import set_character_control
    from services.instant_counterspell_service import windows, save
    session, combat, headers, ward, decision = ai_shield_battle
    set_character_control(session, ward, user_id=session.user_id)
    first_name = '魔法飞弹' if legacy else '第一译名'
    if not legacy:
        rename(monkeypatch, '魔法飞弹', first_name)
    decision.return_value.update(action_name=first_name, spell_level=1)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['known_spells'] = [sid('Magic Missile')]
    session.game_state = {**session.game_state, 'enemies': enemies}
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 1}
    await db_session.commit()
    combat_server_dice(damage=[3])
    url = f'/game/combat/{session.id}'
    body = {'expected_turn_token': '1:0:target'}
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['reaction_prompt']['trigger'] == 'spell_cast'
    if legacy:
        # The current prompt contains only the window ID. Exercise identity
        # fallback in the actual saved cast, not an unused field on that prompt.
        await db_session.refresh(session)
        window = next(iter(windows(session).values()))
        assert window.cast_state['context'].pop('spell_identity')
        window.pending_snapshot['counter_resolution'].pop('spell_identity', None)
        save(session, window)
        await db_session.refresh(combat)
        states = deepcopy(combat.turn_states)
        states['target']['ai_spell_continuation']['counter_resolution'].pop('spell_identity', None)
        combat.turn_states = states
        flag_modified(combat, 'turn_states')
        await db_session.commit()
    rename(monkeypatch, first_name, '第二译名')
    answer = await combat_reaction_intent(session.id, {'character_id': ward.id, 'reaction_type': 'decline'})
    result = await client.post(url + '/reaction', headers=headers, json=answer)
    assert result.status_code == 200, result.text
    result = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['damage'] == 12, result.text
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 88 and ward.spell_slots == {'3rd': 1}
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert decision.await_count == 1


async def test_renamed_paid_cast_survives_two_account_http_delegation(client, db_session,
        shield_battle, sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from tests.integration.test_spell_hit_shield import start
    session, caster, combat, host, body, ward = shield_battle
    guest = User(id=str(uuid4()), username='identity-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    caster.known_spells = ['Magic Missile']
    body.update(spell_name='魔法飞弹', spell_level=1)
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    combat_server_dice(damage=[3])
    url, confirm, waiting = await start(client, shield_battle)
    assert waiting['pending_defense'] and waiting['reaction_prompt'] is None
    rename(monkeypatch)
    private = (await client.get(url, headers=guest_headers)).json()
    assert 'pending_spell' not in private['turn_states'][caster.id]
    answer = choice(ward, combat, private['turn_states'][ward.id]['pending_attack_reaction'], 'decline')
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    # Use the real controller endpoint, rather than editing ownership in the DB.
    delegated = await client.post(f'/game/sessions/{session.id}/characters/{ward.id}/controller',
        headers=guest_headers, json={'kind': 'ai'})
    assert delegated.status_code == 200, delegated.text
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    assert (await client.get(url, headers=host)).status_code == 200
    result = await client.post(url + '/reaction', headers=host, json=answer)
    assert result.status_code == 200 and result.json()['damage'] == 12, result.text
    root = await client.post(url + '/spell-confirm', headers=host, json=confirm)
    assert root.status_code == 200 and root.json()['damage'] == 12 and not root.json()['pending_defense']
    assert (await client.post(url + '/reaction', headers=host, json=answer)).json() == result.json()
    resumed = await client.post(f'/game/sessions/{session.id}/characters/{ward.id}/controller',
        headers=guest_headers, json={'kind': 'human'})
    assert resumed.status_code == 200, resumed.text
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).json() == result.json()
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    assert ward.hp_current == 88 and caster.spell_slots == {'1st': 2}


@pytest.mark.parametrize('broken', ['missing', 'conflict'])
async def test_invalid_ready_identity_rolls_back_triggering_movement(client, db_session,
        shield_battle, combat_turn_intent, monkeypatch, broken):
    session, caster, combat, headers, _, _ = shield_battle
    url, body, source = await prepare(client, db_session, shield_battle, combat_turn_intent, missile=True)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    if broken == 'missing':
        monkeypatch.delitem(SPELL_REGISTRY, '魔法飞弹')
    else:
        states = deepcopy(combat.turn_states)
        states[source]['ready_action']['spell_identity']['spell_id'] = sid('Shield')
        combat.turn_states = states
        flag_modified(combat, 'turn_states')
        await db_session.commit()
    before = deepcopy((combat.turn_states, combat.entity_positions, caster.spell_slots, caster.concentration))
    result = await client.post(url + '/move', headers=headers, json=body)
    assert result.status_code == 409, result.text
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert (combat.turn_states, combat.entity_positions, caster.spell_slots, caster.concentration) == before
    assert (await client.get(url, headers=headers)).status_code == 200
