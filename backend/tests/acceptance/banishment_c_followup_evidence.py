"""Read-only cross-check of C's recorded browser flows (not a browser driver).

Run after the documented c2/c3 workflows; does not seed or alter game data.
The first checkpoint's separate verifier covers core/return/multiplayer.
"""
import json
import sqlite3
from pathlib import Path

OUTPUTS = Path(__file__).resolve().parents[4] / 'outputs'


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def run(tag):
    folder = OUTPUTS / ('banishment-c-' + tag)
    cases = {c['kind']: c for c in read(folder / 'manifest.json')['scenarios']}
    events = [json.loads(line) for line in (folder / 'server-events.jsonl').read_text(encoding='utf-8').splitlines()]
    db = sqlite3.connect(f"file:{(folder / 'acceptance.db').as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return folder, cases, events, db


def posts(events, case, suffix):
    return [e for e in events if e.get('method') == 'POST' and case['session_id'] in e['path'] and e['path'].endswith(suffix)]


def character(db, character_id):
    row = dict(db.execute('select * from characters where id=?', (character_id,)).fetchone())
    for key in ['spell_slots', 'class_resources']:
        row[key] = json.loads(row[key])
    return row


def world(db, case):
    return json.loads(db.execute('select game_state from sessions where id=?', (case['session_id'],)).fetchone()[0])


def combat(db, case):
    row = db.execute('select * from combat_states where session_id=?', (case['session_id'],)).fetchone()
    if row is None:
        return None
    result = dict(row)
    for key in ['entity_positions', 'turn_order', 'grid_data', 'turn_states']:
        result[key] = json.loads(result[key])
    return result


def main():
    p2, c2, e2, d2 = run('20261030-c2')
    p3, c3, e3, d3 = run('20261030-c3')
    report = {'player_paths_verified': [], 'complete_goal': False,
              'scope': 'Local browser + production handlers; mocked model intents/server test dice; C10 gates signed separately.'}

    case = c2['range']
    rolls = posts(e2, case, '/spell-roll')
    assert [e['status'] for e in rolls] == [400, 200]
    assert '可见' in (p2 / 'c1-los-rejected.txt').read_text(encoding='utf-8') or '看见' in rolls[0]['response']
    assert '60 尺' in (p2 / 'c1-out-of-range.txt').read_text(encoding='utf-8')
    for name in ['c1-invalid-no-cost.json', 'c8-before-handler-db.json']:
        before = read(p2 / name)
        assert before['slots']['4th'] == 3 and before['concentration'] is None
        assert not before['turn_state']['action_used']
    fault = next(e for e in e2 if e['kind'] == 'fault_before_handler')
    assert json.loads(fault['request']) == json.loads(rolls[1]['request'])
    hero = character(d2, case['hero_id'])
    assert hero['spell_slots']['4th'] == 2 and not hero['concentration']
    assert case['ally_id'] in combat(d2, case)['entity_positions']
    assert posts(e2, case, '/concentration/end')[-1]['status'] == 200
    report['player_paths_verified'] += ['C1 invalid range/LOS and single cost', 'C8 pre-handler fault/reload/same-body replay/next legal action']

    case = c2['expiry']
    assert len(posts(e2, case, '/end-turn')) == 10
    assert combat(d2, case) is None
    state = world(d2, case)
    states = {v['target_id']: v['status'] for v in state['_banishment_world'].values()}
    assert states == {'guard': 'returned', 'visitor': 'departed'}
    npc = state['gameplay']['world']['entities']['expiry/visitor']
    assert npc['state']['hp_current'] == 50 and not npc['state']['dead'] and not npc['state']['present']
    assert '已放逐离场' in (p2 / 'c5-departed-npc.txt').read_text(encoding='utf-8')
    report['player_paths_verified'] += ['C2 natural expiry/native return', 'C5 NPC knowledge/presence after combat']

    case = c2['fullgrid']
    ends = posts(e2, case, '/end')
    assert len(ends) == 2 and json.loads(ends[0]['request']) == json.loads(ends[1]['request'])
    assert json.loads(ends[0]['response'])['pending_return_placement']
    assert json.loads(ends[1]['response'])['combat_over']
    assert combat(d2, case) is None
    ally = character(d2, case['ally_id'])
    assert ally['hp_current'] == 108 and 'banishment' not in ally['class_resources']
    assert character(d2, case['hero_id'])['spell_slots']['4th'] == 1
    report['player_paths_verified'] += ['C4 full grid/reload/legal space release/original end request']
    report['fullgrid_precondition'] = 'Initial ally banishment seeded through production lifecycle; space release and both end attempts were browser operations.'

    case = c3['ai_parent']
    assert len([e for e in e3 if e['kind'] == 'ai_intent' and e.get('actor_name') == '突袭守卫']) == 1
    hero, ally = character(d3, case['hero_id']), character(d3, case['ally_id'])
    assert (hero['hp_current'], ally['hp_current'], ally['class_resources']['indomitable_remaining']) == (49, 102, 2)
    assert not combat(d3, case)['grid_data'].get('_banishment_return_command')
    assert not read(p3 / 'c6-fixed-completed.json')['manual_reload_used']
    assert '采用原结果' in (p3 / 'c6-auto-switched-hazard.txt').read_text(encoding='utf-8')
    report['player_paths_verified'] += ['C6 AI attack/saved parent/private choices/automatic actor switch/no duplicate attack']

    case = c3['party_departure']
    assert len(posts(e3, case, '/end-turn')) == 10
    mature = read(p3 / 'c5-party-matured.json')
    assert mature['round'] == 11
    for cast in mature['ledger']['casts'].values():
        assert all(t['status'] == 'departed' for t in cast['targets'].values())
    ally, hero = character(d3, case['ally_id']), character(d3, case['hero_id'])
    assert (ally['hp_current'], ally['class_resources']['indomitable_remaining']) == (101, 0)
    assert ally['session_id'] == case['session_id'] and ally['user_id'] == hero['user_id']
    assert ally['class_resources']['world_presence']['status'] == 'departed'
    rests = posts(e3, case, '/rest')
    assert len(rests) == 1 and rests[0]['status'] == 200
    rest = json.loads(rests[0]['response'])
    assert rest['elapsed_minutes'] == 480
    present = {case['hero_id'], case['watcher_id']}
    assert {c['character_id'] for c in rest['characters']} == present
    assert hero['spell_slots']['5th'] == 1
    intents = [e for e in e3 if e['kind'] == 'dm_intent' and e['session_id'] == case['session_id']]
    assert len(intents) == 2
    for intent in intents:
        context = json.loads(intent['game_state'])
        assert {c['id'] for c in context['characters']} == present
        assert case['ally_id'] in json.dumps(context['absent_party'])
    current = combat(d3, case)
    assert current['id'] != case['combat_id']
    assert {c['character_id'] for c in current['turn_order'] if not c.get('is_enemy')} == present
    assert case['ally_id'] not in current['entity_positions'] and 'visitor' not in current['entity_positions']
    npc = world(d3, case)['gameplay']['world']['entities']['party_departure/visitor']
    assert npc['state']['banishment_status'] == 'departed' and npc['state']['hp_current'] == 50
    report['party_after_rest'] = {'ally_hp': ally['hp_current'], 'ally_indomitable': 0, 'ownership_preserved': True,
        'rest_participant_ids': sorted(present), 'new_combat_id': current['id'], 'absent_context_preserved': True}
    report['player_paths_verified'] += ['C5 party ownership/exploration context/rest/new combat absence']
    public_casts = [e for e in posts(e3, case, '/spell-roll')
                    if json.loads(e['request'])['combat_id'] == current['id']]
    assert len(public_casts) == 1 and public_casts[0]['status'] == 200
    assert json.loads(public_casts[0]['request'])['target_ids'] == [case['watcher_id']]
    assert hero['spell_slots']['4th'] == 2 and not hero['concentration']
    assert case['watcher_id'] in current['entity_positions']
    catalog = (p3 / 'c10-public-catalog.txt').read_text(encoding='utf-8')
    assert '跨位面寻回' in catalog and '简化支持' in catalog and '目录尚未正式开放' not in catalog
    report['player_paths_verified'] += ['C10 default catalog description/cast/return without admission override']
    d2.close()
    d3.close()
    (p3 / 'followup-verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
