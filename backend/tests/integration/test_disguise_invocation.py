"""2014 Mask of Many Faces from a character choice to normal casting."""
from uuid import uuid4

import pytest

from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.eldritch_invocation_service import KEY, MASK_OF_MANY_FACES
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_illusions import command as ai_command, pick, setup
from tests.integration.test_combat_disguise import command, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_disguise import cast_command, submit
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt
from tests.integration.test_ready_illusions import declaration, end_turn, movement, waiting_choice
from tests.integration.test_ready_trigger_choice import choice


pytestmark = pytest.mark.integration


async def configure(db, caster, *, level=2, choices=(), learned=False):
    caster.char_class, caster.level = 'Warlock', level
    caster.subclass = None
    caster.ability_scores = {**caster.ability_scores, 'int': 6, 'cha': 18}
    caster.derived = calc_derived(caster.char_class, level, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = []
    caster.spell_slots = {'1st': 0, '2nd': 0}
    caster.class_resources = {
        **(caster.class_resources or {}),
        KEY: [*choices, *([MASK_OF_MANY_FACES] if learned else [])],
    }
    await db.commit()


def learn_body(session, caster):
    return {'invocation': MASK_OF_MANY_FACES, 'expected_level': caster.level,
        'expected_session_revision': int(session.session_revision or 0), 'request_id': str(uuid4())}


async def test_learn_and_repeat_exploration_with_zero_slots(client, db_session, two_observers):
    session, caster, visitor, owner, guest = two_observers
    await configure(db_session, caster, choices=['Agonizing Blast'])
    url = f'/characters/{caster.id}/eldritch-invocations'
    body = learn_body(session, caster)
    before = await observe(client, session, caster, owner)
    assert not before.get('disguise_slots')
    unknown = await client.post(endpoint(session), headers=owner,
        json=cast_command(before, caster, resource=MASK_OF_MANY_FACES))
    assert unknown.status_code == 400
    assert (await client.post(url, headers=guest, json=body)).status_code == 403
    learned = await send(client, url, owner, body)
    assert learned.json()['choices_remaining'] == 0 and learned.json()['mask_of_many_faces']
    assert (await send(client, url, owner, body)).content == learned.content
    await db_session.refresh(session)
    assert (await client.post(url, headers=owner, json=learn_body(session,caster))).status_code == 409
    for turn in range(1, 3):
        view = await observe(client, session, caster, owner)
        assert view['disguise_slots'] == [
            {'level': 1, 'resource': MASK_OF_MANY_FACES, 'remaining': None}]
        normal = cast_command(view, caster, resource='slot')
        upcast = cast_command(view, caster, resource=MASK_OF_MANY_FACES, spell_level=2)
        for invalid in (normal, upcast):
            assert (await client.post(endpoint(session), headers=owner, json=invalid)).status_code == 400
        body = cast_command(view, caster, resource=MASK_OF_MANY_FACES)
        completed = await submit(client, session, owner, body)
        assert completed.json()['world_tick'] == turn
        assert (await submit(client, session, owner, body)).content == completed.content
    await db_session.refresh(caster)
    await db_session.refresh(session)
    effect = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert effect.spell_level == 1 and effect.spell_save_dc == 14
    assert not caster.known_spells and caster.spell_slots == {'1st': 0, '2nd': 0}
    assert caster.class_resources[KEY] == ['Agonizing Blast', MASK_OF_MANY_FACES]
    assert (await observe(client, session, visitor, guest))['visible_appearances']


@pytest.mark.parametrize('char_class, level, choices, status', [
    ('Wizard', 2, [], 400),
    ('Warlock', 1, [], 409),
    ('Warlock', 2, ['Agonizing Blast', 'Devil\'s Sight'], 409),
    ('Warlock', 5, ['Agonizing Blast', 'Devil\'s Sight'], 200),
])
async def test_real_class_and_available_choices_required(
        client, db_session, two_observers, char_class, level, choices, status):
    session, caster, _, owner, _ = two_observers
    await configure(db_session, caster, level=level, choices=choices)
    caster.char_class = char_class
    await db_session.commit()
    body = {**learn_body(session, caster), 'expected_level': max(2, level)}
    response = await client.post(f'/characters/{caster.id}/eldritch-invocations', headers=owner, json=body)
    assert response.status_code == status, response.text
    await db_session.refresh(caster)
    assert caster.class_resources[KEY] == [*choices, *([MASK_OF_MANY_FACES] if status == 200 else [])]


@pytest.mark.parametrize('entry', ['direct', 'confirm', 'ready', 'ai', 'ai_ready'])
async def test_zero_slot_battle_uses_the_original_grant(client, db_session, two_observers, monkeypatch, entry):
    session, caster, visitor, owner, guest = two_observers
    await configure(db_session, caster, learned=True)
    if entry.startswith('ai'):
        combat = await setup(client, db_session, two_observers)
        # The existing automated fixture installs the normal learned-slot route.
        await configure(db_session, caster, learned=True)
        model, seen = pick(monkeypatch, '一身旅行斗篷', tag='万面大师 · 随意施法',
            action='ready_spell' if entry == 'ai_ready' else 'spell')
    else:
        combat = await open_battle(client, db_session, two_observers)
    url = f'/game/combat/{session.id}'
    if entry.startswith('ai'):
        body = ai_command(combat)
        response = await send(client, url+'/ai-turn', owner, body)
        assert (await send(client, url+'/ai-turn', owner, body)).content == response.content
        assert model.ainvoke.await_count == 1 and len(seen) == 1
    elif entry == 'ready':
        body = declaration(caster, combat, visitor.id, 'disguise', resource=MASK_OF_MANY_FACES)
        response = await send(client, url+'/ready-action', owner, body)
        assert (await send(client, url+'/ready-action', owner, body)).content == response.content
        await db_session.refresh(combat)
        await end_turn(client, url, owner, combat)
    else:
        body = command(caster, combat, resource=MASK_OF_MANY_FACES)
        if entry == 'direct':
            response = await send(client, url+'/spell', owner, body)
            assert (await send(client, url+'/spell', owner, body)).content == response.content
        else:
            from tests.integration.test_instant_counterspell import start
            result, suffix, original = await start(client, (session, caster, combat, owner, body), direct=False)
            replay = await send(client, url+suffix, owner, original)
            assert replay.json() == result
    for obj in (caster, combat, session):
        await db_session.refresh(obj)
    if entry in {'ready', 'ai_ready'}:
        assert not read_gameplay_state(session).adjudication.disguises
        assert get_turn_state(combat, caster.id)['ready_action']['ready_illusion_cast']['dc'] == 14
        assert caster.concentration.startswith('准备法术:')
        await send(client, url+'/move', guest, movement(combat, visitor, 3))
        if entry == 'ready':
            ready = await waiting_choice(client, url, owner, caster)
            await send(client, url+'/reaction', owner, choice(caster, combat, ready, 'ready_spell'))
        for obj in (caster, combat, session):
            await db_session.refresh(obj)
        assert caster.concentration is None and get_turn_state(combat, caster.id)['reaction_used']
    assert get_turn_state(combat, caster.id)['action_used']
    assert caster.spell_slots == {'1st': 0, '2nd': 0}
    effect = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert effect.spell_level == 1 and effect.spell_save_dc == 14


async def test_at_will_disguise_keeps_components_and_can_be_countered(
        client, db_session, two_observers):
    session, caster, reactor, owner, guest = two_observers
    await configure(db_session, caster, learned=True)
    reactor.char_class, reactor.level = 'Wizard', 5
    reactor.derived = calc_derived(reactor.char_class, reactor.level, reactor.ability_scores)
    reactor.known_spells = reactor.prepared_spells = ['Counterspell']
    reactor.spell_slots = {'3rd': 1}
    caster.conditions = ['silenced']
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    body = cast_command(view, caster, resource=MASK_OF_MANY_FACES)
    assert (await client.post(endpoint(session), headers=owner, json=body)).status_code == 400
    await db_session.refresh(caster)
    caster.conditions = []
    await db_session.commit()

    combat = await open_battle(client, db_session, two_observers)
    url = f'/game/combat/{session.id}'
    body = command(caster, combat, resource=MASK_OF_MANY_FACES)
    waiting = await send(client, url+'/spell', owner, body)
    assert waiting.json()['action'] == 'reaction_prompt'
    saved = await prompt(client, session, reactor, guest)
    assert saved['spell_level'] == 1
    reaction = counter_choice(reactor, combat, saved, 'counterspell', spell_slot_level=3)
    await send(client, url+'/reaction', guest, reaction)
    await db_session.refresh(caster)
    await db_session.refresh(reactor)
    await db_session.refresh(session)
    assert caster.spell_slots == {'1st': 0, '2nd': 0} and reactor.spell_slots == {'3rd': 0}
    assert not read_gameplay_state(session).adjudication.disguises
