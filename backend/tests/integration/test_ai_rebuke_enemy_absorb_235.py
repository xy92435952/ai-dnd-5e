"""Preserve paid AI weapon and ray damage through Rebuke and Absorb Elements."""

from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_return_rebuke_counterspell import (  # noqa: F401
    incoming_battle, prepare as prepare_return,
)
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ray_aftermath import after_prompt
from tests.integration.test_ray_concentration import rays_from_result
from tests.integration.test_ray_damage_reactions import start as start_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import choice as hit_choice, shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


def give_enemy_absorb(session, eligible):
    enemy, = deepcopy(session.game_state['enemies'])
    slots = {key: count for key, count in enemy['spell_slots'].items() if key == '2nd'}
    spells = ['灼热射线'] if slots else []
    if slots:
        assert slots['2nd'] == 1  # The original ray has already paid from two slots.
        if not eligible:
            slots['2nd'] = 0
    slots['1st'] = int(eligible)
    enemy.update(char_class='Wizard', known_spells=[*spells, 'Absorb Elements'],
        prepared_spells=[*spells, 'Absorb Elements'], spell_slots=slots, equipment={})
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    return enemy['id']


async def prepare_return_chain(client, db, fixture, recorded_dice, *, observer, eligible=True):
    session, hero, combat, _, decision = fixture
    queue, rolls = recorded_dice
    url, root, prior_ally, hazard, cast, initial = await prepare_return(client, db, fixture, queue)
    await refresh(db, session, hero, combat, prior_ally)
    source = give_enemy_absorb(session, eligible)
    prior_ally.known_spells = prior_ally.prepared_spells = []
    peer, guest = await add_counter_guest(db, session, combat, hero, position=7) if observer else (None, None)
    await db.commit()
    assert initial['damage'] == 6 and initial['attack_result']['d20'] == 15
    assert hero.hp_current == 24 and get_turn_state(combat, source)['attacks_made'] == 1
    assert not get_turn_state(combat, source).get('reaction_used')
    return url, root, cast, peer, {**initial, 'guest_headers': guest, 'hazard': hazard,
        'source': source, 'rolls': list(rolls), 'decision': decision}


async def prepare_ray_chain(client, db, fixture, turn_intent, recorded_dice, monkeypatch, *, observer, eligible=True):
    session, hero, combat, headers, _, ward = fixture
    queue, rolls = recorded_dice
    queue(d20=[15], damage=[5])
    url, root, source, initial, decision = await start_ray(client, db, fixture, turn_intent, monkeypatch,
        kind='ai', mode='after_damage')
    incoming = await after_prompt(client, url, headers, ward)
    await refresh(db, session, combat, ward, hero)
    assert give_enemy_absorb(session, eligible) == source
    peer, guest = await add_counter_guest(db, session, combat, hero, position=5) if observer else (None, None)
    if observer:
        set_character_control(session, ward, user_id=hero.user_id)
    await db.commit()
    assert incoming['ray_progress'] == {'current': 1, 'total': 3} and ward.hp_current == 90
    assert rolls == [(20, 15), (6, 5), (6, 5)] and not get_turn_state(combat, source).get('reaction_used')
    cast = hit_choice(ward, combat, incoming, 'hellish_rebuke')
    return url, root, cast, peer, {**initial, 'guest_headers': guest, 'source': source,
        'rolls': list(rolls), 'decision': decision}


MODES = [
    ('automatic', 1, 3),
    ('exhausted', 1, 7),
    ('decline-both', 20, 1),
    ('counter-absorb', 1, 7),
]


@pytest.mark.parametrize('mode,save_face,damage', MODES)
async def test_returned_ai_attack_keeps_its_paid_hit_through_rebuke_absorb(
        client, db_session, recorded_dice, incoming_battle, mode, save_face, damage):
    session, defender, combat, host, _ = incoming_battle
    chain = await prepare_return_chain(client, db_session, incoming_battle, recorded_dice,
        observer=mode in {'decline-both', 'counter-absorb'}, eligible=mode != 'exhausted')
    await verify_chain(client, db_session, session, defender, combat, host, recorded_dice, chain,
        kind='return', mode=mode, save_face=save_face, damage=damage)


@pytest.mark.parametrize('mode,save_face,damage', MODES)
async def test_active_ai_scorching_ray_keeps_its_paid_rays_through_rebuke_absorb(
        client, db_session, recorded_dice, shield_battle, combat_turn_intent, monkeypatch, mode, save_face, damage):
    session, _, combat, host, _, defender = shield_battle
    chain = await prepare_ray_chain(client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch,
        observer=mode in {'decline-both', 'counter-absorb'}, eligible=mode != 'exhausted')
    await verify_chain(client, db_session, session, defender, combat, host, recorded_dice, chain,
        kind='ray', mode=mode, save_face=save_face, damage=damage)


