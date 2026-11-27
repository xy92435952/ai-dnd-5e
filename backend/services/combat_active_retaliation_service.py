"""Resolve one fixed Armor of Agathys retaliation without repeating the weapon hit."""
from copy import deepcopy
from contextlib import nullcontext
from types import SimpleNamespace

from fastapi import HTTPException
from models import Character, GameLog
from services.combat_active_aftermath_service import FRAME, refresh_aftermath, public_state
from services.combat_action_rules_service import can_take_reaction
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import require_reaction_trigger
from services.combat_reaction_prompt_service import build_reaction_prompt
from services.combat_temporary_hp_service import apply_armor_of_agathys_retaliation_to_character, build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import atomic_combat_batch, commit_revisioned, COMBAT_BATCH_KEY


async def resolve_active_retaliation(db, *, session, combat, character, req):
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    state = get_turn_state(combat, character.id)
    incoming, defender_id = require_reaction_trigger(combat, character.id, req, state)
    owner_id = incoming.get('active_aftermath_owner_id')
    frame = deepcopy(get_turn_state(combat, owner_id).get(FRAME) or {})
    pending = frame.get('pending') or {}
    if (owner_id != str(character.id) or frame.get('combat_id') != str(combat.id)
            or frame.get('turn_token') != turn_token(combat)
            or incoming.get('pending_attack_id') != pending.get('pending_attack_id')
            or str(defender_id) != str(pending.get('target_id')) or req.pending_spell_id
            or incoming.get('damage_source') != 'armor_of_agathys'
            or incoming.get('resolution_stage') != 'before_damage'
            or req.reaction_type not in {'absorb_elements', 'decline'}):
        raise HTTPException(409, '原攻击的反伤选择已经变化，请刷新。')
    defender = await db.get(Character, defender_id)
    if not defender or str(defender.session_id) != str(session.id):
        raise HTTPException(409, '反伤来源已不属于当前战役，请刷新。')
    record = combat_receipt(session, f'damage:{pending["pending_attack_id"]}')
    if not record or record.response is None:
        raise HTTPException(409, '原伤害回执不存在，请刷新。')
    root = deepcopy(record.response)
    _, _, available = build_reaction_prompt(character, state, character.id, defender.name,
        defender_id, incoming['incoming_damage'], SimpleNamespace(attack_roll=incoming['events'][0]),
        combat=combat, session=session)
    if req.reaction_type != 'decline' and (not can_take_reaction(character) or not available or not any(
            option['type'] == req.reaction_type and option.get('metamagic') == getattr(req, 'metamagic', None)
            for option in available['options'])):
        raise HTTPException(409, '当前无法吸收本次反伤，可放弃后继续结算。')
    if req.reaction_type == 'absorb_elements':
        from services.defense_counterspell_service import stage
        from services.combat_reaction_command_service import reaction_command_payload
        from services.metamagic_service import tune_spell
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            tune_spell(character, {})
            response, event = await stage(db, session, combat, character, req, incoming,
                reaction_command_payload(req))
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
        await _broadcast_combat(session, combat, event, db=db)
        return response
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        state.pop('pending_attack_reaction', None)
        save_turn_state(combat, character.id, state)
        response = await settle_fixed_retaliation(db, session=session, combat=combat, character=character,
            defender=defender, req=req, incoming=incoming, frame=frame, root=root, effect={})
    effect, narration = response['reaction_effect'], response['narration']
    retaliation = effect['retaliation']
    await commit_revisioned(db, session, session_changed=bool(root.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, None if root.get('combat_over') else combat,
        CombatUpdate(action='reaction', actor_id=str(character.id), actor_name=character.name,
            target_id=str(character.id), target_state=response['target_state'], actor_state=response['actor_state'],
            reaction_type=req.reaction_type, reaction_effect=effect, narration=narration,
            reaction_prompt=response['reaction_prompt'], pending_save=response['pending_save'],
            pending_concentration=response['pending_concentration'], pending_retaliation=response['pending_retaliation'],
            pending_after_damage=response['pending_after_damage'],
            concentration_check=retaliation['concentration_check'], dice_result=response['dice_result'],
            combat_over=root.get('combat_over', False), outcome=root.get('outcome')), db=db)
    return response


async def settle_fixed_retaliation(db, *, session, combat, character, defender, req, incoming, frame, root, effect):
    """Resume the captured cold damage only; never repeat the settled weapon hit."""
    pending = frame['pending']
    retaliation = await apply_armor_of_agathys_retaliation_to_character(db, defender=defender,
        attacker_character_id=character.id, retaliation_damage=incoming['events'][0]['damage'],
        session=session, combat=combat, defer_defense=False,
        concentration_continuation={'source': 'active_attack', 'owner_id': str(character.id),
            'pending_attack_id': pending['pending_attack_id'], 'damage_source_id': str(defender.id)})
    root['target_state'] = {**root['target_state'], **build_character_target_state(defender), 'retaliation': retaliation}
    root['actor_state'] = build_character_target_state(character)
    effect['retaliation'] = deepcopy(retaliation)
    narration = f'{character.name}' + ('使用吸收元素，' if effect.get('resistance_condition') else '未获得本次吸收减免，') + f'承受{retaliation["damage"]}点冷冻反伤。'
    response = {'action': 'reaction', 'actor_id': str(character.id), 'actor_name': character.name,
        'combat_id': str(combat.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'attack_roll_resumed': True,
        'narration': narration, 'reaction_effect': effect, 'target_id': str(character.id),
        'target_state': retaliation['target_state'], 'actor_state': retaliation['target_state'],
        'concentration_check': retaliation['concentration_check'],
        'class_resources': dict(character.class_resources or {}), 'remaining_slots': dict(character.spell_slots or {}),
        'turn_state': public_state(combat, character.id),
        'dice_result': {'type': 'retaliation', 'reaction_type': req.reaction_type, **effect}}
    response = await refresh_aftermath(db, session=session, combat=combat, character=character, req=req,
        source=character, target=defender, frame=frame, root=root, response=response)
    db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration,
        dice_result=response['dice_result']))
    return response
