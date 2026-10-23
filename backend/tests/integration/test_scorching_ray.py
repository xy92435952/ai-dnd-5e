"""One cast, independent attacks/damage, durable multi-target Shield choices."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def rays(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.char_class, caster.subclass, caster.level = 'Fighter', 'Eldritch Knight', 10
    caster.derived = calc_derived('Fighter', 10, caster.ability_scores, 'Eldritch Knight')
    caster.known_spells = ['Scorching Ray']
    caster.spell_slots = {'2nd': 2, '3rd': 2, '4th': 2}
    caster.class_resources, caster.conditions, caster.condition_durations = {}, [], {}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 9, 'y': 5}}
    body.update(spell_name='灼热射线', spell_level=2)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return spell_battle


async def prepare(client, rays):
    session, _, _, headers, body = rays
    url = f'/game/combat/{session.id}'
    result = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert 'ray_sequence' not in str(result.json())
    return url, {'pending_spell_id': result.json()['pending_spell_id']}


async def ward(db, rays, name):
    session, caster, combat, _, _ = rays
    target = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name=name, char_class='Wizard', race='Human', level=5, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 15, 'speed': 30},
        known_spells=['Shield'], spell_slots={'1st': 3}, conditions=[], condition_durations={},
        class_resources={}, equipment={})
    db.add(target)
    session.game_state = {**session.game_state, 'companion_ids': [*(session.game_state.get('companion_ids') or []), target.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': target.id, 'name': target.name}]
    combat.entity_positions = {**combat.entity_positions, target.id: {'x': 9, 'y': 7}}
    await db.commit()
    return target


async def react(client, url, headers, combat, target, kind='shield'):
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ray_sequence' not in str(snapshot)
    prompt = snapshot['turn_states'][target.id]['pending_attack_reaction']
    answer = {'character_id': target.id, 'combat_id': combat.id, 'reaction_type': kind,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['attacker_id']}
    result = await client.post(url + '/reaction', headers=headers, json=answer)
    assert result.status_code == 200, result.text
    return answer, result.json()


async def test_independent_hit_miss_crit_and_concurrent_replay(client, db_session, rays, combat_server_dice):
    session, caster, combat, headers, _ = rays
    combat_server_dice(d20=[15, 1, 20], damage=[3])
    url, request = await prepare(client, rays)
    prepared = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]['pending_spell']
    assert prepared['ray_targets'] == ['target'] * 3
    assert prepared['ray_index'] == 1
    await db_session.refresh(caster)
    assert caster.spell_slots['2nd'] == 2
    a, b = await asyncio.gather(*(client.post(url + '/spell-confirm', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    assert result['damage'] == 18
    assert [r['attack_roll']['d20'] for r in result['dice_detail']['rays']] == [15, 1, 20]
    assert [r['damage'] for r in result['dice_detail']['rays']] == [6, 0, 12]
    assert result['target_results'][0]['new_hp'] == 82
    assert result['target_results'][0]['damage'] == 18
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 82
    assert caster.spell_slots['2nd'] == 1
    assert combat.turn_states[caster.id]['action_used']
    assert not combat.turn_states[caster.id].get('war_magic_ready')


@pytest.mark.parametrize('level,count', [(2, 3), (3, 4), (4, 5), (9, 10)])
async def test_upcast_more_attacks_not_more_damage_per_ray(client, db_session, rays, combat_server_dice, level, count):
    _, caster, _, headers, body = rays
    caster.char_class, caster.subclass, caster.level = 'Sorcerer', '', 20
    caster.derived = calc_derived('Sorcerer', 20, caster.ability_scores)
    caster.spell_slots = {**caster.spell_slots, '9th': 1}
    body['spell_level'] = level
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url, request = await prepare(client, rays)
    result = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert len(result.json()['dice_detail']['rays']) == count
    assert [r['damage'] for r in result.json()['dice_detail']['rays']] == [6] * count


@pytest.mark.parametrize('kind', ['wrong_count', 'unknown', 'far', 'unlearned', 'silent', 'wall', 'plane', 'dead'])
async def test_invalid_plan_has_no_roll_or_cost(client, db_session, rays, kind):
    session, caster, combat, headers, body = rays
    if kind == 'wrong_count': body['target_ids'] = ['target', 'target']
    if kind == 'unknown': body['target_ids'] = ['target', 'missing', 'target']
    if kind == 'far': combat.entity_positions = {**combat.entity_positions, 'target': {'x': 35, 'y': 5}}
    if kind == 'unlearned': caster.known_spells = []
    if kind == 'silent': caster.conditions = ['silenced']
    if kind == 'wall': combat.grid_data = {'7_5': 'wall'}
    if kind in {'plane', 'dead'}:
        enemies = deepcopy(session.game_state['enemies'])
        if kind == 'plane': enemies[0]['class_resources'] = {'current_plane': 'astral'}
        else: enemies[0]['conditions'] = ['dead']
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    result = await client.post(f'/game/combat/{session.id}/spell-roll', headers=headers, json=body)
    assert result.status_code == 400, result.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots['2nd'] == 2
    assert not (combat.turn_states or {}).get(caster.id, {}).get('pending_spell')


async def test_two_defenders_shield_then_continue_and_refresh_old_receipts(client, db_session, rays, combat_server_dice):
    _, caster, combat, headers, body = rays
    first = await ward(db_session, rays, 'First')
    second = await ward(db_session, rays, 'Second')
    body['target_ids'] = [first.id, second.id, first.id]
    # +3 spell attack: 15+3 hits AC15, Shield20 blocks first; second likewise;
    # third uses the first defender's new AC20 and misses without another prompt.
    combat_server_dice(d20=[15], damage=[3])
    url, request = await prepare(client, rays)
    waiting = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    old, first_response = await react(client, url, headers, combat, first)
    assert first_response['pending_defense']
    _, final = await react(client, url, headers, combat, second)
    assert not final['pending_defense']
    assert [r['attack_roll']['target_ac'] for r in final['dice_detail']['rays']] == [20, 20, 20]
    assert final['damage'] == 0
    old_result = await client.post(url + '/reaction', headers=headers, json=old)
    assert old_result.status_code == 200 and not old_result.json()['pending_defense']
    root = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert root.status_code == 200 and not root.json()['pending_defense']
    for target in [first, second, caster]: await db_session.refresh(target)
    assert first.hp_current == second.hp_current == 100
    assert first.spell_slots['1st'] == second.spell_slots['1st'] == 2
    assert caster.spell_slots['2nd'] == 1


@pytest.mark.parametrize('kind', ['mixed_targets', 'resistance', 'temporary_hp', 'last_enemy', 'warmagic', 'quickened'])
async def test_sequence_rules_and_finalization(client, db_session, rays, combat_server_dice, kind):
    session, caster, combat, headers, body = rays
    enemies = deepcopy(session.game_state['enemies'])
    if kind == 'mixed_targets':
        enemies.append({**deepcopy(enemies[0]), 'id': 'second', 'name': 'Second'})
        combat.entity_positions = {**combat.entity_positions, 'second': {'x': 10, 'y': 6}}
        combat.turn_order = [*combat.turn_order, {'character_id': 'second', 'is_enemy': True}]
        body['target_ids'] = ['target', 'second', 'target']
    if kind == 'resistance': enemies[0]['resistances'] = ['fire']
    if kind == 'temporary_hp': enemies[0]['class_resources'] = {'temporary_hp': 5}
    if kind == 'last_enemy': enemies[0]['hp_current'] = 5
    if kind == 'warmagic':
        caster.level = 18
        caster.derived = calc_derived('Fighter', 18, caster.ability_scores, 'Eldritch Knight')
    if kind == 'quickened':
        caster.char_class, caster.subclass, caster.level = 'Sorcerer', '', 5
        caster.derived = calc_derived('Sorcerer', 5, caster.ability_scores)
        caster.class_resources = {'sorcery_points': 2}
        body['metamagic'] = 'quickened'
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url, request = await prepare(client, rays)
    answer = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert len(result['dice_detail']['rays']) == 3
    assert result['damage'] == 18
    if kind == 'mixed_targets':
        assert {t['target_id']: t['new_hp'] for t in result['target_results']} == {'target': 88, 'second': 94}
    if kind == 'resistance':
        assert [r['damage'] for r in result['dice_detail']['rays']] == [3, 3, 3]
        assert result['target_results'][0]['new_hp'] == 91
    if kind == 'temporary_hp': assert result['target_results'][0]['new_hp'] == 87
    if kind == 'last_enemy': assert result['combat_over'] and result['outcome'] == 'victory'
    if kind == 'warmagic': assert result['turn_state']['war_magic_ready']
    if kind == 'quickened':
        assert result['caster_state']['class_resources']['sorcery_points'] == 0
        assert result['turn_state']['bonus_action_used'] and not result['turn_state']['action_used']


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_reaction_failure_does_not_repeat_completed_ray(client, db_session, rays, combat_server_dice, monkeypatch, stage):
    session, caster, combat, headers, body = rays
    target = await ward(db_session, rays, 'Shield ward')
    body['target_ids'] = ['target', target.id, 'target']
    combat_server_dice(d20=[15], damage=[3])
    url, request = await prepare(client, rays)
    waiting = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    assert waiting.json()['target_results'][0]['new_hp'] == 94
    assert waiting.json()['ray_progress'] == {'current': 2, 'total': 3}
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][target.id]['pending_attack_reaction']
    answer = {'character_id': target.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': caster.id}
    import services.state_revision_service as revisions
    real_commit = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after_commit': await real_commit(db, session, **kwargs)
        raise RuntimeError('ray reaction fault')
    monkeypatch.setattr(revisions, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ray reaction fault'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(revisions, 'commit_revisioned', real_commit)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(target)
    assert session.game_state['enemies'][0]['hp_current'] == 88
    assert caster.spell_slots['2nd'] == 1 and target.spell_slots['1st'] == 2


async def test_multiplayer_private_shield_and_control_transfer(client, db_session, rays, sample_user, combat_server_dice):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, caster, combat, host, body = rays
    target = await ward(db_session, rays, 'Guest ward')
    guest = User(id=str(uuid4()), username='ray-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    target.is_player, target.user_id = True, guest.id
    set_character_control(session, target, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=target.id, role='player', last_seen_at=datetime.utcnow())])
    body['target_ids'] = ['target', target.id, 'target']
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    combat_server_dice(d20=[15], damage=[3])
    url, request = await prepare(client, rays)
    result = await client.post(url + '/spell-confirm', headers=host, json=request)
    assert result.status_code == 200 and result.json()['reaction_prompt'] is None, result.text
    own = (await client.get(url, headers=guest_headers)).json()
    other = (await client.get(url, headers=host)).json()
    assert 'pending_spell' not in own['turn_states'][caster.id]
    assert 'pending_attack_reaction' not in other['turn_states'][target.id]
    assert 'ray_sequence' not in str(own) + str(other)
    prompt = own['turn_states'][target.id]['pending_attack_reaction']
    answer = {'character_id': target.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': caster.id}
    denied = await client.post(url + '/reaction', headers=host, json=answer)
    assert denied.status_code == 403
    # Controller changes while waiting; the original choice remains executable.
    await db_session.refresh(session)
    set_character_control(session, target, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    result = await client.post(url + '/reaction', headers=host, json=answer)
    assert result.status_code == 200 and not result.json()['pending_defense'], result.text
    root = await client.post(url + '/spell-confirm', headers=host, json=request)
    assert root.status_code == 200 and root.json()['damage'] == 12, root.text


async def test_ready_pays_once_and_holds_the_spell_until_a_trigger(client, db_session, rays):
    session, caster, combat, headers, _ = rays
    result = await client.post(f'/game/combat/{session.id}/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': 'target', 'trigger': 'target_moves',
        'spell_name': '灼热射线', 'spell_level': 2, 'expected_turn_token': f'1:0:{caster.id}'})
    assert result.status_code == 200, result.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots['2nd'] == 1 and combat.turn_states[caster.id]['action_used']
    assert caster.concentration == '准备法术: 灼热射线'


@pytest.mark.parametrize('kind', ['opening', 'weapon_critical', 'prone_far', 'paralyzed_near', 'surge', 'concentration', 'death_saves'])
async def test_each_ray_reads_current_state(client, db_session, rays, combat_server_dice, kind):
    session, caster, combat, headers, body = rays
    enemies = deepcopy(session.game_state['enemies'])
    target = None
    if kind == 'opening':
        from services.combat_distracting_service import apply_distracting
        apply_distracting(enemies[0], source_id='other-fighter', combat=combat)
    if kind == 'weapon_critical': caster.derived = {**caster.derived, 'crit_threshold': 18}
    if kind == 'prone_far': enemies[0]['conditions'] = ['prone']
    if kind == 'paralyzed_near':
        enemies[0]['conditions'] = ['paralyzed']
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 6, 'y': 5}}
    if kind == 'surge':
        result = await client.post(f'/game/combat/{session.id}/class-feature', headers=headers, json={
            'entity_id': caster.id, 'feature_name': 'action_surge', 'combat_id': combat.id,
            'expected_turn_token': body['expected_turn_token'], 'request_id': str(uuid4())})
        assert result.status_code == 200, result.text
        await db_session.refresh(combat)
    if kind in {'concentration', 'death_saves'}:
        target = await ward(db_session, rays, 'Unshielded ward')
        target.known_spells = []
        body['target_ids'] = [target.id]
        if kind == 'concentration': target.concentration = 'Bless'
        else:
            target.hp_current, target.conditions, target.death_saves = 0, ['unconscious'], {'successes': 0, 'failures': 0}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[19 if kind == 'weapon_critical' else 15], damage=[3])
    url, request = await prepare(client, rays)
    result = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    attacks = [ray['attack_roll'] for ray in result.json()['dice_detail']['rays']]
    if kind == 'opening':
        assert [a['advantage'] for a in attacks] == [True, False, False]
        assert 'distracting strike: another attacker' in attacks[0]['advantage_sources']
    if kind == 'weapon_critical': assert all(not a['is_crit'] for a in attacks)
    if kind == 'prone_far': assert all(a['disadvantage'] and not a['advantage'] for a in attacks)
    if kind == 'paralyzed_near': assert all(a['forced_crit'] == 'incapacitated_target' for a in attacks)
    if kind == 'surge':
        state = result.json()['turn_state']
        assert not state['action_used'] and state['additional_actions_remaining'] == 0 and state['actions_completed'] == 1
    if kind == 'concentration':
        from sqlalchemy import select
        from models import GameLog
        logs = (await db_session.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars().all()
        assert len([log for log in logs if (log.dice_result or {}).get('spell_name') == 'Bless']) == 3
    if kind == 'death_saves':
        await db_session.refresh(target)
        from services.dnd_rules import get_life_state
        assert target.death_saves['failures'] == 3 and get_life_state(target) == 'dead'


@pytest.mark.parametrize('defense_spell', ['Shield', 'Absorb Elements'])
async def test_quickened_self_target_cannot_use_same_turn_reaction_spell(client, db_session, rays, combat_server_dice, defense_spell):
    _, caster, _, headers, body = rays
    caster.char_class, caster.subclass, caster.level = 'Sorcerer', '', 5
    caster.derived = {**calc_derived('Sorcerer', 5, caster.ability_scores), 'ac': 10}
    caster.known_spells = ['Scorching Ray', defense_spell]
    caster.spell_slots = {**caster.spell_slots, '1st': 2}
    caster.class_resources = {'sorcery_points': 2}
    caster.hp_current = 100
    body.update(target_ids=[caster.id], metamagic='quickened')
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url, request = await prepare(client, rays)
    response = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert response.status_code == 200 and not response.json()['pending_defense'], response.text
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 2 and caster.spell_slots['2nd'] == 1
    assert caster.class_resources['sorcery_points'] == 0 and caster.hp_current == 82


async def test_concentration_loss_between_rays_updates_the_next_targets_conditions(client, db_session, rays, combat_server_dice):
    from services.combat_concentration_effect_service import track_concentration_condition
    session, _, _, headers, body = rays
    concentrating = await ward(db_session, rays, 'Web caster')
    concentrating.concentration, concentrating.known_spells = 'Web', []
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['conditions'] = ['restrained']
    track_concentration_condition(enemies[0], 'restrained', caster_id=concentrating.id,
        spell_name='Web', condition_preexisting=False)
    session.game_state = {**session.game_state, 'enemies': enemies}
    body['target_ids'] = ['target', concentrating.id, 'target']
    await db_session.commit()
    combat_server_dice(d20=[15, 15, 15, 1, 15], damage=[3])
    url, request = await prepare(client, rays)
    result = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    attacks = [r['attack_roll'] for r in result.json()['dice_detail']['rays']]
    assert attacks[0]['advantage'] and not attacks[2]['advantage']
    await db_session.refresh(concentrating)
    await db_session.refresh(session)
    assert concentrating.concentration is None
    assert 'restrained' not in session.game_state['enemies'][0]['conditions']


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_confirm_commit_failure_recovers_original_cast(client, db_session, rays, monkeypatch, stage):
    session, caster, _, headers, _ = rays
    url, request = await prepare(client, rays)
    import api.combat.spell_rolls as endpoint
    real_commit = endpoint.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after_commit': await real_commit(db, session, **kwargs)
        raise RuntimeError('ray commit fault')
    monkeypatch.setattr(endpoint, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ray commit fault'):
        await client.post(url + '/spell-confirm', headers=headers, json=request)
    monkeypatch.setattr(endpoint, 'commit_revisioned', real_commit)
    result = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200 and result.json()['damage'] == 18, result.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert session.game_state['enemies'][0]['hp_current'] == 82
    assert caster.spell_slots['2nd'] == 1