async def verify_chain(client, db_session, session, defender, combat, host, recorded_dice, chain, *,
        kind, mode, save_face, damage):
    has_counter = mode in {'decline-both', 'counter-absorb'}
    expect_absorb = mode != 'exhausted'
    queue, rolls = recorded_dice
    url, root, cast, peer, initial = chain
    paid_hp, final_hp = (24, 20) if kind == 'return' else (90, 70)
    paid_slots = 2
    source = initial['source']
    guest = initial['guest_headers']
    label = f'{kind}-rebuke-absorb-{mode}'
    prior_rolls = initial['rolls']
    expected_rebuke_dice = [*prior_rolls, (10, 3), (10, 4), (20, save_face)]
    next_dice = [(20, 15), (6, 4)] if kind == 'return' else [(20, 15), (6, 5), (6, 5)] * 2
    queue(d20=[save_face, 15, 15], damage=[3, 4, 5])
    response = await request(client, label + '-cast', url + '/reaction', host, cast)

    earlier = None
    if has_counter:
        assert response['pending_counterspell'] and rolls == prior_rolls
        first = await guest_prompt(client, label + '-first-counter', url, guest, peer, defender.id)
        earlier = choice(peer, combat, first, 'decline')
        response = await request(client, label + '-first-choice', url + '/reaction', guest, earlier)

    await refresh(db_session, session, combat, defender)
    enemy, = session.game_state['enemies']
    assert enemy['spell_slots']['1st'] == 0, {'hp': enemy['hp_current'], 'slots': enemy['spell_slots']}
    if kind == 'ray':
        assert enemy['spell_slots']['2nd'] == int(expect_absorb)
    assert bool(get_turn_state(combat, source).get('reaction_used')) is expect_absorb
    assert defender.spell_slots['1st'] == paid_slots and initial['decision'].await_count == 1

    nested = None
    if has_counter:
        assert response['pending_counterspell'] and enemy['hp_current'] == 100 and defender.hp_current == paid_hp
        assert rolls == expected_rebuke_dice
        assert len(read_gameplay_state(session).adjudication.instant_counter_windows) == 1
        second = await guest_prompt(client, label + '-absorb-counter', url, guest, peer, source)
        assert second['pending_reaction_id'] != first['pending_reaction_id']
        waiting_board = await request(client, label + '-host-board', url, host)
        assert (waiting_board['turn_states'].get(peer.id) or {}).get('pending_spell_reaction') is None
        saved_root = await request(client, label + '-root-wait', url + '/ai-turn', host, root)
        assert saved_root['pending_counterspell'] and saved_root.get('reaction_prompt') is None
        if kind == 'return':
            assert saved_root['damage'] == 6 and saved_root['attack_result'] == initial['attack_result']
            saved_hazard = await request(client, label + '-hazard-wait', url + '/reaction', host, initial['hazard'])
            assert saved_hazard['pending_counterspell'] and saved_hazard.get('reaction_prompt') is None
            assert saved_hazard['banishment_return'] == saved_root['banishment_return']
        saved_cast = await request(client, label + '-cast-wait', url + '/reaction', host, cast)
        assert saved_cast['pending_counterspell'] and saved_cast.get('reaction_prompt') is None
        nested = (choice(peer, combat, second, 'counterspell', spell_slot_level=3)
                  if mode == 'counter-absorb' else choice(peer, combat, second, 'decline'))
        await request(client, label + '-non-owner', url + '/reaction', host, nested, status=403)
        assert rolls == expected_rebuke_dice
        settled = await request(client, label + '-second-choice', url + '/reaction', guest, nested)
        assert not settled.get('pending_counterspell')

    final = await request(client, label + '-cast-terminal', url + '/reaction', host, cast)
    assert not final.get('pending_counterspell')
    effect = final['reaction_effect']
    assert effect['damage_roll']['rolls'] == [3, 4] and effect['save']['d20'] == save_face
    assert effect['damage_dealt'] == damage and effect['target_id'] == source
    if expect_absorb:
        defense = effect['enemy_absorption']
        assert defense['target_id'] == source and defense['damage_type'] == 'fire' and defense['slot_used'] == '1st'
        assert defense['counterspelled'] is (mode == 'counter-absorb')
    else:
        assert 'enemy_absorption' not in effect

    if kind == 'return':
        assert rolls == expected_rebuke_dice and final['ai_turn_resumable']
        queue(d20=[15], damage=[4])
    terminal = await request(client, label + '-root-terminal', url + '/ai-turn', host, root)
    assert not terminal.get('pending_counterspell') and not terminal.get('reaction_prompt')
    if kind == 'return':
        assert terminal['ai_return_complete'] and terminal['damage'] == 10
        assert terminal['attack_result'] == initial['attack_result']
        returned = await request(client, label + '-return-replay', url + '/reaction', host, initial['hazard'])
        assert returned['ai_return_complete'] and returned['banishment_return'] == terminal['banishment_return']
    else:
        assert [ray['damage'] for ray in rays_from_result('ai', terminal)] == [10, 10, 10]
        assert not terminal.get('pending_after_damage')
    assert await request(client, label + '-root-exact-replay', url + '/ai-turn', host, root) == terminal
    saved_cast = await request(client, label + '-cast-final-replay', url + '/reaction', host, cast)
    assert saved_cast['reaction_effect'] == effect and not saved_cast.get('pending_counterspell')
    assert await request(client, label + '-cast-exact-replay', url + '/reaction', host, cast) == saved_cast

    if has_counter:
        for index, command in enumerate((earlier, nested)):
            saved = await request(client, f'{label}-choice-{index}-final-replay', url + '/reaction', guest, command)
            assert not saved.get('pending_counterspell') and saved['reaction_effect']['damage_dealt'] == damage
            assert await request(client, f'{label}-choice-{index}-exact-replay', url + '/reaction', guest, command) == saved
        await db_session.refresh(peer)
        assert peer.spell_slots == {'3rd': int(mode != 'counter-absorb')}

    await refresh(db_session, session, combat, defender)
    enemy, = session.game_state['enemies']
    assert enemy['hp_current'] == 100 - damage and enemy['spell_slots']['1st'] == 0
    assert defender.hp_current == final_hp and defender.spell_slots['1st'] == paid_slots
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == [*expected_rebuke_dice, *next_dice] and initial['decision'].await_count == 1
    capture(label + '-facts', {'enemy_hp': enemy['hp_current'], 'defender_hp': defender.hp_current,
        'enemy_slots': enemy['spell_slots'], 'rebuke': effect, 'rolls': rolls})
