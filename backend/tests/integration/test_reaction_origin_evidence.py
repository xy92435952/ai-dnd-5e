"""Saved reaction attacks retain origin evidence through choices and replay."""
import asyncio
from copy import deepcopy

import pytest
from sqlalchemy import select

from models import GameLog
from tests.integration.test_reaction_weapon_dice import offered, incoming_battle, cross_ready  # noqa: F401
from tests.integration.test_commanders_strike import begin
from tests.integration.test_opportunity_precision import prepare as opportunity, choice, shield_battle, spell_battle  # noqa: F401
from tests.opportunity_trigger_helpers import post_ai_with_opportunity_release
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


async def evidence_logs(db, session):
    return [deepcopy(row.dice_result) for row in
        (await db.scalars(select(GameLog).where(GameLog.session_id == session.id).order_by(GameLog.id))).all()]


@pytest.mark.parametrize('kind', ['riposte', 'commanders'])
@pytest.mark.parametrize('stage', ['normal', 'before_commit', 'after_commit'])
async def test_saved_weapon_choice_retains_unknown_origin_and_one_log(client, db_session,
        incoming_battle, cross_ready, combat_server_dice, monkeypatch, kind, stage):
    from services import combat_commanders_service, combat_riposte_protection_service
    session, source, actor, combat, headers, original, first, _ = await offered(
        client, db_session, incoming_battle, cross_ready, combat_server_dice, kind, origin=None)
    service = combat_riposte_protection_service if kind == 'riposte' else combat_commanders_service
    await db_session.refresh(session)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['resistances'] = ['nonmagical_slashing']
    session.game_state = {**session.game_state, 'enemies': enemies}
    # This later inventory edit must not change the source captured before the choice.
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True, 'magical': True}]}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    selected = {**original, 'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'],
        'reaction_type': 'gwf_reroll', 'gwf_dice': [0]}
    commit = service.commit_revisioned
    if stage != 'normal':
        async def fault(db, current_session, **kwargs):
            if stage == 'after_commit':
                await commit(db, current_session, **kwargs)
            raise RuntimeError('origin evidence commit fault')
        monkeypatch.setattr(service, 'commit_revisioned', fault)
        combat_server_dice(d20=[1], damage=[6, 4])
        with pytest.raises(RuntimeError, match='origin evidence commit fault'):
            await client.post(url+'/reaction', headers=headers, json=selected)
        monkeypatch.setattr(service, 'commit_revisioned', commit)
    combat_server_dice(d20=[1], damage=[6, 4])
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=selected) for _ in range(2)))
    assert [r.status_code for r in replies] == [200, 200], [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    root = (await client.post(url+'/reaction', headers=headers, json=original)).json()
    effect = root['reaction_effect']
    assert effect['damage'] == effect['raw_damage'] > 0
    assert effect['damage_resolution_components'][0]['unverified_origin_damage'] == effect['damage']
    assert effect['damage_components'][0]['magical'] is None
    logs = await evidence_logs(db_session, session)
    recorded = [log for log in logs if (log or {}).get('damage_resolution_components')]
    assert len(recorded) == 1 and recorded[0]['damage_resolution_components'] == effect['damage_resolution_components']
    await db_session.refresh(session)
    await db_session.refresh(source)
    hp = session.game_state['enemies'][0]['hp_current']
    assert hp == (100 if kind == 'riposte' else 30) - effect['damage']
    assert source.class_resources['superiority_dice_remaining'] == (2 if kind == 'riposte' else 3)
    assert (await client.post(url+'/reaction', headers=headers, json=original)).json() == root
    assert await evidence_logs(db_session, session) == logs


@pytest.mark.parametrize('origin', [None, False, True])
async def test_commanded_attack_evidence_is_owned_and_matches_defense(client, db_session,
        cross_ready, combat_server_dice, origin):
    session, hero, actor, combat, _, host, guest = cross_ready
    url, _, selected, _ = await begin(client, db_session, cross_ready)
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'magical': origin}]}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['resistances'] = ['nonmagical_slashing']
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=host, json=selected)).status_code == 403
    combat_server_dice(d20=[15], damage=[4, 3])
    response = await client.post(url+'/reaction', headers=guest, json=selected)
    assert response.status_code == 200, response.text
    result = response.json()
    effect = result['reaction_effect']
    assert effect['damage'] == (effect['raw_damage']//2 if origin is False else effect['raw_damage'])
    assert bool(effect.get('damage_resolution_components')) is (origin is None)
    assert result['dice_result'] == effect
    assert (await client.post(url+'/reaction', headers=guest, json=selected)).json() == result


async def test_opportunity_precision_saves_origin_evidence_in_movement_and_log(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, request, _ = await opportunity(client, db_session,
        shield_battle, combat_turn_intent, monkeypatch)
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'magical': None}]}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['resistances'] = ['nonmagical_slashing']
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert first.status_code == 200, first.text
    selected = choice(actor, combat, first.json()['reaction_prompt'])
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'magical': True}]}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url+'/reaction', headers=headers, json=selected)
    assert response.status_code == 200, response.text
    attack = response.json()['movement_result']['opportunity_attacks'][0]
    assert attack['damage'] == 6
    assert attack['damage_resolution_components'][0]['unverified_origin_damage'] == 6
    logs = await evidence_logs(db_session, session)
    recorded = [log for log in logs if (log or {}).get('opportunity')]
    assert len(recorded) == 1 and recorded[0]['damage_resolution_components'] == attack['damage_resolution_components']
    assert (await client.post(url+'/reaction', headers=headers, json=selected)).json() == response.json()
    assert await evidence_logs(db_session, session) == logs


