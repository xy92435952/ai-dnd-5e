"""Resume a released spell's saved initial save inside its movement transaction."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME, continue_ready_spell_choice
from services.combat_spell_save_phase_service import accept_spell_save_choice
from services.combat_turn_state_service import get_turn_state, save_turn_state


async def resume_ready_spell_save(db, *, session, combat, character, req, continuation, save, bardic_choice=False):
    origin = continuation['origin']
    caster_id = str(origin.get('caster_id') or '')
    state = get_turn_state(combat, caster_id)
    frame = deepcopy(state.get(FRAME) or {})
    context = frame.get('context') or {}
    ready = frame.get('ready_action') or {}
    owner_id = str(ready.get('_movement_owner_id') or character.id)
    parent = movement_frame(combat, owner_id, ready.get('_movement_depth', 0)) or {}
    entries = parent.get('ready_actions') or []
    resolution = ((context.get('pending') or {}).get('save_resolution') or {}) if frame.get('engine') == 'character' else context
    if (origin.get('source') != 'ready_spell' or not frame.get('initial_save')
            or req.pending_spell_id or continuation['target_id'] != str(character.id)
            or (req.target_id is not None and str(req.target_id) != str(character.id))
            or frame.get('target_id') != str(character.id)
            or frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or resolution.get('origin') != origin or resolution.get('phase') != continuation['phase']
            or parent.get('phase') != 'ready' or not entries
            or entries[-1].get('actor_id') != caster_id or entries[-1].get('target_id') != str(character.id)
            or not entries[-1].get('pending_save')):
        raise HTTPException(409, '准备法术豁免或所属移动已经改变，请刷新。')
    resolution['phase'] = accept_spell_save_choice(continuation, save)
    if bardic_choice:
        resolution['phase'].setdefault('bardic_choices', {})[str(character.id)] = True
    if frame['engine'] == 'character':
        context['pending']['save_resolution'] = resolution
        context['cast_state'] = deepcopy(resolution)
    state.pop(FRAME, None)
    save_turn_state(combat, caster_id, state)
    effect = {'initial_spell_save': True, 'save': deepcopy(save)}
    if req.reaction_type == 'bardic_spell_save' and save.get('bardic_inspiration'):
        effect['bardic_inspiration'] = deepcopy(save['bardic_inspiration'])
    response = await continue_ready_spell_choice(db, session=session, combat=combat, character=character,
        req=req, effect=effect, frame=frame,
        context=context, caster_id=caster_id)
    response['save'] = deepcopy(save)
    if save.get('indomitable'):
        response['dice_roll'] = {'faces': 20, 'result': save['indomitable'].get('rolled_result', save['d20']),
            'rolls': save['indomitable']['rolls'], 'count': len(save['indomitable']['rolls']),
            'label': '不屈：准备法术豁免'}
    # The owning move refreshes parent/child receipts and commits once.
    return response
