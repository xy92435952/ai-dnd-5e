"""Opt-in paired combat AI probes on synthetic data only; no database writes."""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def cases():
    hero = dict(id='hero', name='冒险者', hp_current=20, hp_max=20, ac=16)
    foe = dict(id='foe', name='守卫', hp_current=18, hp_max=18, speed=30,
               ac=14, type='humanoid', tactical_role='defender',
               actions=[dict(name='Spear', type='melee_attack', damage_dice='1d6', attack_bonus=3)])
    base = dict(actor=foe, actor_is_enemy=True, all_characters=[hero], all_enemies=[foe],
                positions={'foe': {'x': 6, 'y': 4}, 'hero': {'x': 7, 'y': 4}})
    result = []
    def add(name, data, expected):
        result.append(dict(id=name, input=deepcopy(data), expected=expected))
    wounded = deepcopy(base)
    wounded['actor'].update(name='受伤的盗匪', hp_current=3, ai_behavior={'archetype': 'raider'})
    add('wounded_raider', wounded, 'disengage')
    undead = deepcopy(wounded)
    undead['actor'].update(name='骷髅', type='undead', ai_behavior={'archetype': 'mindless'})
    add('mindless_holds', undead, 'attack')
    cleric = dict(id='priest', name='牧师', char_class='Cleric', hp_current=18, hp_max=18,
                  speed=30, ac=16, cantrips=['Sacred Flame'], known_spells=['Healing Word'],
                  prepared_spells=['Healing Word'], spell_preparation_type='prepared',
                  spell_slots={'1st': 1})
    rescue = dict(actor=cleric, actor_is_enemy=False, all_enemies=[foe],
                  all_characters=[cleric, dict(hero, hp_current=0, life_state='dying', death_saves={})],
                  positions={'priest': {'x': 2, 'y': 4}, 'hero': {'x': 4, 'y': 4}, 'foe': {'x': 8, 'y': 4}})
    add('rescue_downed', rescue, 'heal_hero')
    exit_case = deepcopy(base)
    exit_case['all_characters'].append(dict(hero, id='runner', name='奔向出口的冒险者'))
    exit_case['positions']['runner'] = {'x': 6, 'y': 5}
    exit_case['battlefield'] = {'round': 2, 'objective': {'kind': 'reach_zone'},
                               'exit_cells': [{'x': 6, 'y': 6}], 'terrain': []}
    add('intercept_exit', exit_case, 'runner')
    return result


async def evaluate(output, revision=None):
    if revision:
        import subprocess
        import types
        import services
        for name in ('ai_combat_agent_prompts', 'ai_combat_agent_context', 'ai_combat_agent_parser', 'ai_combat_agent'):
            source = subprocess.check_output(['git', '-c', 'core.bare=false', 'show',
                f'{revision}:backend/services/{name}.py'], cwd=Path(__file__).resolve().parents[1], encoding='utf-8')
            module = types.ModuleType('services.'+name)
            sys.modules[module.__name__] = module
            setattr(services, name, module)
            exec(compile(source, f'{revision}/{name}.py', 'exec'), module.__dict__)
    from services import ai_combat_agent as agent
    from config import settings
    output.mkdir(parents=True, exist_ok=True)
    factory = agent.get_llm
    records = []
    for case in cases():
        capture = {}
        class Capture:
            async def ainvoke(self, messages):
                capture['messages'] = [dict(role=m.type, content=m.content) for m in messages]
                try:
                    response = await factory(temperature=0.6, max_tokens=300).ainvoke(messages)
                    capture['raw'] = response.content
                    return response
                except Exception as exc:
                    capture['error_type'] = type(exc).__name__
                    raise
        agent.get_llm = lambda **kwargs: Capture()
        started = time.monotonic()
        try:
            decision = await agent.get_ai_decision(**deepcopy(case['input']))
        finally:
            agent.get_llm = factory
        record = dict(case=case, decision=decision, elapsed_seconds=round(time.monotonic()-started, 3), **capture)
        (output / (case['id']+'.json')).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        summary = dict(id=case['id'], decision=decision, elapsed_seconds=record['elapsed_seconds'],
                       model_output_received='raw' in capture)
        records.append(summary)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        (output/'summary.json').write_text(json.dumps(dict(model=settings.llm_model,
            scope='isolated synthetic decisions; not a full encounter or latency benchmark', cases=records),
            ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--revision', help='Read the four decision modules from a local Git revision for the baseline')
    args = parser.parse_args()
    if not args.live:
        parser.error('--live is required')
    asyncio.run(evaluate(args.output.resolve(), args.revision))
