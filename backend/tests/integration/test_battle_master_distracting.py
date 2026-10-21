"""An opening belongs to a real hit, then exactly one eligible attack roll."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character, SessionMember, User
from api.auth import create_token
from services.combat_distracting_service import apply_distracting, EFFECT, CONDITION, REASON
from services.dnd_rules import calc_derived
from tests.integration.test_battle_master_trip import battle, trip_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_physical_weapons import enemy_battle, attack  # noqa: F401
from tests.integration.test_authoritative_boss_actions import boss_battle, boss_url  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['normal', 'crit', 'ranged', 'resistance', 'level3', 'level18', 'decline', 'before_commit', 'after_commit'])
async def test_hit_damage_choice_and_recovery(client, db_session, trip_battle, monkeypatch, mode):
    session, combat, hero, headers, body, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['distracting']}
    if mode.startswith('level'):
        hero.level = int(mode.removeprefix('level'))
        hero.derived = calc_derived('Fighter', hero.level, hero.ability_scores, hero.subclass)
    if mode == 'ranged':
        hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 9, 'y': 5}}
        body = {**body, 'action_type': 'ranged'}
    state = deepcopy(session.game_state)
    state['enemies'][0].update(size='Gargantuan', legendary_resistances=3,
        condition_immunities=['prone', 'frightened'], resistances=['slashing'] if mode == 'resistance' else [])
    session.game_state = state
    await db_session.commit()
    def rng(low, high):
        calls.append(high)
        return (20 if mode == 'crit' else 15) if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    url = f'/game/combat/{session.id}'
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    prompt = hit.json()['reaction_prompt']
    assert [x['type'] for x in prompt['options']] == ['distracting_attack']
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': 'target',
        'reaction_type': 'decline' if mode == 'decline' else 'distracting_attack',
        'pending_reaction_id': prompt['pending_reaction_id']}
    if mode.endswith('commit'):
        from services import combat_precision_attack_service as decisions
        real_commit = decisions.commit_revisioned
        async def fail(db, session, **kw):
            if mode == 'after_commit':
                await real_commit(db, session, **kw)
            raise RuntimeError('injected distracting commit failure')
        monkeypatch.setattr(decisions, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='injected distracting'):
            await client.post(url + '/reaction', headers=headers, json=answer)
        monkeypatch.setattr(decisions, 'commit_revisioned', real_commit)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json().get('pending_save')
    replay = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json().get('pending_maneuver'), replay.text
    payload = {'pending_attack_id': hit.json()['pending_attack_id']}
    damage = await client.post(url + '/damage-roll', headers=headers, json=payload)
    assert damage.status_code == 200, damage.text
    assert (await client.post(url + '/damage-roll', headers=headers, json=payload)).json() == damage.json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    assert enemy['legendary_resistances'] == 3 and calls.count(20) == 1  # No save at all.
    assert hero.class_resources['superiority_dice_remaining'] == (3 if mode == 'decline' else 2)
    assert combat.turn_states[hero.id]['reaction_used']
    assert enemy['hp_current'] == 100 - damage.json()['total_damage']
    if mode == 'decline':
        assert CONDITION not in enemy.get('conditions', [])
    else:
        assert enemy['condition_durations'][EFFECT]['sources'][hero.id] == {'turn_starts': 1}
        extra = damage.json()['maneuver_damage']
        assert extra['faces'] == (8 if hero.level < 10 else 12 if hero.level >= 18 else 10)
        assert extra['count'] == (2 if mode == 'crit' else 1)
        assert CONDITION in damage.json()['target_state']['conditions']


@pytest.mark.parametrize('kind', ['other', 'self', 'miss', 'cancelled', 'preview'])
async def test_next_weapon_roll_is_consumed_once_even_on_miss(client, db_session, trip_battle, monkeypatch, kind):
    session, combat, hero, headers, body, calls = trip_battle
    hero.class_resources = {}
    hero.conditions = ['poisoned'] if kind == 'cancelled' else []
    state = deepcopy(session.game_state)
    apply_distracting(state['enemies'][0], source_id=hero.id if kind == 'self' else 'another-fighter', combat=combat)
    session.game_state = state
    await db_session.commit()
    def rng(low, high):
        calls.append(high)
        return 1 if kind == 'miss' else 15 if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    url = f'/game/combat/{session.id}'
    if kind == 'preview':
        before = deepcopy(session.game_state)
        for _ in range(2):
            preview = await client.post(url + '/predict', headers=headers, json={'attacker_id': hero.id, 'target_id': 'target'})
            assert preview.status_code == 200, preview.text
        await db_session.refresh(session)
        assert session.game_state == before and not calls
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    expected = kind not in {'self', 'cancelled'}
    assert hit.json()['advantage'] == expected
    assert hit.json()['roll_state'] == ('cancelled' if kind == 'cancelled' else 'advantage' if expected else 'normal')
    assert (REASON in hit.json()['advantage_sources']) == (kind != 'self')
    assert calls.count(20) == (2 if expected else 1)
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == hit.json()
    await db_session.refresh(session)
    assert (EFFECT in session.game_state['enemies'][0]['condition_durations']) == (kind == 'self')
    if hit.json()['hit']:
        damage = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': hit.json()['pending_attack_id']})
        assert damage.status_code == 200, damage.text
    again = await client.post(url + '/attack-roll', headers=headers, json={**body, 'request_id': str(uuid4())})
    assert again.status_code == 200 and not again.json()['advantage'], again.text


@pytest.mark.parametrize('kind', ['attack', 'save', 'automatic', 'self'])
async def test_spell_attack_consumes_but_save_and_auto_hit_do_not(client, db_session, spell_battle, kind):
    session, caster, combat, headers, body = spell_battle
    state = deepcopy(session.game_state)
    apply_distracting(state['enemies'][0], source_id=caster.id if kind == 'self' else 'other', combat=combat)
    session.game_state = state
    caster.cantrips = ['火焰射线', '酸液飞溅']
    caster.known_spells = ['魔法飞弹']
    await db_session.commit()
    body = {**body, 'spell_name': '魔法飞弹' if kind == 'automatic' else '酸液飞溅' if kind == 'save' else '火焰射线',
        'spell_level': 1 if kind == 'automatic' else 0}
    url = f'/game/combat/{session.id}'
    roll = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert roll.status_code == 200, roll.text
    assert (await client.post(url + '/spell-roll', headers=headers, json=body)).json() == roll.json()
    await db_session.refresh(session)
    assert (EFFECT in session.game_state['enemies'][0]['condition_durations']) == (kind != 'attack')
    if kind in {'attack', 'self'}:
        assert roll.json()['attack_roll']['advantage'] == (kind == 'attack')


@pytest.mark.parametrize('source', ['hero', 'enemy'])
async def test_real_turn_transitions_expire_at_source_start(client, db_session, trip_battle, combat_turn_intent, monkeypatch, source):
    session, combat, hero, headers, _, _ = trip_battle
    from services import ai_combat_agent
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={'action_type': 'dodge', '_planned': True}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    state = deepcopy(session.game_state)
    if source == 'hero':
        apply_distracting(state['enemies'][0], source_id=hero.id, combat=combat)
    else:
        apply_distracting(hero, source_id='target', combat=combat)
    session.game_state = state
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    end_body = await combat_turn_intent(session.id)
    end = await client.post(url + '/end-turn', headers=headers, json=end_body)
    assert end.status_code == 200, end.text
    assert (await client.post(url + '/end-turn', headers=headers, json=end_body)).json() == end.json()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    if source == 'enemy':
        assert CONDITION not in hero.conditions
    else:
        assert CONDITION in session.game_state['enemies'][0]['conditions']
        ended = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:1:target'})
        assert ended.status_code == 200, ended.text
        await db_session.refresh(session)
        assert CONDITION not in session.game_state['enemies'][0]['conditions']


async def test_another_player_owns_followup_and_reconnect_cannot_consume_twice(client, db_session, trip_battle, sample_user):
    session, combat, hero, headers, body, calls = trip_battle
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    guest = User(id=str(uuid4()), username='distracting-guest', password_hash='unused')
    ally = Character(id=str(uuid4()), session_id=session.id, user_id=guest.id, is_player=True,
        name='Guest Fighter', race='Human', char_class='Fighter', level=5, hp_current=40,
        ability_scores=hero.ability_scores, derived=calc_derived('Fighter', 5, hero.ability_scores),
        equipment=hero.equipment, class_resources={})
    db_session.add_all([guest, ally,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ally.id, role='player')])
    combat.turn_order = [{'character_id': ally.id, 'is_player': True}, *combat.turn_order]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 6, 'y': 6}}
    state = deepcopy(session.game_state)
    apply_distracting(state['enemies'][0], source_id=hero.id, combat=combat)
    session.game_state = state
    await db_session.commit()
    body = {**body, 'entity_id': ally.id, 'expected_turn_token': f'1:0:{ally.id}'}
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}'
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).status_code == 403
    a, b = await asyncio.gather(*(client.post(url + '/attack-roll', headers=guest_headers, json=body) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    assert a.json()['advantage'] and calls.count(20) == 2
    snapshot = await client.get(url, headers=guest_headers)
    assert snapshot.status_code == 200
    replay = await client.post(url + '/attack-roll', headers=guest_headers, json=body)
    assert replay.json() == a.json() and calls.count(20) == 2


@pytest.mark.parametrize('kind', ['multiattack', 'opportunity', 'ready'])
async def test_npc_actual_attacks_use_and_consume_opening(client, db_session, enemy_battle, combat_server_dice, monkeypatch, kind):
    from services import combat_attack_service
    from services.combat_ready_action_service import build_ready_attack_payload
    session, hero, enemy, combat, headers = enemy_battle
    enemy = deepcopy(enemy)
    apply_distracting(hero, source_id='other-source', combat=combat)
    enemy['multiattack'] = enemy['attacks_max'] = 2
    if kind == 'ready':
        enemy['actions'] = [{'name': 'Javelin', 'required_weapon': 'Javelin', 'type': 'ranged_attack',
            'damage_dice': '1d6+3', 'attack_bonus': 8}]
        enemy['equipment'] = {'weapons': [{'name': 'Javelin', 'equipped': True, 'instance_id': 'javelin'}]}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_states = {**combat.turn_states, enemy['id']: {**combat.turn_states.get(enemy['id'], {}), 'attacks_max': 2}}
    if kind != 'multiattack':
        combat.current_turn_index = 1
        ready = build_ready_attack_payload(actor_id=enemy['id'], actor_name=enemy['name'],
            target_id=hero.id, target_name=hero.name, is_ranged=kind == 'ready')
        ready['enemy_action'] = deepcopy(enemy['actions'][0])
        combat.turn_states = {enemy['id']: {'action_used': True, 'reaction_used': False,
            **({'ready_action': ready} if kind == 'ready' else {})},
            hero.id: {'movement_max': 6, 'movement_used': 0, 'disengaged': kind == 'ready'}}
    await db_session.commit()
    real_roll = combat_attack_service.roll_attack
    observed = []
    def tracked(*args, **kwargs):
        result = real_roll(*args, **kwargs)
        observed.append(result)
        return result
    monkeypatch.setattr(combat_attack_service, 'roll_attack', tracked)
    combat_server_dice(d20=[1, 15, 1], damage=[2])
    if kind == 'multiattack':
        response = await attack(client, enemy_battle)
        replay = await attack(client, enemy_battle)
    else:
        body = {'entity_id': hero.id, 'to_x': 7, 'to_y': 5, 'request_id': str(uuid4()),
            'combat_id': combat.id, 'expected_turn_token': f'1:1:{hero.id}'}
        url = f'/game/combat/{session.id}/move'
        response = await client.post(url, headers=headers, json=body)
        replay = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    if kind == 'multiattack':
        assert replay.status_code == 409  # Completed AI token cannot perform another turn.
    else:
        assert replay.json() == response.json()
    assert len(observed) == (2 if kind == 'multiattack' else 1), response.json()
    assert observed[0]['d20'] == 15 and observed[0]['d20_selection'] == 'advantage'
    if kind == 'multiattack':
        assert observed[1]['d20'] == 1 and observed[1].get('d20_selection') != 'advantage'
    await db_session.refresh(hero)
    assert CONDITION not in hero.conditions


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
@pytest.mark.parametrize('spell', [False, True])
async def test_consumed_opening_and_original_roll_are_atomic(client, db_session, spell_battle, monkeypatch, stage, spell):
    session, hero, combat, headers, body = spell_battle
    from api.combat import spell_rolls, attack_rolls
    module = spell_rolls if spell else attack_rolls
    hero.cantrips = ['火焰射线']
    hero.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}]}
    state = deepcopy(session.game_state)
    apply_distracting(state['enemies'][0], source_id='another', combat=combat)
    session.game_state = state
    await db_session.commit()
    body = ({**body, 'spell_name': '火焰射线', 'spell_level': 0} if spell else {
        'entity_id': hero.id, 'target_id': 'target', 'combat_id': combat.id,
        'expected_turn_token': f'1:0:{hero.id}', 'request_id': str(uuid4())})
    original = module.commit_revisioned
    async def fail(db, session, **kw):
        if stage == 'after_commit':
            await original(db, session, **kw)
        raise RuntimeError('opening commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    url = f'/game/combat/{session.id}/' + ('spell-roll' if spell else 'attack-roll')
    with pytest.raises(RuntimeError, match='opening commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    await db_session.refresh(session)
    assert (EFFECT in session.game_state['enemies'][0]['condition_durations']) == (stage == 'before_commit')
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert (result.json()['attack_roll'] if spell else result.json())['advantage']
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()


@pytest.mark.parametrize('ending', ['manual', 'victory'])
async def test_battle_end_clears_both_sides_without_stale_result(client, db_session, trip_battle, ending):
    session, combat, hero, headers, body, _ = trip_battle
    state = deepcopy(session.game_state)
    apply_distracting(hero, source_id='target', combat=combat)
    apply_distracting(state['enemies'][0], source_id=hero.id, combat=combat)
    hero.class_resources = {}
    if ending == 'victory':
        state['enemies'][0]['hp_current'] = 1
    session.game_state = state
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    if ending == 'manual':
        result = await client.post(url + '/end', headers=headers)
    else:
        hit = await client.post(url + '/attack-roll', headers=headers, json=body)
        assert hit.status_code == 200, hit.text
        result = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': hit.json()['pending_attack_id']})
        assert result.json()['combat_over']
        assert CONDITION not in result.json()['target_state']['conditions']
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert CONDITION not in hero.conditions and EFFECT not in hero.condition_durations
    assert CONDITION not in session.game_state['enemies'][0]['conditions']


async def test_ai_spell_attack_persists_consumption_on_character(client, db_session, enemy_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent, combat_ai_spell_service
    session, hero, enemy, combat, headers = enemy_battle
    enemy = deepcopy(enemy)
    enemy['known_spells'] = ['火焰射线']
    enemy['derived'] = {**enemy['derived'], 'spell_ability': 'int', 'ability_modifiers': {'int': 3}, 'spell_attack_bonus': 5}
    apply_distracting(hero, source_id='another-fighter', combat=combat)
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {enemy['id']: {'x': 2, 'y': 5}, hero.id: {'x': 6, 'y': 5}}
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'spell', 'action_name': '火焰射线', 'target_id': hero.id, '_planned': True}))
    real_roll, observed = combat_ai_spell_service.roll_attack, []
    def track(*args, **kwargs):
        result = real_roll(*args, **kwargs)
        observed.append(result)
        return result
    monkeypatch.setattr(combat_ai_spell_service, 'roll_attack', track)
    combat_server_dice(d20=[1, 15], damage=[2])
    result = await attack(client, enemy_battle)
    assert result.status_code == 200, result.text
    assert len(observed) == 1 and observed[0]['d20_selection'] == 'advantage' and observed[0]['d20'] == 15
    await db_session.refresh(hero)
    assert CONDITION not in hero.conditions and EFFECT not in hero.condition_durations
    assert hero.hp_current < 100


@pytest.mark.parametrize('boss_battle', ['legendary'], indirect=True)
async def test_legendary_attack_uses_opening_once(client, db_session, boss_battle, combat_server_dice):
    session, hero, combat, headers, _, intent = boss_battle
    apply_distracting(hero, source_id='another', combat=combat)
    await db_session.commit()
    combat_server_dice(d20=[1, 15], damage=[2])
    result = await client.post(boss_url(boss_battle), headers=headers, json=intent)
    assert result.status_code == 200, result.text
    assert result.json()['attack']['d20_selection'] == 'advantage'
    assert (await client.post(boss_url(boss_battle), headers=headers, json=intent)).json() == result.json()
    await db_session.refresh(hero)
    assert CONDITION not in hero.conditions


async def test_confused_random_attack_also_fulfills_next_attack(db_session, trip_battle, monkeypatch):
    from services.combat_confusion_service import resolve_confusion_random_melee_attack
    from services import combat_attack_service
    session, combat, hero, _, _, _ = trip_battle
    hero.conditions = ['confused']
    state = deepcopy(session.game_state)
    apply_distracting(state['enemies'][0], source_id='another', combat=combat)
    session.game_state = state
    await db_session.commit()
    real_roll, observed = combat_attack_service.roll_attack, []
    def track(*args, **kwargs):
        result = real_roll(*args, **kwargs)
        observed.append(result)
        return result
    monkeypatch.setattr(combat_attack_service, 'roll_attack', track)
    result = await resolve_confusion_random_melee_attack(db_session, session=session, combat=combat,
        entity_id=hero.id, actor=hero, confusion_turn={'outcome': 'random_melee_attack'},
        enemies=session.game_state['enemies'])
    assert result and len(observed) == 1 and observed[0]['d20_selection'] == 'advantage'
    await db_session.commit()
    await db_session.refresh(session)
    assert EFFECT not in session.game_state['enemies'][0]['condition_durations']
