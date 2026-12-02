"""Let a defender choose Bardic Inspiration after an initial spell save roll."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from services.bardic_inspiration_service import (
    BARDIC_RESOURCE_KEY, get_bardic_inspiration_die, spend_bardic_inspiration,
    apply_bardic_inspiration_to_saving_throw,
    BardicInspirationError,
)
from services.character_control_service import is_ai_controlled
from services.combat_bardic_spell_save_reaction_service import PENDING_BARDIC_SPELL_SAVE_REACTION_KEY as KEY
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state


def offer_spell_bardic_save(session, combat, character, spell_name, origin, phase, saved):
    identity = str(character.id)
    die = get_bardic_inspiration_die(character)
    if (not die or is_ai_controlled(session, character) or saved.get('auto_fail')
            or identity in phase.get('bardic_choices', {})):
        return None
    phase['pending_target'] = identity
    continuation = {'kind': 'spell_save', 'choice': 'bardic', 'turn_token': turn_token(combat),
        **({'movement_owner_id': str(origin['ready_action'].get('_movement_owner_id') or identity)}
            if origin.get('source') == 'ready_spell' else {}),
        'origin': deepcopy(origin), 'target_id': identity, 'phase': deepcopy(phase),
        'inspiration': deepcopy((character.class_resources or {}).get(BARDIC_RESOURCE_KEY))}
    # The player sees the roll, but not the DC or success before deciding.
    prompt = {'pending_reaction_id': f'ready-bardic:{uuid4()}', 'combat_id': str(combat.id),
        'trigger': 'spell_save', 'resolution_stage': 'before_save_effect', 'can_react': True,
        'reactor_character_id': identity, 'reactor_name': character.name, 'target_id': identity,
        'die': die, 'continuation': continuation,
        'context': f'{spell_name}豁免：d20={saved["d20"]}，当前合计{saved["total"]}。判定结果前，是否使用吟游激励{die}？',
        'options': [{'type': 'bardic_spell_save', 'label': f'使用吟游激励{die}',
            'character_id': identity, 'target_id': identity, 'cost': '消耗已获得的激励骰，不消耗反应'}]}
    state = get_turn_state(combat, identity)
    state[KEY] = prompt
    save_turn_state(combat, identity, state)
    return prompt


async def resolve_spell_bardic_save(db, *, session, combat, character, req, user_id=None):
    state = get_turn_state(combat, character.id)
    prompt = state.get(KEY) or {}
    continuation = prompt.get('continuation') or {}
    if (prompt.get('pending_reaction_id') != req.pending_reaction_id or req.combat_id != str(combat.id)
            or continuation.get('turn_token') != turn_token(combat) or continuation.get('choice') != 'bardic'
            or continuation.get('target_id') != str(character.id)
            or req.reaction_type not in {'bardic_spell_save', 'decline'}):
        raise HTTPException(409, '法术豁免的激励选择已经改变，请刷新。')
    origin = continuation['origin']
    if origin.get('source') in {'ai_spell', 'spell_confirm'} and not origin.get('single_rider'):
        if (req.target_id not in {None, str(character.id)} or req.pending_spell_id is not None
                or req.bardic_inspiration_roll is not None or req.indomitable_die or req.automatic_reaction):
            raise HTTPException(409, '请选择原法术豁免的吟游激励或放弃。')
    if origin.get('single_rider'):
        from services.combat_single_spell_service import require_single_rider
        require_single_rider(combat, character, req, continuation)
    saved = deepcopy(continuation['phase']['results'][str(character.id)])
    if req.reaction_type == 'bardic_spell_save':
        active = (character.class_resources or {}).get(BARDIC_RESOURCE_KEY)
        if (get_bardic_inspiration_die(character) != prompt['die']
                or ('inspiration' in continuation and active != continuation['inspiration'])):
            raise HTTPException(409, '当前激励骰已改变，可以放弃本次选择。')
        from services.dnd_rules import roll_dice
        try:
            bonus = spend_bardic_inspiration(character, bardic_roll=roll_dice(f'1{prompt["die"]}')["total"],
                context='saving_throw')
        except BardicInspirationError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        saved = apply_bardic_inspiration_to_saving_throw(saved, bardic_inspiration=bonus, dc=saved['dc'])
    state.pop(KEY, None)
    save_turn_state(combat, character.id, state)
    if origin.get('single_rider'):
        from services.combat_single_spell_service import resume_single_rider
        return await resume_single_rider(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=saved, bardic_choice=True, user_id=user_id)
    if origin.get('source') == 'ready_spell':
        from services.combat_ready_spell_save_service import resume_ready_spell_save
        return await resume_ready_spell_save(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=saved, bardic_choice=True)
    if origin.get('source') == 'ai_spell':
        from services.combat_ai_spell_save_decision_service import resume_ai_spell_save
        response = await resume_ai_spell_save(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=saved, user_id=user_id)
    else:
        from services.combat_spell_save_decision_service import resume_confirmed_spell_save
        response = await resume_confirmed_spell_save(db, session=session, combat=combat, character=character,
            req=req, continuation=continuation, save=saved)
    from api.combat._shared import _project_combat_event_for_user
    return await _project_combat_event_for_user(db, session, user_id, response)
