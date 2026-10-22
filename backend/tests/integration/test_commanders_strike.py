from uuid import uuid4

import pytest

from services.combat_commanders_service import FRAME, PROMPT
from services.combat_turn_state_service import attacks_this_turn
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_movement_incoming_reactions import choice

pytestmark = pytest.mark.integration


async def begin(client, db, fixture, *, level=10, mode='hit', declare=True):
    session, hero, ally, combat, _, host, guest = fixture
    hero.level, hero.subclass = level, 'Battle Master'
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, hero.subclass)
    hero.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['commanders'], 'indomitable_remaining': 1}
    ally.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    if mode == 'ranged': ally.equipment = {'weapons': [{'name': 'Javelin', 'quantity': 1, 'equipped': True}]}
    ally.known_spells, ally.spell_slots = [], {}
    combat.turn_states = {hero.id: {}, ally.id: {'action_used': True, 'attacks_made': 2, 'attacks_max': 2}, 'enemy': {}}
    combat.entity_positions = {hero.id: {'x': 4, 'y': 5}, ally.id: {'x': 5, 'y': 5}, 'enemy': {'x': 6, 'y': 5}}
    if mode == 'ranged': combat.entity_positions['enemy'] = {'x': 10, 'y': 5}
    enemies = [dict(enemy) for enemy in session.game_state['enemies']]
    enemies[0]['hp_current'] = 1 if mode == 'kill' else 30
    enemies[0]['derived'] = {**enemies[0].get('derived', {}), 'ac': 12}
    if mode == 'resist': enemies[0]['resistances'] = ['slashing']
    if mode == 'immune': enemies[0]['immunities'] = ['slashing']
    session.game_state = {**session.game_state, 'enemies': enemies}
    if mode in {'shield', 'rebuke'}:
        hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 1}
        if mode == 'rebuke': hero.known_spells = ['Hellish Rebuke']
    if mode == 'concentration': hero.concentration = 'Bless'
    if mode == 'both':
        hero.concentration = ally.concentration = 'Bless'
        hero.class_resources = {**hero.class_resources, 'temporary_hp': 5, 'temporary_hp_source': 'armor_of_agathys',
            'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    if mode == 'riposte': hero.class_resources['maneuvers_known'].append('riposte')
    if mode == 'surge': combat.turn_states[hero.id] = {'additional_actions_remaining': 1}
    if mode == 'after_attack': combat.turn_states[hero.id] = {'attacks_made': 1, 'attacks_max': 2}
    await db.commit()
    body = {'request_id': str(uuid4()), 'combat_id': combat.id, 'character_id': hero.id,
        'expected_turn_token': turn_token(combat), 'maneuver_name': 'commanders', 'target_id': ally.id}
    url = f'/game/combat/{session.id}'
    if not declare:
        return url, body
    response = await client.post(url + '/maneuver', headers=host, json=body)
    assert response.status_code == 200, response.text
    view = (await client.get(url, headers=guest)).json()
    prompt = view['turn_states'][ally.id][PROMPT]
    target = hero.id if mode in {'shield', 'concentration', 'riposte', 'both', 'rebuke'} else 'enemy'
    decision = {**choice(ally, combat, prompt, 'decline' if mode == 'decline' else 'commanders_melee'), 'target_id': target}
    if mode == 'ranged': decision['reaction_type'] = 'commanders_ranged'
    return url, body, decision, response.json()


@pytest.mark.parametrize('level,mode', [(3, 'hit'), (10, 'hit'), (18, 'hit'), (20, 'hit'),
    (3, 'surge'), (10, 'after_attack'), (10, 'ranged'), (10, 'miss'), (10, 'crit'), (10, 'resist'), (10, 'immune'), (10, 'kill'), (10, 'decline')])
async def test_commanders_costs_and_attack_are_owned_and_idempotent(client, db_session, cross_ready, combat_server_dice, level, mode):
    session, hero, ally, combat, _, host, guest = cross_ready
    url, body, decision, declaration = await begin(client, db_session, cross_ready, level=level, mode=mode)
    assert declaration['pending_save']
    assert declaration['reaction_prompt'] is None  # The companion chooses, not the commander.
    assert FRAME not in str(declaration)
    assert (await client.post(url + '/maneuver', headers=host, json=body)).json() == declaration
    assert (await client.post(url + '/reaction', headers=host, json=decision)).status_code == 403
    assert (await client.post(url + '/reaction', headers=guest, json={**decision, 'target_id': 'foreign'})).status_code == 409
    combat_server_dice(d20=[1 if mode == 'miss' else 20 if mode == 'crit' else 15], damage=[4, 3])
    result = await client.post(url + '/reaction', headers=guest, json=decision)
    assert result.status_code == 200, result.text
    result = result.json()
    assert not result['pending_save'] and result['reaction_prompt'] is None
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).json() == result
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == 3
    enemy = session.game_state['enemies'][0]
    damage = result['reaction_effect'].get('damage', 0)
    if mode not in {'decline', 'miss'}:
        die = result['reaction_effect']['maneuver_damage']
        assert die['faces'] == (8 if level < 10 else 10 if level < 18 else 12)
        assert die['count'] == (2 if mode == 'crit' else 1)
        assert damage == (0 if mode == 'immune' else result['reaction_effect']['raw_damage'] // 2
            if mode == 'resist' else result['reaction_effect']['raw_damage'])
    assert enemy['hp_current'] == max(0, (1 if mode == 'kill' else 30) - damage)
    assert damage == 0 if mode in {'miss', 'immune', 'decline'} else damage > 0
    assert result['combat_over'] == (mode == 'kill')
    if mode == 'ranged':
        assert not ally.equipment['weapons']
        assert result['reaction_effect']['weapon_resource']['consumed']
    if mode != 'kill':
        await db_session.refresh(combat)
        state = combat.turn_states[hero.id]
        assert state['bonus_action_used'] and attacks_this_turn(state) == (1 if mode == 'after_attack' else 0)
        assert state['action_used'] == ((level == 3 and mode != 'surge') or mode == 'after_attack')
        assert state['attacks_made'] == (0 if mode == 'surge' else 2 if mode == 'after_attack' else 1)
        assert FRAME not in state
        assert combat.turn_states[ally.id]['attacks_made'] == 2
        assert combat.turn_states[ally.id]['attacks_max'] == 2
        assert bool(combat.turn_states[ally.id].get('reaction_used')) == (mode != 'decline')
    original = (await client.post(url + '/maneuver', headers=host, json=body)).json()
    assert not original['pending_save']


