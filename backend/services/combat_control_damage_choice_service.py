"""Optional defender resources on a saved control-effect damage event."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from services.bardic_inspiration_service import (
    BARDIC_RESOURCE_KEY, BardicInspirationError, apply_bardic_inspiration_to_saving_throw,
    get_bardic_inspiration_die, spend_bardic_inspiration,
)
from services.character_control_service import is_ai_controlled
from services.combat_bardic_spell_save_reaction_service import PENDING_BARDIC_SPELL_SAVE_REACTION_KEY as BARDIC_KEY
from services.combat_control_damage_save_service import (
    capture_control_damage_save, finish_control_damage_save, roll_control_damage_save,
)
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.condition_save_source_service import condition_save_still_current
from services.dnd_rules import roll_dice
from services.indomitable_service import (
    PENDING_INDOMITABLE, build_indomitable_prompt, can_reroll_save, indomitable_remaining, reroll_failed_save,
)

KIND = 'control_damage_save'
KEYS = {'bardic': BARDIC_KEY, 'indomitable': PENDING_INDOMITABLE}
BARDIC_DICE = {'d6', 'd8', 'd10', 'd12'}


def capture_control_damage_choice(session, character, damage):
    if (session is None or damage <= 0 or is_ai_controlled(session, character)
            or not (indomitable_remaining(character) or get_bardic_inspiration_die(character) in BARDIC_DICE)):
        return None
    return capture_control_damage_save(character, damage)


def _bardic_prompt(character, combat, saved, die, context, continuation):
    identity = str(character.id)
    rolls = [saved['d20']]
    if saved.get('other_roll') is not None:
        rolls.append(saved['other_roll'])
    values = '、'.join(map(str, rolls))
    return {'pending_reaction_id': f'control-bardic:{uuid4().hex}', 'combat_id': str(combat.id),
        'trigger': 'spell_save', 'resolution_stage': 'before_save_effect', 'can_react': True,
        'reactor_character_id': identity, 'reactor_name': character.name, 'target_id': identity,
        'die': die, 'continuation': continuation,
        'context': f'{context}掷出 {values}，当前合计 {saved["total"]}。公布结果前要使用吟游激励吗？',
        'options': [{'type': 'bardic_spell_save', 'label': f'使用吟游激励{die}',
            'character_id': identity, 'target_id': identity, 'cost': '消耗已获得的激励骰，不消耗反应'}]}


async def advance_control_damage_choice(db, *, session, combat, character, checkpoint, origin):
    captured = checkpoint.get('control_save_pending')
    if not captured:
        return None
    phase = checkpoint.get('control_save_phase')
    if phase is None:
        rolled = await roll_control_damage_save(db, session, character, captured['damage'], combat=combat, captured=captured)
        if rolled is None:
            checkpoint.pop('control_save_pending')
            return None
        phase = checkpoint['control_save_phase'] = {'rolled': rolled}
    if waiting := phase.get('waiting'):
        prompt = get_turn_state(combat, character.id).get(KEYS[waiting['choice']]) or {}
        if prompt.get('pending_reaction_id') != waiting['id']:
            raise HTTPException(409, '原受伤豁免选择已改变，请刷新。')
        return prompt

    rolled = phase['rolled']
    save = rolled['save']
    choice = None
    if condition_save_still_current(character, rolled) and not is_ai_controlled(session, character):
        die = get_bardic_inspiration_die(character)
        if not phase.get('bardic_done') and not save.get('auto_fail') and die in BARDIC_DICE:
            choice = 'bardic'
        elif not phase.get('indomitable_done') and can_reroll_save(character, save):
            choice = 'indomitable'
    if choice:
        continuation = {**origin, 'kind': KIND, 'choice': choice, 'turn_token': turn_token(combat)}
        context = f'本次 {rolled["damage"]} 点伤害已结算。{rolled["label"]}的受伤豁免'
        if choice == 'bardic':
            prompt = _bardic_prompt(character, combat, save, die, context, continuation)
        else:
            prompt = build_indomitable_prompt(character, combat, save, context=context, continuation=continuation)
        prompt.update(damage_applied=True, applied_damage=rolled['damage'], ray_wait_kind='after_damage')
        waiting = {'id': prompt['pending_reaction_id'], 'choice': choice}
        if choice == 'bardic':
            waiting['inspiration'] = deepcopy((character.class_resources or {}).get(BARDIC_RESOURCE_KEY))
        phase['waiting'] = waiting
        state = get_turn_state(combat, character.id)
        state[KEYS[choice]] = prompt
        save_turn_state(combat, character.id, state)
        return prompt

    result = await finish_control_damage_save(db, session, character, rolled)
    checkpoint.pop('control_save_phase')
    checkpoint.pop('control_save_pending')
    if result:
        checkpoint['application']['target_state']['condition_damage_save'] = result
    return None


def accept_control_damage_choice(combat, character, req, checkpoint, prompt):
    phase = checkpoint.get('control_save_phase') or {}
    waiting = phase.get('waiting') or {}
    choice = (prompt.get('continuation') or {}).get('choice')
    required = 'bardic_spell_save' if choice == 'bardic' else 'indomitable'
    if (choice not in KEYS or waiting.get('id') != req.pending_reaction_id or waiting.get('choice') != choice
            or prompt.get('pending_reaction_id') != req.pending_reaction_id
            or req.reaction_type not in {required, 'decline'} or req.automatic_reaction
            or req.bardic_inspiration_roll is not None or (choice == 'bardic' and req.indomitable_die)):
        raise HTTPException(409, '请选择原受伤豁免的辅助能力或放弃。')
    rolled = phase['rolled']
    saved = rolled['save']
    if condition_save_still_current(character, rolled) and req.reaction_type != 'decline':
        if choice == 'bardic':
            if ((character.class_resources or {}).get(BARDIC_RESOURCE_KEY) != waiting.get('inspiration')
                    or get_bardic_inspiration_die(character) != prompt['die']):
                raise HTTPException(409, '原吟游激励骰已改变，可以放弃本次选择。')
            try:
                bonus = spend_bardic_inspiration(character, bardic_roll=roll_dice(f'1{prompt["die"]}')['total'],
                    context='saving_throw')
            except BardicInspirationError as exc:
                raise HTTPException(exc.status_code, exc.detail) from exc
            saved = apply_bardic_inspiration_to_saving_throw(saved, bardic_inspiration=bonus, dc=saved['dc'])
        else:
            saved = reroll_failed_save(character, saved, reroll_die=req.indomitable_die)
    rolled['save'] = saved
    phase[f'{choice}_done'] = True
    phase.pop('waiting')
    state = get_turn_state(combat, character.id)
    state.pop(KEYS[choice])
    save_turn_state(combat, character.id, state)
    return saved