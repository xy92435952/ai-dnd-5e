"""HTTP turn commands survive retries, changed turns and combat deletion."""
import asyncio
from copy import deepcopy

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState, User, Character, SessionMember
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.character_control_service import set_character_control

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('choice', ['decline', 'indomitable'])
@pytest.mark.parametrize('condition', ['confused', 'paralyzed', 'blinded', 'slowed', 'frightened'])
async def test_end_save_choice_preserves_turn_and_replays_once(client, db_session, turn_battle,
        combat_server_dice, choice, condition):
    from models import GameLog
    session, hero, combat, headers, intent = turn_battle
    hero.level = 13
    hero.class_resources = {'indomitable_remaining': 2}
    hero.conditions = [condition, 'poisoned']
    hero.condition_durations = {condition: {'duration': 10, 'save_dc': 15,
        'save_ability': 'wis', 'repeat_save': 'end_of_turn', 'source_visible': False}, 'poisoned': 3}
    combat.turn_states = {hero.id: {'reaction_used': True}}
    await db_session.commit()
    combat_server_dice(d20=[2, 20])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/end-turn', headers=headers, json=intent)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    assert '_condition_save_source' not in first.text
    prompt = first.json()['reaction_prompt']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert combat.current_turn_index == 0 and hero.condition_durations['poisoned'] == 3
    assert condition in hero.conditions and hero.class_resources['indomitable_remaining'] == 2
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['reaction_pending']
    assert snapshot['turn_states'][hero.id]['pending_indomitable'] == prompt
    assert (await client.post(url + '/end-turn', headers=headers, json=intent)).json() == first.json()
    blocked = await client.post(url + '/end-turn', headers=headers, json={**intent, 'request_id': 'other-end'})
    assert blocked.status_code == 409
    decision = {'reaction_type': choice, 'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id']}
    answers = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=decision) for _ in range(2)))
    assert all(r.status_code == 200 for r in answers), [r.text for r in answers]
    assert answers[0].json() == answers[1].json()
    assert not answers[0].json()['pending_save'] and answers[0].json()['next_turn_index'] == 1
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1 and hero.condition_durations['poisoned'] == 2
    assert (condition in hero.conditions) == (choice == 'decline')
    assert hero.class_resources['indomitable_remaining'] == (2 if choice == 'decline' else 1)
    assert combat.turn_states[hero.id]['reaction_used']
    saved = (await client.post(url + '/end-turn', headers=headers, json=intent)).json()
    assert not saved['pending_save'] and saved['next_turn_index'] == 1
    rows = (await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()
    save_logs = [r for r in rows if (r.dice_result or {}).get('type') in {'confusion_end_save', 'condition_end_save'}]
    assert len(save_logs) == 1
    assert save_logs[0].dice_result['save']['d20'] == (20 if choice == 'indomitable' else 2)


async def test_tracked_end_save_projects_first_response_without_changing_private_pending(
        client, db_session, turn_battle, combat_server_dice):
    from services.combat_spell_effect_service import _apply_condition_to_character
    from services.condition_save_source_service import REFERENCE_KEY
    session, hero, combat, headers, intent = turn_battle
    hero.level = 13
    hero.class_resources = {'indomitable_remaining': 2}
    _apply_condition_to_character(hero, 'blinded', 10, caster_id='enemy',
        spell_name='Blindness/Deafness', spell_level=2, condition_metadata={
            'save_dc': 15, 'save_ability': 'con', 'repeat_save': 'end_of_turn'})
    source_id = hero.class_resources['condition_sources']['blinded'][0]['condition_instance_id']
    await db_session.commit()
    combat_server_dice(d20=[2, 20])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/end-turn', headers=headers, json=intent)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await db_session.refresh(combat)
    private_pending = deepcopy(combat.turn_states[hero.id]['pending_indomitable'])
    assert private_pending['continuation']['result'][REFERENCE_KEY]['instance_id'] == source_id
    snapshot = await client.get(url, headers=headers)
    replay = await client.post(url + '/end-turn', headers=headers, json=intent)
    assert snapshot.status_code == replay.status_code == 200
    assert snapshot.json()['turn_states'][hero.id]['pending_indomitable'] == first.json()['reaction_prompt']
    assert replay.json() == first.json()
    for response in (first, snapshot, replay):
        assert REFERENCE_KEY not in response.text
        assert 'condition_instance_id' not in response.text
        assert 'condition_sources' not in response.text
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]['pending_indomitable'] == private_pending
    decision = {'reaction_type': 'indomitable', 'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': first.json()['reaction_prompt']['pending_reaction_id']}
    done = await client.post(url + '/reaction', headers=headers, json=decision)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert REFERENCE_KEY not in done.text
    assert (await client.post(url + '/reaction', headers=headers, json=decision)).json() == done.json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert 'blinded' not in hero.conditions
    assert hero.class_resources['indomitable_remaining'] == 1
    assert not hero.class_resources.get('condition_sources')
    assert combat.current_turn_index == 1