async def test_character_ready_immediate_damage_persists_incoming_evidence(client, db_session,
        cross_ready, combat_server_dice):
    session, hero, actor, combat, body, host, guest = cross_ready
    hero.class_resources, hero.concentration = {}, None
    hero.known_spells = []
    hero.derived = {**hero.derived, 'resistances': ['nonmagical_piercing']}
    actor.concentration = None
    actor.equipment = {'weapons': [{'name': 'Javelin', 'equipped': True, 'magical': None}]}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[3])
    url = f'/game/combat/{session.id}'
    response = await post_with_ready_release(client, url, '/move', headers=host, ready_headers=guest, json=body)
    assert response.status_code == 200, response.text
    attack = response.json()['ready_action_results'][0]
    component = attack['incoming_attack']['damage_resolution_components'][0]
    assert component['unverified_origin_damage'] == attack['damage'] > 0
    logs = await evidence_logs(db_session, session)
    recorded = [log for log in logs if (log or {}).get('type') == 'ready_action' and log.get('applied')]
    assert recorded[-1]['incoming_attack']['damage_resolution_components'] == [component]
    assert (await client.post(url+'/move', headers=host, json=body)).json() == response.json()


@pytest.mark.parametrize('kind', ['character_to_enemy', 'enemy_to_enemy', 'enemy_to_character'])
async def test_ready_direct_paths_persist_evidence_without_incoming_window(db_session,
        cross_ready, combat_server_dice, kind):
    from services.combat_ready_action_service import _resolve_ready_attack, build_ready_attack_payload
    from services.combat_service import CombatService
    session, hero, actor, combat, _, _, _ = cross_ready
    actor.concentration = None
    actor.equipment = {'weapons': [{'name': 'Javelin', 'equipped': True, 'magical': None}]}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(resistances=['nonmagical_piercing'], derived={'ac': 10, 'hp_max': 100})
    source = {'id': 'source', 'name': 'Unknown claw', 'hp_current': 100, 'conditions': [],
        'derived': {'ac': 10, 'hp_max': 100}, 'actions': [{'name': 'Claw', 'natural': True,
            'type': 'melee_attack', 'attack_bonus': 8, 'damage_dice': '1d10', 'damage_type': 'piercing'}]}
    enemies.append(source)
    hero.class_resources, hero.concentration = {}, None
    hero.derived = {**hero.derived, 'resistances': ['nonmagical_piercing']}
    session.game_state = {**session.game_state, 'enemies': enemies}
    source_id = actor.id if kind.startswith('character') else 'source'
    target_id = hero.id if kind.endswith('character') else 'enemy'
    combat.entity_positions = {source_id: {'x': 5, 'y': 5}, target_id: {'x': 6, 'y': 5}}
    ready = build_ready_attack_payload(actor_id=source_id, actor_name='Source', target_id=target_id, target_name='Target')
    state = {'ready_action': ready}
    combat.turn_states = {source_id: state}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[3])
    result = await _resolve_ready_attack(db=db_session, session=session, combat=combat,
        turn_state=state, actor_id=source_id, moving_id=target_id, ready_action=ready,
        enemies=enemies, combat_service=CombatService(), has_ally_adjacent_to=lambda *_: False)
    assert result and result['damage'] > 0
    evidence = result['damage_resolution_components']
    assert evidence[0]['unverified_origin_damage'] == result['damage']
    await db_session.commit()
    recorded = [row for row in await evidence_logs(db_session, session) if (row or {}).get('type') == 'ready_action']
    assert recorded[-1]['damage_resolution_components'] == evidence
