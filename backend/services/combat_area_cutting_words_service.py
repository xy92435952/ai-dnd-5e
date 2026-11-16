"""One area damage roll, offered to nearby Bards before anybody is injured."""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from services.combat_core_spell_service import field, resolve_target
from services.combat_turn_state_service import get_turn_state, save_turn_state


def public_area_cutting_words(sequence):
    """Publish original choice facts only; never reconstruct old names or costs."""
    rows = []
    for choice in (sequence.get('cutting_words') or {}).get('choices') or []:
        row = {'reactor_id': choice['actor_id'], 'reaction_type': choice['kind']}
        if 'actor_name' in choice:
            row['reactor_name'] = choice['actor_name']
        for key in ('die', 'roll', 'spent', 'uses_remaining', 'reaction_spent',
                    'damage_roll_before', 'damage_roll_after', 'damage_prevented'):
            if key in choice:
                row[key] = deepcopy(choice[key])
        rows.append(row)
    return rows


def cutting_words_eligibility(bard, caster, combat):
    """Return a current inability reason; neither allegiance nor victims matter."""
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_condition_immunity_service import is_condition_immune
    from services.combat_fear_service import can_see_fear_source
    from services.combat_reaction_service import get_cutting_words_die
    from services.dnd_rules import normalize_conditions
    if not bard or not caster or not get_cutting_words_die(bard):
        return '当前没有可用的切割之语。'
    if not can_take_reaction(bard) or get_turn_state(combat, bard.id).get('reaction_used'):
        return '当前不能使用反应。'
    positions = combat.entity_positions or {}
    origin, destination = positions.get(str(bard.id)), positions.get(str(field(caster, 'id')))
    if not origin or not destination or max(abs(origin['x'] - destination['x']), abs(origin['y'] - destination['y'])) > 12:
        return '原施法者不在60尺内。'
    if not can_see_fear_source(bard, caster, origin, destination, combat.grid_data or {}):
        return '当前看不见原施法者。'
    own = set(normalize_conditions(field(bard, 'conditions', []) or []))
    other = set(normalize_conditions(field(caster, 'conditions', []) or []))
    from services.combat_movement_cost_service import build_movement_path_cells
    grid = combat.grid_data or {}
    blocked = any(isinstance(grid.get(cell['cell']), dict) and grid[cell['cell']].get('blocks_sound')
        for cell in build_movement_path_cells(origin, destination))
    if own & {'silenced', 'gagged'} or other & {'deafened', 'silenced'} or blocked:
        return '原施法者当前无法听见这次切割之语。'
    if is_condition_immune(caster, 'charmed'):
        return '原施法者免疫魅惑，切割之语对其无效。'
    return None


async def project_area_shared_damage(db, session, combat, bard, prompt):
    from services.combat_reaction_service import get_cutting_words_die
    result = {key: deepcopy(value) for key, value in prompt.items() if key != 'area_shared_origin'}
    caster = await resolve_target(db, (session.game_state or {}).get('enemies', []), prompt['attacker_id'])
    reason = cutting_words_eligibility(bard, caster, combat)
    result.update(can_react=True, options=[])
    if reason:
        result['context'] = reason + ' 可放弃，按已保存的共享伤害骰继续。'
    else:
        die = get_cutting_words_die(bard)
        result['options'] = [{'type': 'cutting_words_damage', 'label': '切割之语', 'name': '切割之语',
            'inspiration_die': die, 'uses_remaining': (bard.class_resources or {}).get('bardic_inspiration_remaining', 0),
            'cost': '反应 + 1次吟游激励', 'effect': '降低原共享伤害骰；多位诗人的减值只取最大。'}]
    return result


async def advance_area_shared_damage(db, *, session, combat, caster, pending, cast_state, family=None):
    """Save a real source-roll reaction; no attack or injury is invented."""
    seq = pending['area_sequence']
    ready = cast_state['origin'].get('ready_action')
    if 'cutting_words' not in seq:
        candidates = []
        for actor_id in (combat.entity_positions or {}):
            if ready and str(actor_id) == str(field(caster, 'id')):
                continue  # This reaction belongs to releasing the held spell.
            bard = await db.get(Character, actor_id)
            if bard and str(bard.session_id) == str(session.id) and cutting_words_eligibility(bard, caster, combat) is None:
                candidates.append(str(bard.id))
        seq['cutting_words'] = {'candidates': candidates, 'index': 0, 'choices': []}
    choices = seq['cutting_words']
    if choices['index'] >= len(choices['candidates']):
        return None
    bard = await db.get(Character, choices['candidates'][choices['index']])
    if not bard or str(bard.session_id) != str(session.id):
        raise HTTPException(409, '原共享伤害反应角色已丢失，请刷新。')
    origin = {'family': family or ('area_ready' if ready else 'area'),
        'caster_id': str(field(caster, 'id')), 'event_id': seq['event_id'], 'choice_index': choices['index']}
    if ready:
        origin['movement_owner_id'] = str(ready.get('_movement_owner_id') or ready['target_id'])
    state = get_turn_state(combat, bard.id)
    existing = state.get('pending_attack_reaction')
    if existing and existing.get('area_shared_origin') != origin:
        raise HTTPException(409, '请先完成原反应选择。')
    amount = max(0, seq['shared_damage']['raw'] - seq['shared_damage'].get('reduction', 0))
    prompt = existing or {'trigger': 'area_shared_damage', 'resolution_stage': 'before_damage',
        'pending_reaction_id': str(uuid4()), 'combat_id': str(combat.id),
        'reactor_character_id': str(bard.id), 'reactor_name': bard.name,
        'attacker_id': origin['caster_id'], 'attacker_name': field(caster, 'name'),
        'spell_name': pending['spell_name'], 'damage_roll_before': amount,
        'context': f"{pending['spell_name']}的共享伤害骰为{amount}，尚未造成伤害。可用切割之语降低这一次共享骰；多位诗人的减值取最大。",
        'area_shared_origin': origin}
    if ready:
        prompt['movement_owner_id'] = origin['movement_owner_id']
    state['pending_attack_reaction'] = deepcopy(prompt)
    save_turn_state(combat, bard.id, state)
    return await project_area_shared_damage(db, session, combat, bard, prompt)