async def test_multiple_end_save_choices_keep_bardic_and_completed_results(client, db_session, turn_battle,
        combat_server_dice):
    session, hero, combat, headers, intent = turn_battle
    hero.level = 13
    hero.class_resources = {'indomitable_remaining': 2, 'bardic_inspiration': {
        'die': 'd8', 'uses_remaining': 1, 'source_character_id': 'bard'}}
    hero.conditions = ['confused', 'paralyzed', 'blinded']
    hero.condition_durations = {key: {'duration': 10, 'save_dc': 18, 'save_ability': 'wis',
        'repeat_save': 'end_of_turn'} for key in hero.conditions}
    await db_session.commit()
    # Confusion failure -> decline; Hold failure + Bardic -> reroll success;
    # Blindness failure -> reroll failure. Nothing is rolled twice on replay.
    combat_server_dice(d20=[2, 3, 19, 4, 1], damage=[2])
    url = f'/game/combat/{session.id}'
    intent = {**intent, 'use_bardic_inspiration': True}
    response = await client.post(url + '/end-turn', headers=headers, json=intent)
    assert response.status_code == 200, response.text
    for index, choice in enumerate(['decline', 'indomitable', 'indomitable']):
        prompt = response.json()['reaction_prompt']
        assert prompt['continuation']['result']['condition'] == ['confused', 'paralyzed', 'blinded'][index]
        if index == 1:
            assert prompt['save_result']['bardic_inspiration']['roll'] == 2
        response = await client.post(url + '/reaction', headers=headers, json={
            'reaction_type': choice, 'character_id': hero.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id']})
        assert response.status_code == 200, response.text
        await db_session.refresh(combat)
        assert combat.current_turn_index == (1 if index == 2 else 0)
        replay = await client.post(url + '/end-turn', headers=headers, json=intent)
        assert replay.status_code == 200, replay.text
        assert replay.json()['reaction_prompt'] == response.json()['reaction_prompt']
    result = response.json()
    assert not result['pending_save']
    assert result['confusion_end_save']['save']['d20'] == 2
    assert [s['save']['d20'] for s in result['condition_end_saves']] == [19, 1]
    assert result['condition_end_saves'][0]['save']['bardic_inspiration']['roll'] == 2
    await db_session.refresh(hero)
    assert hero.conditions == ['confused', 'blinded']
    assert hero.class_resources['indomitable_remaining'] == 0
    assert hero.class_resources['bardic_inspiration']['uses_remaining'] == 0


async def test_invalid_bardic_end_save_does_not_create_a_partial_choice(client, db_session, turn_battle,
        combat_server_dice):
    session, hero, combat, headers, intent = turn_battle
    hero.level = 9
    hero.conditions = ['confused']
    hero.condition_durations = {'confused': {'duration': 10, 'save_dc': 15, 'end_save_d20': 1}}
    hero.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/end-turn', headers=headers,
                                json={**intent, 'use_bardic_inspiration': True})
    assert response.status_code == 400
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.current_turn_index == 0 and not combat.turn_states.get(hero.id, {}).get('pending_indomitable')
    assert hero.class_resources['indomitable_remaining'] == 1


@pytest.mark.parametrize('failure_stage', ['before_commit', 'after_commit'])
async def test_end_save_resume_is_atomic_across_commit_and_response_loss(client, db_session, turn_battle,
        combat_server_dice, monkeypatch, failure_stage):
    from services import combat_indomitable_decision_service as decisions
    from api.combat import _shared
    session, hero, combat, headers, intent = turn_battle
    hero.level = 9
    hero.conditions = ['blinded']
    hero.condition_durations = {'blinded': {'duration': 10, 'save_dc': 15, 'save_ability': 'wis'}}
    hero.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    combat_server_dice(d20=[2, 20])
    url = f'/game/combat/{session.id}'
    pending = await client.post(url + '/end-turn', headers=headers, json=intent)
    assert pending.status_code == 200, pending.text
    prompt = pending.json()['reaction_prompt']
    await db_session.refresh(combat)
    private_prompt = deepcopy(combat.turn_states[hero.id]['pending_indomitable'])
    assert '_condition_save_source' in private_prompt['continuation']['result']
    assert '_condition_save_source' not in pending.text
    body = {'reaction_type': 'indomitable', 'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id']}
    async def fail(*args, **kwargs):
        if failure_stage == 'before_commit':
            await args[0].flush()
        raise RuntimeError('choice interruption')
    target, name = (decisions, 'commit_revisioned') if failure_stage == 'before_commit' else (_shared, '_broadcast_combat')
    original = getattr(target, name)
    monkeypatch.setattr(target, name, fail)
    with pytest.raises(RuntimeError, match='choice interruption'):
        await client.post(url + '/reaction', headers=headers, json=body)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.current_turn_index == (0 if failure_stage == 'before_commit' else 1)
    assert hero.class_resources['indomitable_remaining'] == (1 if failure_stage == 'before_commit' else 0)
    if failure_stage == 'before_commit':
        assert combat.turn_states[hero.id]['pending_indomitable'] == private_prompt
        snapshot = (await client.get(url, headers=headers)).json()
        assert snapshot['turn_states'][hero.id]['pending_indomitable'] == prompt
    monkeypatch.setattr(target, name, original)
    replay = await client.post(url + '/reaction', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json()['next_turn_index'] == 1, replay.text
    await db_session.refresh(hero)
    assert hero.class_resources['indomitable_remaining'] == 0 and 'blinded' not in hero.conditions


async def test_delayed_turn_with_a_failed_save_retains_its_original_destination(client, db_session,
        turn_battle, combat_server_dice):
    session, hero, combat, headers, intent = turn_battle
    hero.level = 9
    hero.conditions = ['blinded']
    hero.condition_durations = {'blinded': {'duration': 10, 'save_dc': 15, 'save_ability': 'wis'}}
    hero.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    combat_server_dice(d20=[2, 20])
    url = f'/game/combat/{session.id}'
    intent = {**intent, 'after_entity_id': 'enemy'}
    pending = await client.post(url + '/delay-turn', headers=headers, json=intent)
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    response = await client.post(url + '/reaction', headers=headers, json={
        'reaction_type': 'indomitable', 'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': pending.json()['reaction_prompt']['pending_reaction_id']})
    assert response.status_code == 200 and response.json()['turn_order_delayed'], response.text
    await db_session.refresh(combat)
    assert [entry['character_id'] for entry in combat.turn_order] == ['enemy', hero.id]
    assert combat.current_turn_index == 0
    retry = await client.post(url + '/delay-turn', headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json()['turn_order_delayed'], retry.text


@pytest.mark.parametrize('die,new,final,retained', [(None, 3, 3, 5), ('used', 20, 5, 5), ('other', 20, 2, 2)])
async def test_success_before_pending_and_strike_disadvantage_are_not_repeated(client, db_session,
        turn_battle, combat_server_dice, die, new, final, retained):
    from services.eldritch_knight_service import STRIKE_KEY
    session, hero, combat, headers, intent = turn_battle
    hero.level = 9
    hero.class_resources = {'indomitable_remaining': 1}
    hero.conditions = ['blinded', 'paralyzed']
    hero.condition_durations = {key: {'duration': 10, 'save_dc': 15, 'save_ability': 'wis',
        'repeat_save': 'end_of_turn'} for key in hero.conditions}
    hero.condition_durations['paralyzed']['caster_id'] = 'enemy'
    state = deepcopy(session.game_state)
    state['enemies'][0].update(char_class='Fighter', subclass='Eldritch Knight', level=10,
        race='Human', ability_scores=hero.ability_scores,
        condition_durations={STRIKE_KEY: {'combat_id': combat.id, 'targets': {hero.id: 2}}})
    session.game_state = state
    await db_session.commit()
    combat_server_dice(d20=[20, 2, 5, new])
    url = f'/game/combat/{session.id}'
    pending = await client.post(url + '/end-turn', headers=headers, json=intent)
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    assert '_condition_save_source' not in pending.text
    prompt = pending.json()['reaction_prompt']
    assert prompt['save_result']['disadvantage'] and prompt['save_result']['d20'] == 2
    assert [option['indomitable_die'] for option in prompt['options']] == ['used', 'other']
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.conditions == ['paralyzed']
    assert STRIKE_KEY not in session.game_state['enemies'][0]['condition_durations']
    assert (await client.post(url + '/end-turn', headers=headers, json=intent)).json() == pending.json()
    answer = {
        'reaction_type': 'indomitable', 'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], **({'indomitable_die': die} if die else {})}
    result, replay = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert result.status_code == 200, result.text
    assert replay.status_code == 200 and replay.json() == result.json()
    altered = {**answer, 'indomitable_die': 'other' if die != 'other' else 'used'}
    assert (await client.post(url + '/reaction', headers=headers, json=altered)).status_code == 409
    saves = result.json()['condition_end_saves']
    assert [s['save']['d20'] for s in saves] == [20, final]
    assert saves[1]['save']['indomitable']['rolls'] == [new]
    assert saves[1]['save']['indomitable']['retained_roll'] == retained
    assert result.json()['dice_roll']['result'] == new and result.json()['dice_roll']['count'] == 1
    await db_session.refresh(hero)
    assert hero.conditions == ['paralyzed'] and hero.condition_durations['paralyzed']['duration'] == 9
    assert hero.class_resources['indomitable_remaining'] == 0


async def test_other_member_cannot_choose_pending_indomitable(client, db_session, turn_battle, sample_user):
    session, hero, combat, headers, intent = turn_battle
    guest = User(id='reroll-guest', username='reroll-guest', password_hash='unused')
    guest_char = Character(id='reroll-guest-char', user_id=guest.id, session_id=session.id,
        is_player=True, name='Guest', race='Human', char_class='Fighter', level=9,
        ability_scores=hero.ability_scores, derived=hero.derived, hp_current=50)
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([guest, guest_char,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=guest_char.id, role='player')])
    hero.level = 9
    hero.conditions = ['paralyzed']
    hero.condition_durations = {'paralyzed': {'duration': 10, 'save_dc': 15, 'end_save_d20': 2}}
    hero.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    pending = await client.post(url + '/end-turn', headers=headers, json=intent)
    assert pending.status_code == 200, pending.text
    other = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    for character_id, status in [(hero.id, 403), (guest_char.id, 409)]:
        answer = await client.post(url + '/reaction', headers=other, json={
            'reaction_type': 'indomitable', 'character_id': character_id, 'combat_id': combat.id,
            'pending_reaction_id': pending.json()['reaction_prompt']['pending_reaction_id']})
        assert answer.status_code == status, answer.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.current_turn_index == 0 and hero.class_resources['indomitable_remaining'] == 1


@pytest.fixture
async def turn_battle(db_session, sample_session, sample_character, sample_user, combat_turn_intent):
    session, hero = sample_session, sample_character
    session.combat_active = True
    session.game_state = {**session.game_state, "enemies": [{
        "id": "enemy", "name": "Guard", "hp_current": 100,
        "derived": {"hp_max": 100, "ac": 12}}]}
    combat = CombatState(session_id=session.id, current_turn_index=0, round_number=1,
        turn_order=[{"character_id": hero.id, "name": hero.name, "is_player": True},
                    {"character_id": "enemy", "name": "Guard", "is_enemy": True}],
        turn_states={}, entity_positions={hero.id: {"x": 5, "y": 5}, "enemy": {"x": 6, "y": 5}})
    db_session.add(combat)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    intent = await combat_turn_intent(session.id)
    return session, hero, combat, headers, intent


@pytest.mark.parametrize("kind", ["end-turn", "delay-turn"])
async def test_turn_command_retries_advance_once_even_with_new_pending_work(client, db_session, turn_battle, kind):
    session, hero, combat, headers, intent = turn_battle
    url = f"/game/combat/{session.id}/{kind}"
    responses = await asyncio.gather(*(client.post(url, headers=headers, json=intent) for _ in range(3)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert all(r.json() == responses[0].json() for r in responses)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.combat_revision == 1
    assert combat.turn_order[combat.current_turn_index]["character_id"] == "enemy"
    assert len(read_gameplay_state(session).adjudication.combat_commands) == 1
    combat.turn_states = {"enemy": {"pending_attack": {"hit": True}}}
    await db_session.commit()
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json() == responses[0].json(), retry.text
    changed = await client.post(url, headers=headers, json={**intent, "request_id": "new-stale-command"})
    assert changed.status_code == 409 and "stale" in changed.text
    await db_session.refresh(session)
    assert session.combat_revision == 1


@pytest.mark.parametrize("kind", ["end-turn", "delay-turn"])
@pytest.mark.parametrize("missing", ["body", "combat_id", "request_id", "expected_turn_token"])
async def test_turn_command_requires_complete_context(client, db_session, turn_battle, kind, missing):
    session, _, combat, headers, intent = turn_battle
    body = None if missing == "body" else {key: value for key, value in intent.items() if key != missing}
    response = await client.post(f"/game/combat/{session.id}/{kind}", headers=headers, json=body)
    assert response.status_code == 422, response.text
    await db_session.refresh(combat)
    assert combat.current_turn_index == 0 and combat.round_number == 1


async def test_command_id_cannot_change_end_to_delay_or_options(client, turn_battle):
    session, _, _, headers, intent = turn_battle
    url = f"/game/combat/{session.id}"
    first = await client.post(url + "/end-turn", headers=headers, json=intent)
    assert first.status_code == 200, first.text
    for endpoint, extra in [("end-turn", {"use_bardic_inspiration": True}), ("delay-turn", {})]:
        changed = await client.post(url + "/" + endpoint, headers=headers, json={**intent, **extra})
        assert changed.status_code == 409 and "请求 ID" in changed.text


async def test_end_turn_receipt_survives_completed_combat_and_cannot_enter_new_battle(client, db_session, turn_battle):
    session, _, combat, headers, intent = turn_battle
    state = deepcopy(session.game_state)
    state["enemies"][0]["hp_current"] = 0
    session.game_state = state
    await db_session.commit()
    url = f"/game/combat/{session.id}/end-turn"
    result = await client.post(url, headers=headers, json=intent)
    assert result.status_code == 200 and result.json()["combat_over"] is True, result.text
    assert await db_session.scalar(select(CombatState).where(CombatState.id == intent["combat_id"])) is None
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json() == result.json(), retry.text
    await db_session.refresh(session)
    session.combat_active = True
    fresh = CombatState(session_id=session.id, current_turn_index=0, round_number=1,
                        turn_order=deepcopy(combat.turn_order), turn_states={})
    db_session.add(fresh)
    await db_session.commit()
    replay = await client.post(url, headers=headers, json=intent)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    late = await client.post(url, headers=headers, json={**intent, "request_id": "old-battle-new-id"})
    assert late.status_code == 409
    await db_session.refresh(fresh)
    assert fresh.current_turn_index == 0


async def test_evicted_receipt_is_not_reexecuted(client, db_session, turn_battle):
    session, _, combat, headers, intent = turn_battle
    url = f"/game/combat/{session.id}/end-turn"
    first = await client.post(url, headers=headers, json=intent)
    assert first.status_code == 200
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    next(iter(state.adjudication.combat_commands.values())).response = None
    write_gameplay_state(session, state)
    await db_session.commit()
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 409 and "回执已过期" in retry.text
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1


async def test_room_member_cannot_replay_another_players_command(client, db_session, turn_battle, sample_user):
    session, hero, _, headers, intent = turn_battle
    guest = User(id="turn-guest", username="turn-guest", password_hash="unused")
    guest_char = Character(id="turn-guest-char", user_id=guest.id, session_id=session.id,
                           is_player=True, name="Guest", race="Human", char_class="Fighter", level=1,
                           ability_scores=hero.ability_scores, derived=hero.derived, hp_current=12)
    session.is_multiplayer = True
    session.host_user_id = sample_user.id
    session.room_code = "192837"
    db_session.add_all([guest, guest_char,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role="host"),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=guest_char.id, role="player")])
    await db_session.commit()
    url = f"/game/combat/{session.id}/end-turn"
    result = await client.post(url, headers=headers, json=intent)
    assert result.status_code == 200, result.text
    other = {"Authorization": f"Bearer {create_token(guest.id, guest.username)}"}
    forbidden = await client.post(url, headers=other, json=intent)
    assert forbidden.status_code == 403
    await db_session.refresh(session)
    assert session.combat_revision == 1


async def test_ai_delay_replay_uses_original_window_not_the_new_actor(client, db_session, turn_battle):
    session, hero, combat, headers, intent = turn_battle
    set_character_control(session, hero, user_id=None)
    await db_session.commit()
    url = f"/game/combat/{session.id}/delay-turn"
    first = await client.post(url, headers=headers, json=intent)
    assert first.status_code == 200, first.text
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json() == first.json(), retry.text
    await db_session.refresh(combat)
    assert combat.current_turn_index == 0
    assert combat.turn_order[0]["character_id"] == "enemy"


@pytest.mark.parametrize("kind", ["end-turn", "delay-turn"])
async def test_failed_commit_rolls_back_both_turn_and_receipt(client, db_session, turn_battle, monkeypatch, kind):
    from api.combat import turns
    session, _, combat, headers, intent = turn_battle
    original = turns.commit_revisioned

    async def fail_before_commit(db, *args, **kwargs):
        await db.flush()
        raise RuntimeError("simulated commit failure")

    monkeypatch.setattr(turns, "commit_revisioned", fail_before_commit)
    url = f"/game/combat/{session.id}/{kind}"
    with pytest.raises(RuntimeError, match="simulated commit failure"):
        await client.post(url, headers=headers, json=intent)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.combat_revision == 0
    assert combat.current_turn_index == 0 and combat.turn_order[0]["character_id"] != "enemy"
    assert not read_gameplay_state(session).adjudication.combat_commands
    monkeypatch.setattr(turns, "commit_revisioned", original)
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200, retry.text


async def test_lost_post_commit_response_replays_without_another_broadcast(client, db_session, turn_battle, monkeypatch):
    from api.combat import turns
    session, _, combat, headers, intent = turn_battle
    broadcasts = []

    async def lose_response(*args, **kwargs):
        broadcasts.append(1)
        raise RuntimeError("simulated response loss")

    monkeypatch.setattr(turns, "_broadcast_combat", lose_response)
    url = f"/game/combat/{session.id}/end-turn"
    with pytest.raises(RuntimeError, match="simulated response loss"):
        await client.post(url, headers=headers, json=intent)
    retry = await client.post(url, headers=headers, json=intent)
    assert retry.status_code == 200 and retry.json()["combat_revision"] == 1, retry.text
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1 and len(broadcasts) == 1
