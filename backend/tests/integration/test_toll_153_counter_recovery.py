"""Initial casting Counterspell ends before Toll samples its actual HP pool."""
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from services.gameplay_domain import read_gameplay_state
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy, refresh  # noqa: F401
from tests.integration.test_toll_the_dead_153_acceptance import toll_battle, assert_public, NAME  # noqa: F401

pytestmark = pytest.mark.integration


def record(case, name, value):
    output = os.environ.get('TOLL_COUNTER_ARTIFACTS')
    if output:
        folder = Path(output)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f'{case}-{name}.json').open('x', encoding='utf-8') as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)


def dictionaries(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from dictionaries(child)
    elif isinstance(value, list):
        for child in value:
            yield from dictionaries(child)


@pytest.mark.parametrize('initial_hp,effect_hp,faces', [(100,99,12), (99,100,8)])
async def test_counter_window_defers_hp_sampling_but_preserves_original_cast_and_receipts(
        client, db_session, toll_battle, combat_server_dice, monkeypatch,
        initial_hp, effect_hp, faces):
    session, caster, combat, headers, body, observer = toll_battle
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 2}
    observer.equipment = {}
    actors = deepcopy(session.game_state['enemies'])
    actors[0]['hp_current'] = initial_hp
    session.game_state = {**session.game_state, 'enemies': actors}
    await db_session.commit()
    original_dc, original_slots = caster.derived['spell_save_dc'], deepcopy(caster.spell_slots)
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    case = f'{initial_hp}-to-{effect_hp}'
    prepare = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepare.status_code == 200, prepare.text
    assert_public(prepare.json())
    command = {'pending_spell_id': prepare.json()['pending_spell_id']}
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=command)
    record(case, 'counter-waiting', waiting.json())
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    assert_public(waiting.json())
    assert rolls.call_count == 0, 'No original WIS or damage dice before Counterspell resolves'
    await refresh(db_session, session, caster, combat, observer)
    pending = deepcopy(combat.turn_states[caster.id]['pending_spell'])
    record(case, 'private-original-pending', pending)
    assert pending['cast_costs_paid'] and pending['pending_counterspell']
    assert pending['toll_cast_snapshot']['character_level'] == 5
    assert pending['toll_cast_snapshot']['spell_context']['spell_save_dc'] == original_dc
    assert not pending.get('toll_target_facts') and not pending.get('save_resolution')
    assert combat.turn_states[caster.id]['action_used']
    assert caster.spell_slots == original_slots and observer.spell_slots == {'3rd': 2}
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).json() == waiting.json()
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    prompt = public.json()['turn_states'][observer.id]['pending_spell_reaction']
    assert prompt['options'] and all(row['type'] == 'counterspell' for row in prompt['options'])
    # Trusted intervening state: sample HP now, but keep the original paid cast.
    actors = deepcopy(session.game_state['enemies'])
    actors[0]['hp_current'] = effect_hp
    session.game_state = {**session.game_state, 'enemies': actors}
    caster.level = 17
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    monkeypatch.setitem(SPELL_REGISTRY, NAME, {**SPELL_REGISTRY[NAME],
        'damage_type': 'fire', 'damage_dice': '99d8', 'cantrip_scale': {'1': '99d8'}})
    choice = {'character_id': observer.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    final = await client.post(url+'/reaction', headers=headers, json=choice)
    record(case, 'final-reaction', final.json())
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert_public(final.json())
    assert final.json()['damage'] == 6 and final.json()['target_state']['damage_type'] == 'necrotic'
    dice = [row for row in dictionaries(final.json()) if 'base_roll' in row]
    assert dice and all(row['base_roll']['notation'] == f'2d{faces}' for row in dice)
    saves = [row for row in dictionaries(final.json()) if 'd20' in row and 'dc' in row]
    assert saves and all(row['d20'] == 1 and row['dc'] == original_dc for row in saves)
    assert [call.args for call in rolls.call_args_list] == [(1,20),(1,faces),(1,faces)]
    await refresh(db_session, session, caster, combat, observer)
    assert session.game_state['enemies'][0]['hp_current'] == effect_hp-6
    assert caster.spell_slots == original_slots and observer.spell_slots == {'3rd': 2}
    assert not combat.turn_states[observer.id].get('reaction_used')
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    parent = await client.post(url+'/spell-confirm', headers=headers, json=command)
    record(case, 'final-confirm', parent.json())
    assert parent.status_code == 200 and parent.json()['damage'] == 6, parent.text
    assert not parent.json().get('pending_save')
    assert_public(parent.json())
    session_get = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert session_get.status_code == 200, session_get.text
    assert_public(session_get.json())
    record(case, 'final-session-get', session_get.json())
    await refresh(db_session, session, caster, combat, observer)
    state = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, observer.spell_slots))
    assert (await client.post(url+'/reaction', headers=headers, json=choice)).json() == final.json()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).json() == parent.json()
    await refresh(db_session, session, caster, combat, observer)
    assert state == (session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, observer.spell_slots)
    assert [call.args for call in rolls.call_args_list] == [(1,20),(1,faces),(1,faces)]
