"""2014 spell timing survives live triggers, saved prompts and command replay."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_reaction_spell_timing_service import OWN_TURN_CAST
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from tests.integration.test_authoritative_combat_reactions import reaction_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice, start  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


async def update_state(db, combat, entity_id, **fields):
    await db.refresh(combat)
    combat.turn_states = {**combat.turn_states,
        entity_id: {**DEFAULT_TURN_STATE, **combat.turn_states.get(entity_id, {}), **fields}}
    await db.commit()


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
async def test_bonus_spell_before_move_does_not_offer_illegal_shield(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, caster_kind):
    _, _, combat, headers, _, ward = shield_battle
    url, body, _ = await prepare(client, db_session, shield_battle, combat_turn_intent,
        caster_kind=caster_kind, missile=True)
    await update_state(db_session, combat, ward.id, bonus_spell_cast=True, bonus_action_used=True)
    combat_server_dice(damage=[3])
    result = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert not result.json().get('pending_movement')
    assert not result.json().get('reaction_prompt')
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 88 and ward.spell_slots == {'1st': 3}
    assert not combat.turn_states[ward.id].get('reaction_used')


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
async def test_saved_shield_choice_rechecks_timing_and_keeps_decline(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, caster_kind):
    _, _, combat, headers, _, ward = shield_battle
    url, body, _ = await prepare(client, db_session, shield_battle, combat_turn_intent,
        caster_kind=caster_kind, missile=True)
    combat_server_dice(damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await update_state(db_session, combat, ward.id, bonus_spell_cast=True)
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['can_react'] and prompt['options'] == []
    invalid = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt))
    assert invalid.status_code == 409 and '附赠动作法术' in invalid.text
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 3} and ward.hp_current == 100
    result = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt, 'decline'))
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(ward)
    assert ward.hp_current == 88 and ward.spell_slots == {'1st': 3}


@pytest.mark.parametrize('after_commit', [None, False, True])
async def test_own_turn_shield_records_only_committed_cast_and_replay_ignores_later_state(client,
        db_session, shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, after_commit):
    _, _, combat, headers, _, ward = shield_battle
    url, body, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, missile=True)
    combat_server_dice(damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    request = choice(ward, combat, waiting.json()['reaction_prompt'])
    if after_commit is not None:
        from services import state_revision_service
        commit = state_revision_service.commit_revisioned
        async def fail(db, session, **kwargs):
            if after_commit:
                await commit(db, session, **kwargs)
            raise RuntimeError('spell timing commit fault')
        monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='spell timing commit fault'):
            await client.post(url + '/reaction', headers=headers, json=request)
        monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
        await db_session.refresh(combat)
        await db_session.refresh(ward)
        assert bool(combat.turn_states[ward.id].get(OWN_TURN_CAST)) == after_commit
        assert ward.spell_slots['1st'] == (2 if after_commit else 3)
    result = await client.post(url + '/reaction', headers=headers, json=request)
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    assert combat.turn_states[ward.id][OWN_TURN_CAST]
    # An acknowledged command must replay its result before checking new history.
    await update_state(db_session, combat, ward.id, bonus_spell_cast=True)
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 2} and ward.hp_current == 100


async def test_off_turn_shield_ignores_previous_bonus_spell(client, db_session, shield_battle, combat_server_dice):
    _, _, combat, headers, _, ward = shield_battle
    await update_state(db_session, combat, ward.id, bonus_spell_cast=True)
    combat_server_dice(d20=[10], damage=[3])
    url, _, waiting = await start(client, shield_battle)
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['options'][0]['type'] == 'shield'
    result = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt))
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    assert combat.turn_states[ward.id]['reaction_used']
    assert not combat.turn_states[ward.id].get(OWN_TURN_CAST)


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements', 'hellish_rebuke', 'counterspell'])
async def test_all_spell_reaction_submissions_reject_own_turn_bonus_spell_before_cost(client,
        db_session, reaction_battle, kind):
    session, hero, combat, headers, body = reaction_battle
    await update_state(db_session, combat, hero.id, bonus_spell_cast=True)
    before = deepcopy(combat.turn_states)
    response = await client.post(f'/game/combat/{session.id}/reaction', headers=headers,
        json={**body, 'reaction_type': kind})
    assert response.status_code == 409 and '附赠动作法术' in response.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots == {'1st': 2} and hero.hp_current == 7
    assert combat.turn_states == before


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements', 'hellish_rebuke'])
@pytest.mark.parametrize('own_turn', [False, True])
async def test_paid_legacy_reactions_record_actual_turn(client, db_session, reaction_battle, kind, own_turn):
    session, hero, combat, headers, body = reaction_battle
    hero.known_spells = [*hero.known_spells, 'Absorb Elements']
    states = deepcopy(combat.turn_states)
    if kind == 'absorb_elements':
        states[hero.id]['pending_attack_reaction']['events'][0]['damage_type'] = 'fire'
    if not own_turn:
        combat.turn_order = [{'character_id': 'enemy'}, *combat.turn_order]
        states[hero.id]['bonus_spell_cast'] = True
    combat.turn_states = states
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/reaction', headers=headers,
        json={**body, 'reaction_type': kind})
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots == {'1st': 1}
    assert combat.turn_states[hero.id]['reaction_used']
    assert bool(combat.turn_states[hero.id].get(OWN_TURN_CAST)) == own_turn


async def test_bonus_spell_does_not_block_nonspell_reaction(client, db_session, reaction_battle):
    session, hero, combat, headers, body = reaction_battle
    hero.char_class, hero.subclass = 'Bard', 'College of Lore'
    hero.derived = {**hero.derived, 'subclass_effects': {'cutting_words': True, 'inspiration_die': 'd8'}}
    hero.class_resources = {'bardic_inspiration_remaining': 2}
    await update_state(db_session, combat, hero.id, bonus_spell_cast=True)
    url = f'/game/combat/{session.id}'
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_attack_reaction']
    assert 'cutting_words' in {item['type'] for item in prompt['options']}
    assert not {'shield', 'hellish_rebuke'} & {item['type'] for item in prompt['options']}
    result = await client.post(url + '/reaction', headers=headers, json={**body, 'reaction_type': 'cutting_words'})
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert not combat.turn_states[hero.id].get(OWN_TURN_CAST)
    assert hero.spell_slots == {'1st': 2} and hero.class_resources['bardic_inspiration_remaining'] == 1


async def test_shield_then_two_leveled_actions_and_next_turn_bonus_spell(client, db_session,
        reaction_battle, combat_turn_intent):
    from services.dnd_rules import calc_derived
    from services.spell_service import SPELL_REGISTRY
    session, hero, combat, headers, reaction = reaction_battle
    misty = next(name for name, spell in SPELL_REGISTRY.items() if spell.get('name_en') == 'Misty Step')
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Eldritch Knight', 10
    hero.derived = calc_derived('Fighter', 10, hero.ability_scores, hero.subclass)
    hero.known_spells = ['Shield', 'Magic Missile', 'Misty Step']
    hero.class_resources = {'action_surge_remaining': 1}
    hero.spell_slots = {'1st': 3, '2nd': 1}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    result = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert result.status_code == 200, result.text
    base = {'caster_id': hero.id, 'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
    bonus = {**base, 'request_id': str(uuid4()), 'spell_name': misty, 'spell_level': 2,
        'target_ids': [hero.id], 'destination': '4_5'}
    denied = await client.post(url + '/spell-roll', headers=headers, json=bonus)
    assert denied.status_code == 400 and '反应法术' in denied.text, denied.text
    for index in range(2):
        cast = await client.post(url + '/spell-roll', headers=headers, json={**base,
            'request_id': str(uuid4()), 'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['enemy']})
        assert cast.status_code == 200, cast.text
        done = await client.post(url + '/spell-confirm', headers=headers,
            json={'pending_spell_id': cast.json()['pending_spell_id']})
        assert done.status_code == 200, done.text
        if index == 0:
            surge = await client.post(url + '/class-feature', headers=headers, json={
                'entity_id': hero.id, 'combat_id': combat.id, 'expected_turn_token': base['expected_turn_token'],
                'request_id': str(uuid4()), 'feature_name': 'action_surge'})
            assert surge.status_code == 200, surge.text
            await db_session.refresh(combat)
            assert combat.turn_states[hero.id][OWN_TURN_CAST]
    await db_session.refresh(hero)
    assert hero.spell_slots == {'1st': 0, '2nd': 1}
    advanced = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert advanced.status_code == 200, advanced.text
    await db_session.refresh(combat)
    assert combat.round_number == 2 and not combat.turn_states[hero.id].get(OWN_TURN_CAST)
    allowed = await client.post(url + '/spell-roll', headers=headers,
        json={**bonus, 'request_id': str(uuid4()), 'expected_turn_token': f'2:0:{hero.id}'})
    assert allowed.status_code == 200, allowed.text


@pytest.mark.parametrize('mode', ['own_bonus', 'off_bonus', 'own_failed', 'slot_lost'])
async def test_counterspell_live_and_restored_timing(client, db_session, reaction_battle, mode):
    from api.combat.ai_turn_utils import build_counterspell_prompt
    from services.combat_reaction_service import build_pending_spell_reaction
    session, hero, combat, headers, _ = reaction_battle
    hero.known_spells = ['Counterspell']
    hero.spell_slots = {'3rd': 1}
    # Countering a higher-level spell can fail but still counts as casting.
    spell_level = 9 if mode == 'own_failed' else 1
    state = {**DEFAULT_TURN_STATE, 'bonus_spell_cast': mode in {'own_bonus', 'off_bonus'}}
    if mode == 'off_bonus':
        combat.turn_order = [{'character_id': 'enemy'}, {'character_id': 'other'}, *combat.turn_order]
    kwargs = dict(caster_id='enemy', caster_name='Enemy', reactor_id=hero.id, spell_name='魔法飞弹',
        spell_level=spell_level, spell_target_id=hero.id, decision={'action_type': 'spell', 'action_name': '魔法飞弹',
            'target_id': hero.id}, decided_reason='fixed')
    _, offered, _ = build_counterspell_prompt(player_check=hero, player_ts=state,
        actor_id='enemy', actor_name='Enemy', spell_name=kwargs['spell_name'], spell_level=spell_level,
        spell_target_id=hero.id, decision=kwargs['decision'], decided_reason='fixed', combat=combat)
    assert offered == (mode != 'own_bonus')
    pending = state.get('pending_spell_reaction') or build_pending_spell_reaction(**kwargs)
    state['pending_spell_reaction'] = pending
    if mode == 'slot_lost':
        hero.spell_slots = {'3rd': 0}
    combat.turn_states = {hero.id: state}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    projected = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_spell_reaction']
    assert projected['can_react']
    assert bool(projected['options']) == (mode not in {'own_bonus', 'slot_lost'})
    request = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': 'enemy',
        'pending_reaction_id': pending['pending_reaction_id'], 'reaction_type': 'counterspell'}
    if mode in {'own_bonus', 'slot_lost'}:
        invalid = await client.post(url + '/reaction', headers=headers, json=request)
        assert invalid.status_code in {400, 409}, invalid.text
        request['reaction_type'] = 'decline'
    result = await client.post(url + '/reaction', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert bool(combat.turn_states[hero.id].get(OWN_TURN_CAST)) == (mode == 'own_failed')
    assert hero.spell_slots['3rd'] == (1 if mode == 'own_bonus' else 0)
    assert 'pending_spell_reaction' not in combat.turn_states[hero.id]


@pytest.mark.parametrize('history', ['own_turn_reaction_spell_cast', 'leveled_action_spell_cast'])
async def test_old_bonus_spell_confirmation_cancels_without_cost_or_lock(client, db_session, spell_battle, history):
    from services.spell_service import SPELL_REGISTRY
    session, hero, combat, headers, body = spell_battle
    misty = next(name for name, spell in SPELL_REGISTRY.items() if spell.get('name_en') == 'Misty Step')
    hero.level = 5
    hero.known_spells = hero.prepared_spells = ['Misty Step']
    hero.spell_slots = {'2nd': 1}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers,
        json={**body, 'spell_name': misty, 'spell_level': 2, 'target_ids': [hero.id], 'destination': '4_5'})
    assert prepared.status_code == 200, prepared.text
    await update_state(db_session, combat, hero.id, **{history: True})
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    cancelled = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert cancelled.status_code == 200, cancelled.text
    assert '已取消' in cancelled.json()['narration']
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == cancelled.json()
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert hero.spell_slots == {'2nd': 1}
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 5}
    assert 'pending_spell' not in combat.turn_states[hero.id]
    assert not combat.turn_states[hero.id]['bonus_action_used']
