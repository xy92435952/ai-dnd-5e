"""Cold-read and replay a completed TCP scenario, never seed or reset a save.

Stop its server, run snapshot in a new process, restart the same server and run
verify. This is transport/storage evidence; it does not claim browser coverage.
"""
import asyncio
import json
import sys

from banishment_world_joint import OUT, BASE, Peer, mechanics, save


def read(name):
    return json.loads((OUT / name).read_text(encoding='utf-8'))


async def snapshot():
    from database import engine
    assert read('result.json')['passed']
    state = await mechanics()
    assert state == read('final-mechanics.json')
    save('cold-disk.json', state)
    await engine.dispose()
    print('Separate-process cold read matches final mechanics.')


async def verify():
    import httpx
    from database import engine
    case, manifest = read('joint-case.json'), read('manifest.json')
    assert case['scenario'] in {'active-private-ready', 'active-legacy-ready', 'active-frame-ready', 'active-elevated-ready'}
    before = read('cold-disk.json')
    assert before == read('final-mechanics.json')
    calls = read('http-evidence.json')
    commands = []
    for suffix in ('/ready-action', '/concentration/end', '/reaction', '/banishment-return-site'):
        command = next(c for c in reversed(calls) if c['method'] == 'POST'
            and c['status'] == 200 and c['path'].endswith(suffix))
        commands.append(command)
    headers, peers, replays = {}, {}, []
    try:
        async with httpx.AsyncClient(base_url=BASE, timeout=40, trust_env=False) as client:
            for role in ('host', 'guest'):
                login = await client.post('/auth/login', json={'username': manifest['login'][role],
                    'password': manifest['login']['password']})
                login.raise_for_status()
                token = login.json()['token']
                headers[role] = {'Authorization': 'Bearer '+token}
                peers[role] = Peer(role, case['session_id'], token)
                await peers[role].connect()
            assert await mechanics() == before
            for command in commands:
                for attempt in range(2):
                    response = await client.post(command['path'], json=command['body'], headers=headers[command['role']])
                    assert response.status_code == 200, (command['path'], response.status_code, response.text)
                    assert await mechanics() == before
                    replays.append({'path': command['path'], 'role': command['role'], 'body': command['body'],
                        'attempt': attempt, 'status': response.status_code, 'response': response.json()})
            # Host transfer persists: the original host cannot replay site repair.
            site = commands[-1]
            denied = await client.post(site['path'], json=site['body'], headers=headers['host'])
            assert site['role'] == 'guest' and denied.status_code == 403
            assert await mechanics() == before
            for peer in peers.values():
                start = len(peer.events)
                await peer.ws.send(json.dumps({'type': 'ping'}))
                await peer.wait('pong', start=start)
            final = await mechanics()
            assert final == before
            save('cold-final-mechanics.json', final)
            save('cold-result.json', {'passed': True, 'mechanics_unchanged': True,
                'replays': replays, 'former_host_replay_status': denied.status_code,
                'ws_event_counts': {role: len(peer.events) for role, peer in peers.items()},
                'limits': 'Fresh-process DB read, server restart and TCP/WS recovery; no browser UI.'})
            print('8 original replays, former-host 403 and both WebSockets verified after restart.')
    finally:
        for peer in peers.values(): await peer.close()
        for role, peer in peers.items(): save('cold-'+role+'-ws.json', peer.events)
        await engine.dispose()


if __name__ == '__main__':
    if sys.argv[1] == 'snapshot': asyncio.run(snapshot())
    elif sys.argv[1] == 'verify': asyncio.run(verify())
    else: raise SystemExit('snapshot | verify')