@pytest.mark.parametrize('mode', ['shield', 'concentration', 'riposte'])
async def test_commanders_character_target_waits_for_nested_choices(client, db_session, cross_ready, combat_server_dice, mode):
    session, hero, ally, combat, _, host, guest = cross_ready
    url, body, decision, _ = await begin(client, db_session, cross_ready, mode=mode)
    combat_server_dice(d20=[1 if mode == 'riposte' else 15, 1], damage=[4, 3])
    first = await client.post(url + '/reaction', headers=guest, json=decision)
    assert first.status_code == 200, first.text
    assert first.json()['pending_save']
    view = (await client.get(url, headers=host)).json()
    key = {'shield': 'pending_attack_reaction', 'concentration': 'pending_indomitable', 'riposte': 'pending_riposte'}[mode]
    prompt = view['turn_states'][hero.id][key]
    reaction = {'shield': 'shield', 'concentration': 'indomitable', 'riposte': 'riposte'}[mode]
    combat_server_dice(d20=[20], damage=[3])
    resolved = await client.post(url + '/reaction', headers=host, json=choice(hero, combat, prompt, reaction))
    assert resolved.status_code == 200, resolved.text
    assert not resolved.json()['pending_save']
    root = (await client.post(url + '/reaction', headers=guest, json=decision)).json()
    assert not root['pending_save'] and FRAME not in str(root)
    assert not (await client.post(url + '/maneuver', headers=host, json=body)).json()['pending_save']


