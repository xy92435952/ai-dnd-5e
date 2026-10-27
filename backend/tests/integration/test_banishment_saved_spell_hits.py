"""Non-ray paid spell-hit waits close when either participant leaves."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice, start as start_character  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare as prepare_ready
from tests.integration.test_ray_damage_reactions import KINDS
from tests.integration.test_banishment_defense_recovery import mark_absent, STATUSES
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


async def keep_enemy_battle_open(db, session, combat):
    enemy = {'id': 'remaining-enemy', 'name': 'Remaining enemy', 'hp_current': 100,
        'derived': {'hp_max': 100, 'ac': 10}, 'conditions': []}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    combat.turn_order = [*combat.turn_order, {'character_id': enemy['id'], 'name': enemy['name']}]
    combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 12, 'y': 12}}
    await db.commit()


async def start(client, db, battle, dice, intent, monkeypatch, kind, missile=False, *, last_enemy=False):
    session, caster, combat, headers, body, ward = battle
    dice(d20=[10], damage=[3])
    url, model = f'/game/combat/{session.id}', None
    spell, level = ('魔法飞弹', 1) if missile else ('火焰射线', 0)
    if kind.startswith('ready_'):
        _, root, source = await prepare_ready(client, db, battle, intent,
            caster_kind='character' if kind == 'ready_character' else 'enemy', missile=missile)
        if kind == 'ready_enemy' and not last_enemy:
            await keep_enemy_battle_open(db, session, combat)
        waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=root)
        assert waiting.status_code == 200, waiting.text
    elif kind == 'ai':
        enemy = {'id': 'target', 'name': 'Enemy mage', 'hp_current': 100,
            'known_spells': [spell], 'spell_slots': {'1st': 2},
            'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 6, 'spell_save_dc': 14}, 'conditions': []}
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        combat.turn_order = [combat.turn_order[-1], *combat.turn_order[:-1]]
        model = AsyncMock(return_value={'action_type': 'spell', 'action_name': spell,
            'spell_level': level, 'target_id': ward.id, 'reason': 'fixed test', '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', model)
        monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
        monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
        await db.commit()
        if not last_enemy:
            await keep_enemy_battle_open(db, session, combat)
        root, source = {'expected_turn_token': '1:0:target'}, 'target'
        waiting = await client.post(url+'/ai-turn', headers=headers, json=root)
        assert waiting.status_code == 200, waiting.text
    else:
        caster.known_spells = ['Magic Missile']
        body.update(spell_name=spell, spell_level=level)
        await db.commit()
        _, root, _ = await start_character(client, battle)
        source = caster.id
    for obj in (session, caster, combat, ward):
        await db.refresh(obj)
    prompt = deepcopy(combat.turn_states[ward.id]['pending_attack_reaction'])
    return dict(url=url, root=root, source=source, model=model, prompt=prompt,
        states=deepcopy(combat.turn_states), slots=deepcopy(caster.spell_slots),
        enemy_slots=deepcopy(session.game_state['enemies'][0].get('spell_slots')))


def saved_hit(case, kind):
    state = case['states'][case['source']]
    if kind == 'character':
        return state['pending_spell']
    if kind == 'ai':
        return state['ai_spell_continuation']['hit_resolution']
    context = state['pending_ready_spell_hit']['context']
    return context.get('pending') or context


def finished_dice(kind, done):
    return done['dice_detail'] if kind == 'character' else done['dice_result']['dice']


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('decline', [False, True])
@pytest.mark.parametrize('status', STATUSES)
async def test_paid_single_spell_hit_closes_on_absence(client, db_session, shield_battle, combat_server_dice,
        combat_turn_intent, monkeypatch, kind, missile, who, decline, status):
    session, caster, combat, headers, _, ward = shield_battle
    case = await start(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, missile)
    participant = ward if who == 'target' else caster if case['source'] == caster.id else 'enemy'
    await mark_absent(db_session, session, combat, participant, status)
    absent_id = ward.id if who == 'target' else case['source']
    if status != 'return_pending':
        await remove_position(db_session, combat, absent_id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=headers)).json()
    p = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert p['options'] == [] and p['can_react'] and p['cancelled_action'] == 'spell_hit', p
    answer = choice(ward, combat, case['prompt'], 'decline' if decline else 'shield')
    one, two = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json()
    done = one.json()
    if kind == 'character':
        assert done['caster_state']['entity_id'] == caster.id
        assert done['caster_state']['spell_slots'] == case['slots']
    assert finished_dice(kind, done)['attack_roll'] == saved_hit(case, kind).get('attack_roll')
    assert finished_dice(kind, done)['cancelled'] and done['damage'] == 0
    assert done['reaction_effect']['cancelled'] and done['reaction_effect']['cancelled_action'] == 'spell_hit'
    assert not done.get('pending_defense') and not done.get('pending_save') and not done.get('pending_movement')
    for obj in (session, caster, combat, ward):
        await db_session.refresh(obj)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 3
    assert caster.spell_slots == case['slots']
    assert session.game_state['enemies'][0].get('spell_slots') == case['enemy_slots']
    assert combat.turn_states[ward.id].get('reaction_used') == case['states'][ward.id].get('reaction_used')
    if status != 'return_pending' or (who == 'target' and kind.startswith('ready_')):
        assert absent_id not in combat.entity_positions
    assert not combat.turn_states[ward.id].get('pending_attack_reaction')
    state = combat.turn_states[case['source']]
    assert state['action_used']
    if missile:
        assert state['leveled_action_spell_cast'] if not kind.startswith('ready_') else state['reaction_used']
    if kind.startswith('ready_') and who == 'source':
        assert combat.entity_positions[ward.id] == {'x': 7, 'y': 5}
    assert not state.get('pending_spell') and not state.get('ai_spell_continuation') and not state.get('pending_ready_spell_hit')
    if case['model']:
        assert case['model'].call_count == 1 and combat.current_turn_index != 0
    assert (await client.post(case['url']+'/reaction', headers=headers, json=answer)).json() == done
    route = '/move' if kind.startswith('ready_') else '/ai-turn' if kind == 'ai' else '/spell-confirm'
    old = await client.post(case['url']+route, headers=headers, json=case['root'])
    assert old.status_code == (409 if kind == 'ai' else 200), old.text
    if kind != 'ai':
        assert not old.json().get('pending_defense') and not old.json().get('pending_save') and not old.json().get('pending_movement')
        root_dice = old.json()['ready_action_results'][-1]['dice_detail'] if kind.startswith('ready_') else old.json()['dice_detail']
        assert root_dice['attack_roll'] == saved_hit(case, kind).get('attack_roll')


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('missile', [False, True])
async def test_cancelled_hit_closes_after_defender_loses_shield_and_reaction(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, missile):
    session, _, combat, headers, _, ward = shield_battle
    case = await start(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, missile)
    await mark_absent(db_session, session, combat, ward)
    ward.known_spells, ward.spell_slots, ward.conditions = [], {'1st': 0}, ['incapacitated']
    combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'reaction_used': True}}
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    p = (await client.get(case['url'], headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert p['can_react'] and p['options'] == [] and p['cancelled_action'] == 'spell_hit'
    done = await client.post(case['url']+'/reaction', headers=headers, json=choice(ward, combat, case['prompt']))
    assert done.status_code == 200 and done.json()['reaction_effect']['cancelled'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and ward.spell_slots == {'1st': 0} and ward.conditions == ['incapacitated']


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('field', ['target_id', 'combat_id', 'pending_reaction_id', 'pending_spell_id', 'reaction_type'])
async def test_absent_hit_still_requires_original_request_and_stage(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, missile, field):
    session, _, combat, headers, _, ward = shield_battle
    case = await start(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, missile)
    await mark_absent(db_session, session, combat, ward)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = choice(ward, combat, case['prompt'])
    wrong = {**answer, field: 'absorb_elements' if field == 'reaction_type' else str(uuid4())}
    rejected = await client.post(case['url']+'/reaction', headers=headers, json=wrong)
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 3
    assert combat.turn_states[ward.id]['pending_attack_reaction']['pending_reaction_id'] == answer['pending_reaction_id']
    done = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['reaction_effect']['cancelled'], done.text


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_paid_hit_recovery_is_atomic_with_original_receipt(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, missile, after_commit):
    from services import state_revision_service as revisions
    from services import combat_ai_spell_save_decision_service as ai_choices
    from services import combat_spell_hit_reaction_service as human_choices
    session, caster, combat, headers, _, ward = shield_battle
    case = await start(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, missile)
    await mark_absent(db_session, session, combat, ward)
    await remove_position(db_session, combat, ward.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = choice(ward, combat, case['prompt'])
    commit = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(revisions.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('saved spell commit failed')
    for module in (revisions, ai_choices, human_choices):
        monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='saved spell commit failed'):
        await client.post(case['url']+'/reaction', headers=headers, json=answer)
    for module in (revisions, ai_choices, human_choices):
        monkeypatch.setattr(module, 'commit_revisioned', commit)
    await db_session.refresh(combat)
    assert bool(combat.turn_states[ward.id].get('pending_attack_reaction')) == (not after_commit)
    done = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['reaction_effect']['cancelled'], done.text
    assert (await client.post(case['url']+'/reaction', headers=headers, json=answer)).json() == done.json()
    for obj in (ward, caster, session):
        await db_session.refresh(obj)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 3 and caster.spell_slots == case['slots']
    assert session.game_state['enemies'][0].get('spell_slots') == case['enemy_slots']


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('missile', [False, True])
async def test_paid_hit_recovery_and_replay_follow_current_controller(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, sample_user, kind, missile):
    from datetime import datetime
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    case = await start(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, missile)
    guest = User(id=str(uuid4()), username='saved-hit-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    await mark_absent(db_session, session, combat, ward)
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    for call in sent.await_args_list:
        event = str(call.args[2])
        for private in ('pending_spell_hit', 'ai_spell_continuation', 'pending_ready_spell_hit', 'hit_resolution', 'cast_state'):
            assert private not in event
        assert ('pending_attack_reaction' in event) == (call.args[1] == guest.id)
    assert sent.await_count == 2
    snapshot = (await client.get(case['url'], headers=guest_headers)).json()
    p = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert p['cancelled_action'] == 'spell_hit'
    assert 'pending_attack_reaction' not in str((await client.get(case['url'], headers=host)).json())
    answer = choice(ward, combat, p)
    assert (await client.post(case['url']+'/reaction', headers=host, json=answer)).status_code == 403
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(case['url']+'/reaction', headers=guest_headers, json=answer)
    assert done.status_code == 200 and done.json()['reaction_effect']['cancelled'], done.text
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(case['url']+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    replay = await client.post(case['url']+'/reaction', headers=host, json=answer)
    assert replay.status_code == 200 and replay.json()['reaction_effect']['cancelled'], replay.text


@pytest.mark.parametrize('kind', ['ai', 'ready_enemy'])
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('decline', [False, True])
async def test_last_enemy_departure_finishes_hit_and_keeps_receipt_after_combat_cleanup(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, missile, decline):
    from models import CombatState
    session, _, combat, headers, _, ward = shield_battle
    case = await start(client, db_session, shield_battle, combat_server_dice, combat_turn_intent, monkeypatch,
        kind, missile, last_enemy=True)
    combat_id = combat.id
    await mark_absent(db_session, session, combat, 'enemy', 'departed')
    await remove_position(db_session, combat, case['source'])
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = choice(ward, combat, case['prompt'], 'decline' if decline else 'shield')
    done = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['reaction_effect']['cancelled'] and done.json()['damage'] == 0
    assert finished_dice(kind, done.json())['attack_roll'] == saved_hit(case, kind).get('attack_roll')
    db_session.expire_all()
    assert await db_session.get(CombatState, combat_id) is None
    replay = await client.post(case['url']+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and replay.json() == done.json(), replay.text
    if kind == 'ready_enemy':
        root = await client.post(case['url']+'/move', headers=headers, json=case['root'])
        assert root.status_code == 200 and root.json()['combat_over'] and not root.json().get('pending_movement'), root.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 3
