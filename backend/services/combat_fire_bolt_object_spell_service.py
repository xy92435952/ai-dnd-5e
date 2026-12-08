"""Fire Bolt object consequences, separate from creature injury/reactions."""
from copy import deepcopy

from services.gameplay_domain import read_gameplay_state


def is_object_target(session, identity, combat=None):
    if combat is not None:
        from services.combat_prop_service import prop_by_id
        prop = prop_by_id(combat.grid_data, str(identity))
        if prop is not None and prop['kind'] == 'oil_barrel':
            return True
    entity = read_gameplay_state(session).world.entities.get(str(identity)) if session else None
    return bool(entity and entity.kind == 'object')


async def apply_object_spell(db, *, pending, session, combat, spell, **kwargs):
    from services.combat_object_service import apply_fire_bolt_object_damage
    from services.combat_single_spell_service import resolve_single_damage
    from services.combat_spell_application_service import SpellApplicationResult
    from services.combat_spell_resolution_service import resolve_spell_roll_amount
    checkpoint = pending.setdefault('fire_bolt_object_damage', {})
    if checkpoint.get('application'):
        return SpellApplicationResult(**deepcopy(checkpoint['application']))
    hit = kwargs.get('attack_hit') is True
    if 'raw_damage' not in checkpoint:
        amount, dice = (resolve_spell_roll_amount(spell_type='damage', spell_name=pending['spell_name'],
            spell_level=0, spell_mod=kwargs['spell_mod'], bonus_healing=False, damage_values=None,
            is_crit=kwargs.get('is_crit', False), resolve_damage=lambda *_args: resolve_single_damage(pending, spell),
            resolve_heal=lambda *_args: (0, {})) if hit else (0, {'total': 0}))
        checkpoint.update(raw_damage=amount, dice_detail=dice)
    plan = pending['fire_bolt_object_plan']
    snapshot = plan['target_snapshot']
    props = []
    if snapshot.get('interactive_prop'):
        from services.combat_prop_service import ignite_fire_props, prop_by_id
        prop = prop_by_id(combat.grid_data, snapshot['id'])
        if hit and checkpoint['raw_damage'] > 0 and prop and prop['state'] in {'intact', 'spilled'}:
            props = await ignite_fire_props(db, session, combat, [prop])
        amount = min(snapshot['hp_current'], checkpoint['raw_damage']) if props else 0
        state = {'id': snapshot['id'], 'name': snapshot['name'], 'target_kind': 'object',
            'hp_current': 0 if props else snapshot['hp_current'],
            'damage': amount, 'burning': bool(props), 'destroyed': bool(props)}
    else:
        state = apply_fire_bolt_object_damage(session, combat, plan,
            damage=checkpoint['raw_damage'], hit=hit, hit_id=str(pending['pending_spell_id']))
    state = {**state, 'target_id': state['id'], 'new_hp': state['hp_current']}
    dice = deepcopy(checkpoint['dice_detail'])
    dice.update(attack_roll=deepcopy(kwargs.get('attack_roll')), hit=hit,
        is_crit=bool(hit and kwargs.get('is_crit')))
    name = state.get('name') or state.get('target_name') or pending['fire_bolt_object_plan']['target_snapshot']['name']
    dice['mechanical_summary'] = (f"{name}：{'命中' if hit else '未命中'}，受到 {state.get('damage', 0)} 点火焰伤害。"
        + ('物体已点燃。' if state.get('burning') else ''))
    if props:
        dice['prop_results'] = props
    result = SpellApplicationResult(result_damage=state.get('damage', 0), dice_detail=dice,
        target_state=state, target_new_hp=state.get('new_hp'), enemies_changed=bool(props))
    from dataclasses import asdict
    checkpoint['application'] = asdict(result)
    return result
