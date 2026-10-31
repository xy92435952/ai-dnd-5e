"""Raw command fingerprints survive reference normalization and response loss."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
import pytest

from services.spell_reference_service import RECORD_KEY, reference_identity
from tests.integration.test_third_caster_endpoints import created_knight, _prepare_battle  # noqa: F401

pytestmark = pytest.mark.integration


def sid(name):
    return reference_identity(name)['spell_id']


async def legacy_battle(db, created, session, user, multiplayer=False):
    hero, headers, _ = created
    hero.known_spells = ['旧飞弹', 'Shield', 'Burning Hands']
    hero.cantrips = [sid('Fire Bolt'), 'Mage Hand']
    hero.class_resources = {RECORD_KEY: {'version': 1, 'bindings': {'旧飞弹': sid('Magic Missile')}},
        'second_wind_used': True}
    combat = await _prepare_battle(db, hero, session, user, multiplayer)
    body = {'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': hero.id,
        'expected_turn_token': f'1:0:{hero.id}', 'spell_name': sid('Magic Missile'),
        'spell_level': 1, 'target_id': 'target'}
    return hero, combat, headers, body


@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('multiplayer', [False, True])
async def test_old_binding_casts_by_id_with_original_fingerprint_and_no_free_spell(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice, route, multiplayer):
    hero, combat, headers, body = await legacy_battle(db_session, created_knight, sample_session, sample_user, multiplayer)
    before = deepcopy((hero.known_spells, hero.cantrips, hero.class_resources))
    combat_server_dice(d20=[12], damage=[3])
    url = f'/game/combat/{sample_session.id}'
    denied = await client.post(url + '/' + route, headers=headers,
        json={**body, 'spell_name': sid('Ray of Frost'), 'spell_level': 0})
    assert denied.status_code == 400 and ('尚未学习' in denied.text or 'spell-roll' in denied.text)
    denied = await client.post(url + '/spell-roll', headers=headers,
        json={**body, 'spell_name': sid('Find Familiar')})
    assert denied.status_code == 400 and '未知法术' in denied.text
    result = await client.post(url + '/' + route, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert (await client.post(url + '/' + route, headers=headers, json={**body, 'spell_name': 'Magic Missile'})).status_code == 409
    if route == 'spell-roll':
        assert result.json()['dice_result']['spell_name'] == '魔法飞弹'
        confirm = {'pending_spell_id': result.json()['pending_spell_id']}
        done = await client.post(url + '/spell-confirm', headers=headers, json=confirm)
        assert done.status_code == 200, done.text
        assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json() == done.json()
    else:
        assert (await client.post(url + '/spell', headers=headers, json=body)).json() == result.json()
    await db_session.refresh(hero)
    await db_session.refresh(sample_session)
    await db_session.refresh(combat)
    assert hero.spell_slots == {'1st': 1}
    assert sample_session.game_state['enemies'][0]['hp_current'] == 188
    assert combat.turn_states[hero.id]['action_used']
    assert (hero.known_spells, hero.cantrips, hero.class_resources) == before


@pytest.mark.parametrize('fault', ['before_commit', 'after_commit'])
async def test_identity_cast_confirm_response_loss_recovers_once(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice, monkeypatch, fault):
    from api.combat import spell_rolls
    hero, combat, headers, body = await legacy_battle(db_session, created_knight, sample_session, sample_user)
    combat_server_dice(d20=[12], damage=[3])
    url = f'/game/combat/{sample_session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    confirm = {'pending_spell_id': prepared.json()['pending_spell_id']}
    original = spell_rolls.commit_revisioned
    async def failed_commit(db, *args, **kwargs):
        if fault == 'after_commit':
            await original(db, *args, **kwargs)
        else:
            await db.rollback()
        raise HTTPException(503, 'Synthetic response loss')
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', failed_commit)
    failed = await client.post(url + '/spell-confirm', headers=headers, json=confirm)
    assert failed.status_code == 503, failed.text
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(sample_session)
    assert hero.spell_slots == {'1st': 2 if fault == 'before_commit' else 1}
    assert sample_session.game_state['enemies'][0]['hp_current'] == (200 if fault == 'before_commit' else 188)
    assert (await client.get(url, headers=headers)).status_code == 200
    result = await client.post(url + '/spell-confirm', headers=headers, json=confirm)
    assert result.status_code == 200, result.text
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json() == result.json()
    await db_session.refresh(hero)
    await db_session.refresh(sample_session)
    assert hero.spell_slots == {'1st': 1} and sample_session.game_state['enemies'][0]['hp_current'] == 188


async def test_ready_id_is_paid_once_and_conflicting_record_fails_before_cost(client, db_session,
        created_knight, sample_session, sample_user):
    hero, combat, headers, cast = await legacy_battle(db_session, created_knight, sample_session, sample_user)
    url = f'/game/combat/{sample_session.id}/ready-action'
    body = {key: value for key, value in cast.items() if key != 'caster_id'}
    body.update(entity_id=hero.id, action_type='spell', trigger='target_moves')
    resources = deepcopy(hero.class_resources)
    hero.class_resources = {RECORD_KEY: {'version': 1, 'bindings': {'Shield': sid('Sleep')}}}
    await db_session.commit()
    denied = await client.post(url, headers=headers, json=body)
    assert denied.status_code == 409 and '冲突' in denied.text
    await db_session.refresh(hero)
    assert hero.spell_slots == {'1st': 2} and not hero.concentration
    hero.class_resources = resources
    await db_session.commit()
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert result.json()['ready_action']['spell_name'] == '魔法飞弹'
    assert result.json()['ready_action']['slot_already_consumed'] is True
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()
    assert (await client.post(url, headers=headers, json={**body, 'spell_name': '旧飞弹'})).status_code == 409
    await db_session.refresh(hero)
    assert hero.spell_slots == {'1st': 1}


@pytest.mark.parametrize('learned', [True, False])
async def test_ai_resolves_identity_before_rules_and_does_not_grant_unlearned_spell(db_session, client,
        created_knight, sample_session, sample_user, combat_server_dice, learned):
    from services.combat_ai_spell_service import resolve_ai_spell_action
    hero, combat, _, _ = await legacy_battle(db_session, created_knight, sample_session, sample_user)
    if not learned:
        hero.known_spells = ['Shield']
    combat_server_dice(d20=[12], damage=[3])
    enemies = deepcopy(sample_session.game_state['enemies'])
    decision = {'action_type': 'spell', 'action_name': sid('Magic Missile'), 'spell_level': 1}
    original = deepcopy(decision)
    result = await resolve_ai_spell_action(db_session, session=sample_session, actor_name=hero.name,
        is_enemy=False, caster=hero, actor_derived=hero.derived, decided_target_id='target', decided_reason='QA',
        decision=decision, state=sample_session.game_state, enemies=enemies, enemies_alive=enemies,
        all_characters=[hero], combat=combat, positions=combat.entity_positions, turn_states=combat.turn_states)
    assert bool(result) is learned
    assert hero.spell_slots == {'1st': 1 if learned else 2}
    assert enemies[0]['hp_current'] == (188 if learned else 200)
    assert decision == original


async def test_enemy_id_cast_still_offers_counterspell_and_replays_reaction(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    hero, combat, headers, _ = await legacy_battle(db_session, created_knight, sample_session, sample_user)
    hero.known_spells = [sid('Counterspell')]
    hero.spell_slots = {'3rd': 1}
    old_hp = hero.hp_current
    enemy = {**sample_session.game_state['enemies'][0], 'spell_slots': {'1st': 2},
        'known_spells': [sid('Magic Missile')], 'conditions': []}
    sample_session.game_state = {**sample_session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': sid('Magic Missile'),
        'target_id': hero.id, 'reason': 'QA'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[12], damage=[3])
    url = f'/game/combat/{sample_session.id}'
    pending = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:1:target'})
    assert pending.status_code == 200, pending.text
    assert pending.json().get('reaction_prompt'), pending.text
    assert pending.json()['reaction_prompt']['spell_name'] == '魔法飞弹'
    await db_session.refresh(combat)
    saved = combat.turn_states[hero.id]['pending_spell_reaction']
    from services.instant_counterspell_service import windows
    await db_session.refresh(sample_session)
    window = windows(sample_session)[saved['instant_spell_id']]
    assert window.pending_snapshot['decision']['action_name'] == sid('Magic Missile')
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': 'target',
        'pending_reaction_id': saved['pending_reaction_id'], 'reaction_type': 'counterspell'}
    done = await client.post(url + '/reaction', headers=headers, json=choice)
    assert done.status_code == 200, done.text
    assert (await client.post(url + '/reaction', headers=headers, json=choice)).json() == done.json()
    await db_session.refresh(hero)
    assert hero.spell_slots == {'3rd': 0} and hero.hp_current == old_hp
    assert decision.await_count == 1


async def test_preparing_old_binding_advances_correct_time_once(client, db_session,
        sample_session, sample_character, sample_user):
    from tests.integration.test_spell_preparation_timing import wizard, prepare
    from tests.integration.test_campaign_character_commands import headers
    from services.gameplay_domain import initialize_gameplay, read_gameplay_state
    await wizard(db_session, sample_character)
    sample_character.known_spells = ['旧飞弹', 'Shield']
    sample_character.prepared_spells = ['Shield']
    sample_character.class_resources = {RECORD_KEY: {'version': 1, 'bindings': {'旧飞弹': sid('Magic Missile')}}}
    initialize_gameplay(sample_session, [sample_character])
    await db_session.commit()
    auth = await headers(client, sample_user)
    saved_preparation = deepcopy(sample_character.prepared_spells)
    saved_resources = deepcopy(sample_character.class_resources)
    snapshot = await client.get(f'/game/sessions/{sample_session.id}', headers=auth)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['player']['prepared_spells'] == saved_preparation
    assert snapshot.json()['player']['class_resources'][RECORD_KEY] == saved_resources[RECORD_KEY]
    result, body = await prepare(client, sample_character, auth, [sid('Magic Missile')])
    assert result.status_code == 200, result.text
    assert result.json()['prepared_spells'] == ['旧飞弹']
    assert result.json()['preparation_minutes'] == 1
    assert (await client.patch(f'/characters/{sample_character.id}/prepared-spells', headers=auth, json=body)).json() == result.json()
    await db_session.refresh(sample_session)
    await db_session.refresh(sample_character)
    assert read_gameplay_state(sample_session).world.clock.elapsed_minutes == 1
    assert sample_character.spell_slots == {'1st': 0, '2nd': 0}


async def test_same_preparation_under_different_names_does_not_spend_time_or_rewrite_save(client, db_session,
        sample_session, sample_character, sample_user):
    from tests.integration.test_spell_preparation_timing import wizard, prepare
    from tests.integration.test_campaign_character_commands import headers
    from services.gameplay_domain import initialize_gameplay, read_gameplay_state
    await wizard(db_session, sample_character)
    sample_character.known_spells = ['旧飞弹']
    sample_character.prepared_spells = ['Magic Missile']
    sample_character.class_resources = {RECORD_KEY: {'version': 1, 'bindings': {'旧飞弹': sid('Magic Missile')}}}
    initialize_gameplay(sample_session, [sample_character])
    await db_session.commit()
    auth = await headers(client, sample_user)
    result, body = await prepare(client, sample_character, auth, [sid('Magic Missile')])
    assert result.status_code == 200, result.text
    assert result.json()['status'] == 'unchanged' and result.json()['preparation_minutes'] == 0
    assert result.json()['prepared_spells'] == ['Magic Missile']
    assert (await client.patch(f'/characters/{sample_character.id}/prepared-spells', headers=auth, json=body)).json() == result.json()
    await db_session.refresh(sample_session)
    await db_session.refresh(sample_character)
    state = read_gameplay_state(sample_session)
    assert state.world.clock.elapsed_minutes == 0 and str(sample_character.id) in state.rests.preparation_windows
    assert sample_character.prepared_spells == ['Magic Missile'] and sample_character.known_spells == ['旧飞弹']