async def resolve_area_shared_damage(db, *, session, combat, character, req, user_id):
    from services.combat_death_save_service import turn_token
    from services.combat_ray_concentration_service import load_ray_frame, continue_ray_frame
    from services.combat_reaction_command_service import require_reaction_trigger
    from services.combat_reaction_service import spend_cutting_words_resource
    from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, commit_revisioned
    state = get_turn_state(combat, character.id)
    prompt, _ = require_reaction_trigger(combat, character.id, req, state)
    origin = prompt.get('area_shared_origin') or {}
    if origin.get('family') not in {'area', 'area_ai', 'area_ready', 'area_ready_ai'}:
        raise HTTPException(409, '原区域共享伤害窗口已变化，请刷新。')
    frame, context, pending = load_ray_frame(combat, origin)
    sequence = pending.get('area_sequence') or {}
    choices = sequence.get('cutting_words') or {}
    identity = context if origin['family'] == 'area_ai' else frame
    index = choices.get('index', -1)
    candidates = choices.get('candidates') or []
    if (req.pending_spell_id or req.reaction_type not in {'cutting_words_damage', 'decline'}
            or prompt.get('trigger') != 'area_shared_damage'
            or frame.get('turn_token') != turn_token(combat)
            or identity.get('pending_reaction_id') != req.pending_reaction_id
            or sequence.get('event_id') != origin.get('event_id') or sequence.get('phase') != 'defenses'
            or index != origin.get('choice_index') or not 0 <= index < len(candidates)
            or candidates[index] != str(character.id)):
        raise HTTPException(409, '原区域共享伤害窗口已变化，请刷新。')
    projected = await project_area_shared_damage(db, session, combat, character, prompt)
    if req.reaction_type != 'decline' and not projected['options']:
        raise HTTPException(409, '当前无法使用切割之语，可以放弃原选择。')
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        shared = sequence['shared_damage']
        before = max(0, shared['raw'] - shared.get('reduction', 0))
        effect = {'hit_blocked': False, 'area_shared_damage': True, 'damage_roll_before': before}
        words = None
        if req.reaction_type != 'decline':
            words = spend_cutting_words_resource(character, cutting_words_roll=None)
            effect['cutting_words'] = words
            state['reaction_used'] = True
        choice = {'actor_id': str(character.id), 'actor_name': character.name, 'kind': req.reaction_type,
            'pending_reaction_id': req.pending_reaction_id, 'roll': words['roll'] if words else 0,
            'spent': words is not None, 'reaction_spent': words is not None,
            **(deepcopy(words) if words else {})}
        choices['choices'].append(choice)
        shared['reduction'] = min(shared['raw'], max(row['roll'] for row in choices['choices']))
        after = max(0, shared['raw'] - shared['reduction'])
        effect.update(damage_roll_after=after, damage_prevented=before-after,
            original_damage=before, reduced_damage=after)
        choice.update(damage_roll_before=before, damage_roll_after=after, damage_prevented=before-after)
        choices['index'] += 1
        state.pop('pending_attack_reaction', None)
        save_turn_state(combat, character.id, state)
        if origin['family'] == 'area_ai':
            frame['hit_reaction'] = {'reactor_id': str(character.id), 'reaction_type': req.reaction_type,
                'reactor_name': character.name, 'pending_reaction_id': req.pending_reaction_id,
                'reaction_effect': deepcopy(effect)}
        response = await continue_ray_frame(db, session=session, combat=combat, character=character,
            req=req, origin=origin, frame=frame, context=context, pending=pending, effect=effect, user_id=user_id)
    await commit_revisioned(db, session, session_changed=bool(response.get('combat_over')), combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    event = CombatUpdate(**{key: deepcopy(value) for key, value in response.items()
        if key in CombatUpdate.model_fields and key != 'type'})
    event.actor_id = origin['caster_id']
    # The committed per-viewer combat snapshot also carries the next Bard's
    # prompt when this reactor's own response deliberately hides that prompt.
    await _broadcast_combat(session, combat, event, db=db)
    return response
