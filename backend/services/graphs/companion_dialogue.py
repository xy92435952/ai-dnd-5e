"""Validate companion dialogue in the main response, before any state commits."""
import json
import re

from services.graphs.dm_agent_companions import _collect_ai_companions


def dialogue_context(state: dict) -> dict:
    companions = _collect_ai_companions(state.get('game_state'))
    try:
        game = json.loads(state.get('game_state') or '{}')
    except (ValueError, TypeError):
        game = {}
    # Split parties currently track human membership only. Without an explicit
    # AI assignment we cannot establish presence, so never speak across groups.
    mp = game.get('multiplayer_context') or {} if isinstance(game, dict) else {}
    if len(mp.get('party_groups') or []) > 1 or state.get('combat_active'):
        companions = []
    action = state.get('player_action') or ''
    addressed = []
    if state.get('action_source', 'human_input') in ('human_input', 'ai_generated_choice'):
        for companion in companions:
            name = re.escape(companion['name'])
            if re.search(rf'(?:询问|问问|问|告诉)\s*{name}(?![A-Za-z])|(?:对|向|和|与)\s*{name}\s*(?:说|问|解释|讲|交谈|聊天|讨论|商量|谈)|(?:^|[，,。！？!?\s]){name}\s*[，,:：]', action, re.I):
                addressed.append(companion['name'])
    return {'available': companions, 'addressed': addressed}


def validate_dialogue(data: dict, state: dict) -> str:
    context = dialogue_context(state)
    names = {c['name'] for c in context['available']}
    # Wait for a required check or combat interruption before inviting a reply.
    interrupted = (data.get('needs_check') or {}).get('required') or (data.get('state_delta') or {}).get('combat_trigger')
    if interrupted:
        data['companion_reactions'] = ''
        return ''
    raw = data.get('companion_reactions') or ''
    if not isinstance(raw, str) or len(raw) > 2000:
        return 'Invalid companion dialogue'
    speakers = set()
    lines = []
    for line in raw.strip().splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r'(?:\[([^\]\n]+)\]|([^:\[\]：\n]+))\s*[:：]\s*(\S.*)', line.strip())
        name = (match[1] or match[2]).strip() if match else None
        if not match or name not in names or name in speakers:
            return 'Invalid companion speaker'
        speakers.add(name)
        lines.append(f'[{name}]: {match[3]}')
    if set(context['addressed']) - speakers:
        return 'An addressed companion did not answer'
    data['companion_reactions'] = '\n'.join(lines)
    return ''
