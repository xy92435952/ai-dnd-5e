"""Restore a named NPC's innate uses from its authored long-rest milestones."""
from schemas.gameplay import LONG_REST_BENEFIT_INTERVAL_MINUTES, LONG_REST_MINUTES, NpcLongRestPlan
from services.banishment_world_service import AWAY, present_in_scene
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.monster_spellcasting_service import restore_npc_spell_grant_uses


def _rest_site(state, npc_id, fighting):
    npc = state.world.entities.get(npc_id)
    if npc is None or npc.kind != 'npc' or npc_id in fighting:
        return None
    location = state.world.entities.get(npc.location_id)
    if location is None or location.kind != 'location':
        return None
    facts = npc.state
    if (facts.get('present') is False or facts.get('departed') is True or facts.get('banishment_status') in AWAY
            or facts.get('dead') is True or facts.get('life_state') == 'dead'):
        return None
    hp = facts.get('hp_current', facts.get('hp', npc.statistics.hp_current if npc.statistics else None))
    if type(hp) is not int or hp < 1:
        return None
    conditions = state.world.rest_conditions
    local = state.world.location_rest_conditions.get(location.id)
    if not conditions.rest_allowed or not conditions.can_sleep or (local and (not local.rest_allowed or not local.can_sleep)):
        return None
    return (location.id, str(facts.get('current_plane') or 'material'))


def _fighting_npcs(session):
    if not session.combat_active:
        return set()
    return {str(identity) for actor in (session.game_state or {}).get('enemies') or []
        if (identity := actor.get('source_monster_id') or actor.get('entity_id')) and present_in_scene(actor, session)}


def _interrupts(event, location_id):
    return event.interrupts_rest and (not event.rest_location_ids or location_id in event.rest_location_ids)


def interrupt_npc_long_rests(session, state, *, event=None):
    plans = state.adjudication.npc_long_rests
    if not plans:
        return False
    fighting = _fighting_npcs(session)
    cancelled = [identity for identity, plan in plans.items()
        if _rest_site(state, identity, fighting) != (plan.location_id, plan.plane)
        or (event is not None and _interrupts(event, plan.location_id))]
    for identity in cancelled:
        del plans[identity]
    return bool(cancelled)


def interrupt_npc_rests_on_combat_entry(session):
    state = read_gameplay_state(session)
    if interrupt_npc_long_rests(session, state):
        write_gameplay_state(session, state)


def settle_npc_long_rest_events(session, state, events, minute):
    milestones = [event for event in events if event.npc_long_rest is not None]
    if not milestones:
        return
    plans = state.adjudication.npc_long_rests
    last_finished = state.adjudication.npc_last_long_rest_finished
    fighting = _fighting_npcs(session)
    # Finish after the full minute's world effects. A new plan can start at
    # a previous plan's finish, regardless of the corresponding event IDs.
    for event in milestones:
        rest = event.npc_long_rest
        plan = plans.get(rest.npc_id)
        if rest.phase != 'finish' or plan is None or rest.start_event_id != plan.event_id:
            continue
        del plans[rest.npc_id]
        previous = last_finished.get(rest.npc_id)
        if (minute - plan.started_at_minute >= LONG_REST_MINUTES
                and (previous is None or minute - previous >= LONG_REST_BENEFIT_INTERVAL_MINUTES)):
            last_finished[rest.npc_id] = minute
            restore_npc_spell_grant_uses(session, state, rest.npc_id)
    for event in milestones:
        rest = event.npc_long_rest
        if rest.phase != 'start' or rest.npc_id in plans:
            continue
        site = _rest_site(state, rest.npc_id, fighting)
        if site and not any(_interrupts(other, site[0]) for other in events):
            plans[rest.npc_id] = NpcLongRestPlan(
                event_id=event.id, started_at_minute=minute, location_id=site[0], plane=site[1])
