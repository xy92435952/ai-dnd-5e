"""Real AI-turn HTTP execution, per-ray state, and reaction replay."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_ai_war_magic import knight, control, fighter_battle, setup  # noqa: F401
from tests.integration.test_ai_weapon_range import arm, maneuver_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def ai_rays(db_session, ai_shield_battle):
    session, combat, headers, ward, decision = ai_shield_battle
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(known_spells=['灼热射线'], spell_slots={'2nd': 2, '3rd': 2, '9th': 2})
    session.game_state = {**session.game_state, 'enemies': enemies}
    decision.return_value.update(action_name='灼热射线', spell_level=2)
    await db_session.commit()
    return ai_shield_battle


async def cast(client, battle):
    session, _, headers, _, _ = battle
    response = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:target'})
    assert response.status_code == 200, response.text
    assert 'ray_sequence' not in str(response.json())
    return response.json()


async def test_lost_initial_response_recovers_pending_ray_without_new_ai_or_slot(client,
        db_session, ai_rays, combat_server_dice, monkeypatch):
    session, combat, headers, ward, decision = ai_rays
    combat_server_dice(d20=[10], damage=[3])
    import api.combat.ai_turn as endpoint
    commit = endpoint.commit_revisioned
    async def lost(db, session, **kwargs):
        await commit(db, session, **kwargs)
        raise RuntimeError('lost initial ray response')
    monkeypatch.setattr(endpoint, 'commit_revisioned', lost)
    with pytest.raises(RuntimeError, match='lost initial ray'):
        await cast(client, ai_rays)
    monkeypatch.setattr(endpoint, 'commit_revisioned', commit)
    url = f'/game/combat/{session.id}'
    assert (await client.post(url + '/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:target'})).status_code == 409
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['damage'] == 0, done.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots']['2nd'] == 1 and decision.await_count == 1


@pytest.mark.parametrize('kind', ['counterspell', 'decline'])
async def test_counterspell_intercepts_one_cast_before_any_rays(client, db_session, ai_rays,
        combat_server_dice, combat_reaction_intent, kind):
    session, _, headers, ward, decision = ai_rays
    from services.character_control_service import set_character_control
    set_character_control(session, ward, user_id=ward.user_id)
    ward.known_spells, ward.prepared_spells = ['Counterspell'], ['Counterspell']
    ward.spell_slots = {'3rd': 1}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await cast(client, ai_rays)
    assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
    url = f'/game/combat/{session.id}'
    request = await combat_reaction_intent(session.id, {'character_id': ward.id, 'reaction_type': kind})
    reaction = await client.post(url + '/reaction', headers=headers, json=request)
    assert reaction.status_code == 200, reaction.text
    if kind == 'decline':
        result = await cast(client, ai_rays)
        assert len(result['dice_result']['dice']['rays']) == 3 and result['damage'] == 18
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == (100 if kind == 'counterspell' else 82)
    assert session.game_state['enemies'][0]['spell_slots']['2nd'] == 1
    assert decision.await_count == 1


@pytest.mark.parametrize('level,count', [(2, 3), (3, 4), (9, 10)])
async def test_enemy_cast_rolls_each_ray_and_pays_once(client, db_session, ai_rays, combat_server_dice, level, count):
    session, combat, _, ward, decision = ai_rays
    ward.known_spells = []
    ward.hp_current, ward.derived = 200, {**ward.derived, 'hp_max': 200}
    decision.return_value['spell_level'] = level
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    done = await cast(client, ai_rays)
    rays = done['dice_result']['dice']['rays']
    assert len(rays) == count and done['damage'] == count * 6
    assert [r['index'] for r in rays] == list(range(1, count + 1))
    assert [r['target_state']['new_hp'] for r in rays] == [200 - 6 * n for n in range(1, count + 1)]
    assert done['target_results'][0]['damage'] == count * 6
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['spell_slots'][{2: '2nd', 3: '3rd', 9: '9th'}[level]] == 1
    assert combat.current_turn_index == 1 and decision.await_count == 1


async def test_two_defenders_then_return_to_first_preserves_order_and_receipts(client, db_session,
        ai_rays, shield_battle, combat_server_dice):
    session, combat, headers, first, decision = ai_rays
    _, second, _, _, _, _ = shield_battle
    second.hp_current = 100
    second.derived = {**second.derived, 'ac': 15, 'hp_max': 100}
    second.spell_slots, second.known_spells = {'1st': 2}, ['Shield']
    decision.return_value['_ray_targets'] = [first.id, second.id, first.id]
    await db_session.commit()
    combat_server_dice(d20=[10, 10, 20], damage=[3])
    pending = await cast(client, ai_rays)
    url = f'/game/combat/{session.id}/reaction'
    one = choice(first, combat, pending['reaction_prompt'])
    waiting = await client.post(url, headers=headers, json=one)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['pending_defense'] and waiting.json()['reaction_prompt'] is None
    snapshot = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    prompt = snapshot['turn_states'][second.id]['pending_attack_reaction']
    two = choice(second, combat, prompt)
    done = await client.post(url, headers=headers, json=two)
    assert done.status_code == 200, done.text
    rays = done.json()['dice_result']['dice']['rays']
    assert [r['target_id'] for r in rays] == [first.id, second.id, first.id]
    assert [r['damage'] for r in rays] == [0, 0, 12]
    totals = {t['target_id']: t for t in done.json()['target_results']}
    assert totals[first.id]['damage'] == 12 and totals[first.id]['new_hp'] == 88
    assert totals[second.id]['damage'] == 0 and totals[second.id]['new_hp'] == 100
    replay = (await client.post(url, headers=headers, json=one)).json()
    assert not replay['pending_save'] and replay['target_results'] == done.json()['target_results']
    assert decision.await_count == 1


@pytest.mark.parametrize('mode', ['resistance', 'concentration', 'death_saves', 'prone_far', 'weapon_critical', 'paralyzed_near'])
async def test_ai_rays_use_live_defenses_and_independent_damage_events(client, db_session,
        ai_rays, combat_server_dice, mode):
    from sqlalchemy import select
    from models import GameLog
    from services.dnd_rules import get_life_state
    session, combat, _, ward, _ = ai_rays
    ward.known_spells = []
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['derived']['crit_threshold'] = 18
    session.game_state = {**session.game_state, 'enemies': enemies}
    if mode == 'resistance':
        ward.derived = {**ward.derived, 'resistances': ['fire']}
        ward.class_resources = {**ward.class_resources, 'temporary_hp': 5}
    if mode == 'concentration':
        ward.concentration = 'Bless'
    if mode == 'death_saves':
        ward.hp_current = 1
    if mode == 'prone_far':
        ward.conditions = ['prone']
    if mode == 'paralyzed_near':
        ward.conditions = ['paralyzed']
        combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 2, 'y': 1}}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[3])
    done = await cast(client, ai_rays)
    rays = done['dice_result']['dice']['rays']
    assert len(rays) == 3
    await db_session.refresh(ward)
    if mode == 'resistance':
        assert [r['damage'] for r in rays] == [3, 3, 3] and ward.hp_current == 96
    if mode == 'concentration':
        logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id, GameLog.log_type == 'dice'))).all()
        assert len([l for l in logs if (l.dice_result or {}).get('type') == 'concentration']) == 3
    if mode == 'death_saves':
        assert get_life_state(ward) == 'dying' and ward.death_saves['failures'] == 2
    if mode == 'prone_far':
        assert all(r['attack_roll']['disadvantage'] and not r['attack_roll']['advantage'] for r in rays)
    if mode == 'weapon_critical':
        assert all(not r['attack_roll']['is_crit'] for r in rays)
    if mode == 'paralyzed_near':
        assert all(r['attack_roll']['is_crit'] for r in rays) and done['damage'] == 36


@pytest.mark.parametrize('level,bonus', [(10, False), (18, True)])
async def test_knight_ai_finishes_cast_once_then_earns_one_bonus_attack(client, db_session,
        fighter_battle, monkeypatch, combat_server_dice, level, bonus):
    session, hero, combat, headers = fighter_battle
    url, base, decisions = await knight(client, db_session, fighter_battle, monkeypatch, level=level)
    hero.known_spells = ['Scorching Ray']
    hero.prepared_spells = []
    hero.spell_slots = {'2nd': 2}
    decisions.return_value.update(action_name='灼热射线', spell_level=2)
    await db_session.commit()
    await control(client, fighter_battle, 'ai')
    combat_server_dice(d20=[15], damage=[3])
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    assert bool(result.json().get('war_magic_attack')) is bonus
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.spell_slots == {'2nd': 1}
    assert hero.equipment['weapons'][0]['ammo'] == (3 if bonus else 4)
    assert combat.turn_states[hero.id]['action_used']
    assert result.json()['damage'] == 1000 - session.game_state['enemies'][0]['hp_current']


async def test_multiplayer_control_handoff_keeps_private_ray_frame_and_original_attack(client,
        db_session, ai_rays, shield_battle, sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, host, ward, decision = ai_rays
    _, player, _, _, _, _ = shield_battle
    guest = User(id=str(uuid4()), username='ai-ray-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=player.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(d20=[10], damage=[3])
    waiting = await cast(client, ai_rays)
    assert waiting['reaction_prompt'] is None
    url = f'/game/combat/{session.id}'
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert 'ray_sequence' not in str(snapshot) and 'ai_spell_continuation' not in str(snapshot)
    request = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
    assert (await client.post(url + '/reaction', headers=host, json=request)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('ray_sequence' not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == sample_user.id)
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=request)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=request)
    assert done.status_code == 200 and done.json()['damage'] == 0, done.text
    assert decision.await_count == 1


async def test_concentration_cleanup_changes_subsequent_ray_roll(client, db_session, ai_rays,
        shield_battle, combat_server_dice):
    from services.combat_concentration_effect_service import track_concentration_condition
    session, _, _, concentrating, decision = ai_rays
    _, target, _, _, _, _ = shield_battle
    concentrating.concentration, concentrating.known_spells = 'Web', []
    target.hp_current, target.known_spells = 100, []
    target.conditions = ['restrained']
    track_concentration_condition(target, 'restrained', caster_id=concentrating.id,
        spell_name='Web', condition_preexisting=False)
    decision.return_value.update(target_id=target.id, _ray_targets=[target.id, concentrating.id, target.id])
    await db_session.commit()
    combat_server_dice(d20=[15, 15, 15, 1, 15], damage=[3])
    done = await cast(client, ai_rays)
    rolls = [r['attack_roll'] for r in done['dice_result']['dice']['rays']]
    assert rolls[0]['advantage'] and not rolls[2]['advantage']
    await db_session.refresh(target)
    await db_session.refresh(concentrating)
    assert concentrating.concentration is None and 'restrained' not in target.conditions


@pytest.mark.parametrize('mode', ['missing', 'ally', 'count', 'range', 'wall', 'silence', 'plane', 'charmer', 'foreign_session', 'no_slot'])
async def test_invalid_ray_plan_never_pays_or_applies_partial_damage(db_session, ai_rays, mode):
    from services.combat_ai_spell_service import resolve_ai_spell_action
    session, combat, _, ward, _ = ai_rays
    caster = deepcopy(session.game_state['enemies'][0])
    decision = {'action_type': 'spell', 'action_name': '灼热射线', 'spell_level': 2,
        '_ray_targets': [ward.id, ward.id, ward.id]}
    if mode == 'missing': decision['_ray_targets'][1] = 'missing'
    if mode == 'ally': decision['_ray_targets'][1] = 'target'
    if mode == 'count': decision['_ray_targets'].pop()
    if mode == 'range': combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 50, 'y': 50}}
    if mode == 'wall':
        combat.entity_positions = {'target': {'x': 1, 'y': 1}, ward.id: {'x': 5, 'y': 1}}
        combat.grid_data = {'3_1': {'terrain': 'wall'}}
    if mode == 'silence': caster['conditions'] = ['silenced']
    if mode == 'plane': ward.class_resources = {'current_plane': 'ethereal'}
    if mode == 'charmer':
        caster['conditions'] = ['charmed']
        caster['condition_durations'] = {'charmed': {'source_id': ward.id}}
    if mode == 'foreign_session': ward.session_id = 'another-session'
    if mode == 'no_slot': caster['spell_slots'] = {'2nd': 0}
    before = deepcopy(caster)
    result = await resolve_ai_spell_action(db_session, session=session, actor_name=caster['name'],
        is_enemy=True, caster=caster, actor_derived=caster['derived'], decided_target_id=ward.id,
        decided_reason='', decision=decision, state=session.game_state, enemies=[caster], enemies_alive=[caster],
        all_characters=[{'id': ward.id, 'hp_current': 100}], positions=combat.entity_positions,
        grid_data=combat.grid_data, turn_states=combat.turn_states, combat=combat)
    assert result is None and caster == before and ward.hp_current == 100


async def test_each_ray_has_its_own_hit_and_critical(client, db_session, ai_rays, combat_server_dice):
    _, _, _, ward, _ = ai_rays
    ward.known_spells = []
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 20], damage=[3])
    done = await cast(client, ai_rays)
    rays = done['dice_result']['dice']['rays']
    assert [r['attack_roll']['d20'] for r in rays] == [15, 1, 20]
    assert [r['damage'] for r in rays] == [6, 0, 12]
    assert done['damage'] == 18 and done['target_new_hp'] == 82


async def test_adjacent_creature_downed_by_first_ray_no_longer_imposes_close_penalty(client,
        db_session, ai_rays, combat_server_dice):
    _, combat, _, ward, _ = ai_rays
    ward.known_spells, ward.hp_current = [], 1
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 2, 'y': 1}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    done = await cast(client, ai_rays)
    rays = done['dice_result']['dice']['rays']
    assert rays[0]['attack_roll']['disadvantage']
    assert not rays[1]['attack_roll']['disadvantage'] and rays[1]['attack_roll']['advantage']
    assert rays[1]['attack_roll']['is_crit'] and rays[1]['damage'] == 12


async def test_shield_applies_to_later_rays_without_new_roll_on_resume(client, db_session, ai_rays, combat_server_dice):
    session, combat, headers, ward, decision = ai_rays
    combat_server_dice(d20=[10, 10, 20], damage=[3])
    pending = await cast(client, ai_rays)
    assert pending['pending_defense'] and '第1/3束' in pending['narration']
    request = choice(ward, combat, pending['reaction_prompt'])
    url = f'/game/combat/{session.id}'
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ray_sequence' not in str(snapshot) and 'ai_spell_continuation' not in str(snapshot)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    done = a.json()
    assert not done['pending_defense'] and not done['pending_save']
    rays = done['dice_result']['dice']['rays']
    assert [r['attack_roll']['d20'] for r in rays] == [10, 10, 20]
    assert [r['attack_roll']['target_ac'] for r in rays] == [20, 20, 20]
    assert [r['damage'] for r in rays] == [0, 0, 12]
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.spell_slots == {'1st': 2} and ward.hp_current == 88
    assert session.game_state['enemies'][0]['spell_slots']['2nd'] == 1
    assert decision.await_count == 1


async def test_decline_can_wait_again_and_all_old_receipts_follow_original_cast(client, db_session, ai_rays, combat_server_dice):
    session, combat, headers, ward, decision = ai_rays
    combat_server_dice(d20=[10], damage=[3])
    pending = await cast(client, ai_rays)
    url = f'/game/combat/{session.id}'
    first = choice(ward, combat, pending['reaction_prompt'], 'decline')
    waiting = await client.post(url + '/reaction', headers=headers, json=first)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['damage'] == 6 and '第2/3束' in waiting.json()['narration']
    assert waiting.json()['target_results'][0]['new_hp'] == 94
    second = choice(ward, combat, waiting.json()['reaction_prompt'])
    done = await client.post(url + '/reaction', headers=headers, json=second)
    assert done.status_code == 200, done.text
    assert done.json()['damage'] == 6 and not done.json()['pending_save']
    old = (await client.post(url + '/reaction', headers=headers, json=first)).json()
    assert not old['pending_save'] and old['reaction_type'] == 'decline'
    assert old['dice_result']['dice']['rays'] == done.json()['dice_result']['dice']['rays']
    await db_session.refresh(ward)
    assert ward.hp_current == 94 and ward.spell_slots['1st'] == 2 and decision.await_count == 1


@pytest.mark.parametrize('after_commit', [False, True])
async def test_failure_during_continuation_retains_original_paid_cast(client, db_session, ai_rays,
        combat_server_dice, monkeypatch, after_commit):
    session, combat, headers, ward, decision = ai_rays
    combat_server_dice(d20=[10], damage=[3])
    pending = await cast(client, ai_rays)
    request = choice(ward, combat, pending['reaction_prompt'])
    import services.combat_ai_spell_save_decision_service as service
    commit = service.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ray continuation connection failure')
    monkeypatch.setattr(service, 'commit_revisioned', fail)
    url = f'/game/combat/{session.id}/reaction'
    with pytest.raises(RuntimeError, match='ray continuation'):
        await client.post(url, headers=headers, json=request)
    monkeypatch.setattr(service, 'commit_revisioned', commit)
    done = await client.post(url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert not done.json()['pending_save'] and done.json()['damage'] == 0
    await db_session.refresh(session)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['spell_slots']['2nd'] == 1
    assert ward.spell_slots['1st'] == 2 and ward.hp_current == 100
    assert combat.current_turn_index == 1 and decision.await_count == 1