@pytest.mark.parametrize('invalid', ['spent_action', 'spent_bonus', 'no_dice', 'unknown', 'self', 'enemy', 'reaction_used', 'unconscious', 'blind_deaf', 'stale_turn', 'wrong_combat'])
async def test_invalid_declaration_cannot_spend_attack_bonus_or_die(client, db_session, cross_ready, invalid):
    session, hero, ally, combat, _, host, guest = cross_ready
    url, body = await begin(client, db_session, cross_ready, declare=False)
    if invalid == 'spent_action': combat.turn_states = {**combat.turn_states, hero.id: {'action_used': True}}
    if invalid == 'spent_bonus': combat.turn_states = {**combat.turn_states, hero.id: {'bonus_action_used': True}}
    if invalid == 'no_dice': hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0}
    if invalid == 'unknown': hero.class_resources = {**hero.class_resources, 'maneuvers_known': []}
    if invalid == 'self': body['target_id'] = hero.id
    if invalid == 'enemy': body['target_id'] = 'enemy'
    if invalid == 'reaction_used': combat.turn_states = {**combat.turn_states, ally.id: {'reaction_used': True}}
    if invalid == 'unconscious': ally.conditions = ['unconscious']
    if invalid == 'blind_deaf': ally.conditions = ['blinded', 'deafened']
    if invalid == 'stale_turn': body['expected_turn_token'] = 'old-turn'
    if invalid == 'wrong_combat': body['combat_id'] = 'other-combat'
    await db_session.commit()
    response = await client.post(url + '/maneuver', headers=host, json=body)
    assert response.status_code in {400, 409}, response.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == (0 if invalid == 'no_dice' else 4)
    assert FRAME not in combat.turn_states[hero.id] and PROMPT not in combat.turn_states[ally.id]
    assert not combat.turn_states[hero.id].get('attacks_forgone')


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
@pytest.mark.parametrize('phase', ['attack', 'child'])
async def test_commanders_chain_commit_faults_recover_once(client, db_session, cross_ready, combat_server_dice, monkeypatch, stage, phase):
    from services import combat_commanders_service as service
    _, hero, ally, combat, _, host, guest = cross_ready
    url, body, original, _ = await begin(client, db_session, cross_ready, mode='concentration' if phase == 'child' else 'hit')
    decision, headers = original, guest
    combat_server_dice(d20=[15, 1], damage=[4, 3])
    if phase == 'child':
        response = await client.post(url + '/reaction', headers=guest, json=original)
        assert response.status_code == 200, response.text
        prompt = (await client.get(url, headers=host)).json()['turn_states'][hero.id]['pending_indomitable']
        decision, headers = choice(hero, combat, prompt, 'indomitable'), host
        combat_server_dice(d20=[20], damage=[1])
    commit = service.commit_revisioned
    async def fault(db, current_session, **kwargs):
        if stage == 'after_commit': await commit(db, current_session, **kwargs)
        raise RuntimeError('commanders commit fault')
    monkeypatch.setattr(service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='commanders commit fault'):
        await client.post(url + '/reaction', headers=headers, json=decision)
    monkeypatch.setattr(service, 'commit_revisioned', commit)
    recovered = await client.post(url + '/reaction', headers=headers, json=decision)
    assert recovered.status_code == 200, recovered.text
    assert (await client.post(url + '/reaction', headers=headers, json=decision)).json() == recovered.json()
    assert not recovered.json()['pending_save']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[hero.id]['attacks_forgone'] == 1
    assert not (await client.post(url + '/reaction', headers=guest, json=original)).json()['pending_save']
    assert not (await client.post(url + '/maneuver', headers=host, json=body)).json()['pending_save']


async def test_commanders_prompt_private_dispatch_and_current_control(client, db_session, cross_ready, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services.ws_manager import ws_manager
    from services.character_control_service import set_character_control
    session, hero, ally, combat, _, host, guest = cross_ready
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, ally.user_id]))
    url, body, decision, _ = await begin(client, db_session, cross_ready)
    by_user = {str(call.args[1]): call.args[2] for call in sent.await_args_list}
    assert by_user[hero.user_id]['reaction_prompt'] is None
    assert by_user[ally.user_id]['reaction_prompt']['trigger'] == 'commanders_strike'
    assert FRAME not in str(by_user)
    assert PROMPT not in by_user[hero.user_id]['combat']['turn_states'][ally.id]
    await db_session.refresh(session)
    set_character_control(session, ally, user_id=hero.user_id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).status_code == 403
    combat_server_dice(d20=[15], damage=[4, 3])
    result = await client.post(url + '/reaction', headers=host, json=decision)
    assert result.status_code == 200, result.text
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).status_code == 403
    assert (await client.post(url + '/reaction', headers=host, json=decision)).json() == result.json()


