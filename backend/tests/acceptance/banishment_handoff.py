"""API portion of C7; run while the multiplayer return-hazard choice is pending.

The browser performs casting, fault recovery and both sides' decisions. This
script exercises the real controller endpoint and a stale former controller.
Credentials and identifiers come only from the isolated sandbox manifest.
"""
import json

import httpx
from banishment_sandbox import OUT

manifest = json.loads((OUT/'manifest.json').read_text(encoding='utf-8'))
case = next(row for row in manifest['scenarios'] if row['kind'] == 'multiplayer')
url = '/game/combat/'+case['session_id']
ally = case['ally_id']

with httpx.Client(base_url='http://127.0.0.1:8011', timeout=30, trust_env=False) as client:
    def headers(role):
        response = client.post('/auth/login', json={'username': manifest['login'][role], 'password': manifest['login']['password']})
        response.raise_for_status()
        return {'Authorization': 'Bearer '+response.json()['token']}

    guest, host = headers('guest'), headers('host')
    before = client.get(url, headers=guest).json()
    prompt = before['turn_states'][ally]['pending_indomitable']
    assert 'Hazard' in prompt.get('context', ''), 'Run only at the return-hazard checkpoint'
    hidden = client.get(url, headers=host).json()
    assert 'pending_indomitable' not in hidden['turn_states'].get(ally, {})
    changed = client.post(f"/game/sessions/{case['session_id']}/characters/{ally}/controller",
        headers=guest, json={'kind': 'ai', 'policy': 'assist'})
    changed.raise_for_status()
    stale = client.post(url+'/reaction', headers=guest, json={'character_id': ally,
        'target_id': ally, 'combat_id': case['combat_id'], 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']})
    assert stale.status_code == 403, stale.text
    current = client.get(url, headers=host).json()
    inherited = current['turn_states'][ally]['pending_indomitable']
    assert inherited['pending_reaction_id'] == prompt['pending_reaction_id']
    former = client.get(url, headers=guest).json()
    assert 'pending_indomitable' not in former['turn_states'].get(ally, {})
    result = {'case': 'C7', 'controller_route_status': changed.status_code,
        'handoff': 'guest human -> AI assist operated by current host',
        'pending_reaction_id': prompt['pending_reaction_id'], 'former_controller_status': stale.status_code,
        'prompt_identity_preserved': True, 'private_prompt_reassigned': True,
        'controller': changed.json(), 'guest_error': stale.json()}
    (OUT/'c7-controller-handoff.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: result[key] for key in ('controller_route_status', 'former_controller_status', 'prompt_identity_preserved')}))
