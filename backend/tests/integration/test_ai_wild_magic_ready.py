"""A delegated Ready cast owns its Wild Magic choices until initiative can advance."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_illusions import (
    command, pick, setup, two_observers, cantrip_scene,  # noqa: F401
)
from tests.integration.test_burning_hands_147_acceptance import dice_spy, refresh
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_ready_illusions import movement

pytestmark = pytest.mark.integration


def freeze_dice(monkeypatch, *, quiet=False, failed=False):
    from services import dnd_wild_magic

    monkeypatch.setattr(dnd_wild_magic.random, 'randint', lambda _low, high:
        {4:2, 6:3, 20:1 if failed else 13 if quiet else 10, len(dnd_wild_magic.WILD_MAGIC_TABLE)-1:3}[high])
    return dice_spy(monkeypatch)


async def configure(client, db, observers, kind):
    session, caster, visitor, _, _ = observers
    uses_feat = kind == 'feat'
    combat = await setup(client, db, observers, feat=uses_feat)
    caster.char_class, caster.subclass, caster.level = 'Sorcerer', 'Wild Magic', 5
    caster.ability_scores = {**caster.ability_scores, 'cha':18, 'dex':10, 'con':8 if kind=='broken_hold' else 30}
    caster.derived = {**calc_derived('Sorcerer', 5, caster.ability_scores, subclass=caster.subclass), 'hp_max':100}
    caster.hp_current = visitor.hp_current = 100
    caster.known_spells = [] if uses_feat else ['Disguise Self']
    caster.prepared_spells, caster.cantrips = [], []
    caster.spell_slots = {} if uses_feat else {'1st':2,'3rd':1}
    caster.class_resources = {**(caster.class_resources or {}), 'tides_of_chaos_used':kind!='quiet'}
    caster.equipment = {'gear':['Component Pouch']}
    visitor.ability_scores = {**visitor.ability_scores, 'int':10, 'dex':10}
    if kind == 'indomitable':
        visitor.char_class, visitor.level = 'Fighter', 9
        visitor.class_resources = {'indomitable_remaining':1}
    elif kind in {'absorb','counterspell','parent_countered'}:
        visitor.char_class, visitor.level = 'Wizard', 5
        visitor.known_spells = visitor.prepared_spells = ['Absorb Elements' if kind=='absorb' else 'Counterspell']
        visitor.spell_slots = {'1st':2} if kind=='absorb' else {'3rd':2}
    visitor.derived = {**calc_derived(visitor.char_class, visitor.level, visitor.ability_scores), 'hp_max':100}
    enemy, = session.game_state['enemies']
    enemy = {**enemy, 'hp_current':100, 'hp_max':100, 'ability_scores':{'dex':10,'con':10},
        'derived':{**(enemy.get('derived') or {}), 'hp_max':100,
            'ability_modifiers':{'dex':0,'con':0}}}
    session.game_state = {**session.game_state,'enemies':[enemy]}
    await db.commit()
    return combat


@pytest.mark.parametrize('kind', ['quiet','feat','indomitable','absorb','counterspell','parent_countered','broken_hold',
    'indomitable_extended','indomitable_subtle'])
async def test_delegated_wild_ready_uses_original_turn_through_surge_and_release(
        client, db_session, two_observers, monkeypatch, kind):
    session, caster, visitor, owner, guest = two_observers
    extended = kind == 'indomitable_extended'
    subtle = kind == 'indomitable_subtle'
    if extended or subtle:
        kind = 'indomitable'
    combat = await configure(client, db_session, two_observers, kind)
    if subtle:
        caster.class_resources = {**caster.class_resources, 'metamagic_known': ['extended', 'subtle'],
            'sorcery_points': 1}
        await db_session.commit()
    route = f'/game/combat/{session.id}'
    request = command(combat)
    tag = '魔法学徒次数' if kind == 'feat' else '1环法术位'
    if extended:
        tag += ' · 延时法术 1 点'
    if subtle:
        tag += ' · 精妙法术 1 点'
    model, _ = pick(monkeypatch, '一身旅行斗篷', action='ready_spell', tag=tag)
    rolls = freeze_dice(monkeypatch, quiet=kind=='quiet', failed=kind=='broken_hold')
    initial = await send(client, route+'/ai-turn', owner, request)
    assert initial.json()['action'] == 'ready_action'
    assert (await send(client, route+'/ai-turn', owner, request)).content == initial.content
    assert (await client.post(route+'/ai-turn', headers=guest, json=request)).status_code == 403
    await refresh(db_session, session, combat, caster, visitor)
    assert caster.spell_slots == ({} if kind=='feat' else {'1st':1,'3rd':1})
    waiting = kind in {'indomitable','absorb','counterspell','parent_countered'}
    assert initial.json().get('pending_save', False) is waiting
    assert combat.current_turn_index == (0 if waiting else 1)
    if kind in {'counterspell','parent_countered'}:
        first_prompt = await prompt(client, session, visitor, guest)
        assert first_prompt['spell_name'] == '易容术'
        parent_choice = choice(visitor, combat, first_prompt,
            'counterspell' if kind=='parent_countered' else 'decline',
            spell_slot_level=3 if kind=='parent_countered' else None)
        first_answer = await send(client, route+'/reaction', guest, parent_choice)
        if kind=='counterspell':
            assert first_answer.json().get('pending_save')
            current = await send(client, route+'/ai-turn', owner, request)
            assert current.json()['pending_counterspell']
            assert current.json()['next_turn_index'] == 0
            assert not current.json().get('reaction_prompt')
            child_prompt = await prompt(client, session, visitor, guest)
            assert child_prompt['spell_name'] == '火球术'
            command_body = choice(visitor, combat, child_prompt, 'counterspell', spell_slot_level=3)
    if kind in {'indomitable','absorb'}:
        snapshot = (await client.get(route, headers=guest)).json()
        key = 'pending_indomitable' if kind=='indomitable' else 'pending_attack_reaction'
        saved = snapshot['turn_states'][visitor.id][key]
        command_body = {'character_id':visitor.id, 'combat_id':combat.id,
            'pending_reaction_id':saved['pending_reaction_id'],
            'reaction_type':'decline' if kind=='indomitable' else 'absorb_elements'}
        assert not initial.json().get('reaction_prompt')
    if kind in {'indomitable','absorb','counterspell'}:
        denied = await client.post(route+'/reaction', headers=owner, json=command_body)
        assert denied.status_code == 403
        settled = await send(client, route+'/reaction', guest, command_body)
        assert not settled.json().get('pending_save')
        replay = await send(client, route+'/reaction', guest, command_body)
        assert replay.json() == settled.json()
        assert replay.content == settled.content
        if subtle:
            assert '易容术' not in settled.json().get('narration', '')
            assert settled.json()['wild_magic_surge']['fireball_result']['damage'] > 0

    final = await send(client, route+'/ai-turn', owner, request)
    assert final.json()['next_turn_index'] == 1 and not final.json().get('pending_save')
    assert not any(key in final.text for key in ('ai_ready_wild_receipt','ai_ready_turn_token','wild_magic_ready_parent'))
    await refresh(db_session, combat, session, caster, visitor)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == visitor.id
    held = kind not in {'parent_countered','broken_hold'}
    assert bool(final.json().get('ready_action')) is held
    damage = kind in {'indomitable','absorb','broken_hold'}
    assert caster.hp_current == (76 if damage else 100)
    assert visitor.hp_current == (88 if kind=='absorb' else 76 if damage else 100)
    if kind == 'counterspell':
        assert final.json()['wild_magic_surge']['fireball_result']['status'] == 'countered'
    elif damage:
        assert final.json()['wild_magic_surge']['fireball_result']['damage'] > 0
    assert 'pending_spell' not in get_turn_state(combat, caster.id)
    assert not read_gameplay_state(session).adjudication.disguises
    expected_draws = int(damage or kind=='counterspell')
    assert sum(call.args==(0,19) for call in rolls.call_args_list) == expected_draws
    assert sum(call.args==(1,6) for call in rolls.call_args_list) == 8*int(damage)
    if kind == 'quiet':
        assert [call.args for call in rolls.call_args_list] == [(1,20)]
    if kind in {'feat','parent_countered'}:
        assert not rolls.call_count and caster.class_resources['tides_of_chaos_used']
    if held:
        hold = get_turn_state(combat,caster.id)['ready_action']
        dc = hold['ready_illusion_cast']['dc']
        calls = rolls.call_count
        moved = await send(client, route+'/move', guest, movement(combat,visitor,3))
        if subtle:
            assert moved.json()['ready_action_results'] == []
            guest_history = await client.get(f'/game/sessions/{session.id}', headers=guest)
            assert '易容术' not in str(guest_history.json()['logs'])
        else:
            assert moved.json()['ready_action_results'][0]['applied']
        await refresh(db_session, session, caster, combat)
        assert not caster.concentration
        effect = read_gameplay_state(session).adjudication.disguises[caster.id]
        assert effect.spell_save_dc == dc and effect.expires_at_tick == (1200 if extended else 600)
        if extended:
            assert caster.class_resources['sorcery_points'] == 4
        assert caster.spell_slots == ({} if kind=='feat' else {'1st':1,'3rd':1})
        assert rolls.call_count == calls
    assert model.ainvoke.await_count == 1
    assert (await send(client, route+'/ai-turn', owner, request)).content == final.content


@pytest.mark.parametrize('fault', ['before_commit','after_commit'])
async def test_delegated_wild_ready_replays_original_ai_and_defender_after_commit_fault(
        client, db_session, two_observers, monkeypatch, fault):
    from services import combat_spell_save_decision_service as decisions

    session, caster, visitor, owner, guest = two_observers
    combat = await configure(client, db_session, two_observers, 'indomitable')
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model, _ = pick(monkeypatch, '一身旅行斗篷', action='ready_spell', tag='1环法术位')
    rolls = freeze_dice(monkeypatch)
    await send(client, route+'/ai-turn', owner, request)
    await refresh(db_session, combat, session, caster, visitor)
    snapshot = (await client.get(route, headers=guest)).json()
    incoming = snapshot['turn_states'][visitor.id]['pending_indomitable']
    answer = {'character_id':visitor.id, 'combat_id':combat.id, 'reaction_type':'decline',
        'pending_reaction_id':incoming['pending_reaction_id']}
    frozen = deepcopy(get_turn_state(combat,caster.id)['pending_spell'])
    original = decisions.commit_revisioned

    async def sabotage(db, current_session, **kwargs):
        if fault=='after_commit':
            await original(db, current_session, **kwargs)
        raise RuntimeError('delegated-ready-child-commit')

    with monkeypatch.context() as injected:
        injected.setattr(decisions, 'commit_revisioned', sabotage)
        with pytest.raises(RuntimeError, match='delegated-ready-child-commit'):
            await client.post(route+'/reaction', headers=guest, json=answer)
    await refresh(db_session, combat, session, caster, visitor)
    assert caster.spell_slots == {'1st':1,'3rd':1}
    if fault=='before_commit':
        assert combat.current_turn_index == 0 and caster.hp_current == visitor.hp_current == 100
        assert get_turn_state(combat,caster.id)['pending_spell'] == frozen
    else:
        assert combat.current_turn_index == 1 and caster.hp_current == visitor.hp_current == 76
    calls = rolls.call_count
    final = await send(client, route+'/reaction', guest, answer)
    if fault=='after_commit':
        assert rolls.call_count == calls
    restored = await send(client, route+'/ai-turn', owner, request)
    assert restored.json()['next_turn_index'] == 1 and restored.json()['ready_action']
    assert sum(call.args==(0,19) for call in rolls.call_args_list) == 1 and model.ainvoke.await_count == 1
    assert (await send(client, route+'/reaction', guest, answer)).content == final.content


async def test_closing_battle_settles_child_counterspell_without_advance_or_recast(
        client, db_session, two_observers, monkeypatch):
    from services.long_casting_clock_service import finish_combat_clock

    session, caster, visitor, owner, guest = two_observers
    combat = await configure(client, db_session, two_observers, 'counterspell')
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model, _ = pick(monkeypatch, '一身旅行斗篷', action='ready_spell', tag='1环法术位')
    rolls = freeze_dice(monkeypatch)
    await send(client, route+'/ai-turn', owner, request)
    before = await prompt(client, session, visitor, guest)
    response = await send(client, route+'/reaction', guest, choice(visitor, combat, before, 'decline'))
    assert response.json()['pending_save']
    await refresh(db_session, session, combat, caster, visitor)
    await finish_combat_clock(db_session, session, combat)
    await db_session.commit()
    settled = await send(client, route+'/ai-turn', owner, request)
    assert settled.json()['combat_over'] and settled.json()['next_turn_index'] == 0
    assert not settled.json().get('pending_counterspell') and not settled.json().get('reaction_prompt')
    await refresh(db_session, session, caster, combat, visitor)
    state = read_gameplay_state(session).adjudication
    assert not state.instant_counter_windows and not state.disguises
    assert not get_turn_state(combat,caster.id).get('pending_spell')
    assert caster.concentration is None and not get_turn_state(combat,caster.id).get('ready_action')
    assert caster.spell_slots == {'1st':1,'3rd':1} and visitor.spell_slots == {'3rd':2}
    assert [call.args for call in rolls.call_args_list] == [(0,19)] and model.ainvoke.await_count == 1


async def test_delegated_wild_ready_finishes_after_banishment_arrival(
        client, db_session, two_observers, monkeypatch):
    from models import Character
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment

    session, caster, visitor, owner, guest = two_observers
    combat = await configure(client, db_session, two_observers, 'arrival')
    visitor.proficient_saves = []
    visitor.concentration = 'Banishment'
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=visitor.user_id,
        name='异界归客', race='Human', char_class='Fighter', level=13, is_player=False, hp_current=60,
        ability_scores=dict(str=10,dex=10,con=10,int=10,wis=10,cha=10), derived={'hp_max':60,'ac':10},
        class_resources={'indomitable_remaining':2,'native_plane':'astral'})
    db_session.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids':[visitor.id, passenger.id]}
    set_character_control(session, passenger, user_id=visitor.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id':passenger.id,'name':passenger.name,'is_enemy':False}]
    combat.entity_positions = {**combat.entity_positions, passenger.id:{'x':11,'y':8}}
    combat.grid_data = {**combat.grid_data,'11_8':{'type':'hazard','label':'返场火流',
        'damage_dice':'1d6','damage_type':'fire','save_dc':15,'save_ability':'dex','half_on_save':True}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=visitor.id,
        target_ids=[passenger.id], spell_level=4, cast_id='delegated-ready-existing-banishment')
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    request = command(combat)
    model, _ = pick(monkeypatch, '一身旅行斗篷', action='ready_spell', tag='1环法术位')
    rolls = freeze_dice(monkeypatch, failed=True)
    answer = await send(client, route+'/ai-turn', owner, request)
    assert answer.json()['return_spell'] and answer.json()['next_turn_index'] == 0
    replay = await send(client, route+'/ai-turn', owner, request)
    assert replay.json()['banishment_return'] == answer.json()['banishment_return']
    await refresh(db_session, session, caster, combat, visitor, passenger)
    assert combat.current_turn_index == 0 and caster.hp_current == visitor.hp_current == 76
    snapshot = (await client.get(route, headers=guest)).json()
    wait = snapshot['turn_states'][passenger.id]['pending_indomitable']
    reaction = {'character_id':passenger.id,'combat_id':combat.id,'reaction_type':'decline',
        'pending_reaction_id':wait['pending_reaction_id']}
    settled = await send(client, route+'/reaction', guest, reaction)
    restored = await send(client, route+'/ai-turn', owner, request)
    assert restored.json()['next_turn_index'] == 1 and restored.json()['ready_action']
    await refresh(db_session, session, caster, combat, visitor, passenger)
    assert combat.current_turn_index == 1 and passenger.hp_current == 57 and caster.concentration
    assert caster.spell_slots == {'1st':1,'3rd':1}
    assert restored.json()['wild_magic_surge']['fireball_result']['damage'] == 72
    assert sum(call.args==(0,19) for call in rolls.call_args_list) == 1 and model.ainvoke.await_count == 1
    assert (await send(client, route+'/reaction', guest, reaction)).content == settled.content