@pytest.mark.parametrize('reverse', [False, True])
async def test_commanders_waits_for_both_concentration_owners(client, db_session, cross_ready, combat_server_dice, reverse):
    _, hero, ally, combat, _, host, guest = cross_ready
    url, body, decision, _ = await begin(client, db_session, cross_ready, mode='both')
    combat_server_dice(d20=[15, 1, 1], damage=[4, 3])
    first = await client.post(url + '/reaction', headers=guest, json=decision)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    owners = [(hero, host), (ally, guest)]
    if reverse: owners.reverse()
    for index, (owner, headers) in enumerate(owners):
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][owner.id]['pending_indomitable']
        combat_server_dice(d20=[20], damage=[1])
        result = await client.post(url + '/reaction', headers=headers, json=choice(owner, combat, prompt, 'indomitable'))
        assert result.status_code == 200, result.text
        assert result.json()['pending_save'] == (index == 0)
        original = (await client.post(url + '/reaction', headers=guest, json=decision)).json()
        assert original['pending_save'] == (index == 0)
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    assert original['target_state']['hp_current'] == hero.hp_current
    assert original['actor_state']['hp_current'] == ally.hp_current
    assert original['class_resources']['indomitable_remaining'] == 0
    incoming = original['reaction_effect']['incoming_attack']
    assert not incoming['concentration_check']['broke']
    assert not incoming['target_state']['retaliation']['concentration_check']['broke']
    assert not (await client.post(url + '/maneuver', headers=host, json=body)).json()['pending_save']


async def test_commanders_hellish_rebuke_saving_throw_finishes_parent(client, db_session, cross_ready, combat_server_dice):
    _, hero, ally, combat, _, host, guest = cross_ready
    url, body, original, _ = await begin(client, db_session, cross_ready, mode='rebuke')
    combat_server_dice(d20=[15], damage=[4, 3])
    first = await client.post(url + '/reaction', headers=guest, json=original)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][hero.id]['pending_attack_reaction']
    combat_server_dice(d20=[1], damage=[3])
    rebuke = await client.post(url + '/reaction', headers=host, json=choice(hero, combat, prompt, 'hellish_rebuke'))
    assert rebuke.status_code == 200 and rebuke.json()['pending_save'], rebuke.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][ally.id]['pending_indomitable']
    combat_server_dice(d20=[20], damage=[1])
    saved = await client.post(url + '/reaction', headers=guest, json=choice(ally, combat, prompt, 'indomitable'))
    assert saved.status_code == 200 and not saved.json()['pending_save'], saved.text
    assert not (await client.post(url + '/reaction', headers=guest, json=original)).json()['pending_save']
    assert not (await client.post(url + '/maneuver', headers=host, json=body)).json()['pending_save']


async def test_enemy_identifier_does_not_read_an_unrelated_character_in_receipt(client, db_session, cross_ready, combat_server_dice):
    from models import Character
    _, _, _, _, _, _, guest = cross_ready
    unrelated = Character(id='enemy', name='Unrelated character', race='Human', char_class='Fighter', level=1,
        hp_current=999, derived={'hp_max': 999}, ability_scores={}, session_id=None)
    db_session.add(unrelated)
    await db_session.commit()
    url, _, decision, _ = await begin(client, db_session, cross_ready)
    combat_server_dice(d20=[15], damage=[4, 3])
    response = await client.post(url + '/reaction', headers=guest, json=decision)
    # Shared targeting already refuses an ambiguous foreign character identity.
    assert response.status_code == 403, response.text
    assert 'Unrelated character' not in response.text
    declined = await client.post(url + '/reaction', headers=guest,
        json={**decision, 'reaction_type': 'decline', 'target_id': None})
    assert declined.status_code == 200 and not declined.json()['pending_save'], declined.text
    assert declined.json()['target_state'] is None
    await db_session.refresh(unrelated)
    assert unrelated.hp_current == 999
