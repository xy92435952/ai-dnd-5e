import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import CombatLogEntry from '../CombatLogEntry'
import readyIgnitionLog from './fixtures/burning-hands-ready-ignition-log.json'

afterEach(cleanup)
it('renders saved ignition as an effect without inventing object damage or a saving throw', () => {
  const dice={type:'ready_action',action_type:'spell',spell_name:'灼热之手',dice:{object_results:[
    {id:'crate',name:'木箱',target_kind:'object',effect:'ignition',hp_before:18,hp_current:18,hp_max:18,burning:true,ignited:true},
    {id:'paper',name:'纸卷',target_kind:'object',effect:'ignition',hp_before:2,hp_current:2,hp_max:2,burning:true,ignited:false},
  ]}}
  render(<CombatLogEntry log={{role:'player',content:'灼热之手完成。',dice_result:JSON.parse(JSON.stringify(dice))}}/>)
  expect(screen.getByText('物体 木箱：已点燃；HP 18/18（未受物体伤害）')).toBeVisible()
  expect(screen.getByText('物体 纸卷：保持燃烧；HP 2/2（未受物体伤害）')).toBeVisible()
  expect(screen.getByLabelText('战报效果')).not.toHaveTextContent(/伤害 0|伤害 \?|豁免|AC|3d6/)
})

it('renders the actual persisted Ready pure ignition log as effects without aggregate zero damage or dice', () => {
  render(<CombatLogEntry log={readyIgnitionLog} />)
  expect(screen.getByText('物体 场景木箱：已点燃；HP 30/30（未受物体伤害）')).toBeVisible()
  expect(screen.queryByText('伤害 0')).not.toBeInTheDocument()
  expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
  expect(screen.getByLabelText('战报效果')).not.toHaveTextContent(/实际伤害|总计|d20|3d6/)
  expect(screen.getByText(readyIgnitionLog.content)).toBeVisible()
})

it('preserves real zero damage and dice when the result is not exclusively Burning Hands ignition', () => {
  const variants = [
    { spell_name: '火焰箭' },
    { attack: { d20: 1, total: 7, hit: false, target_ac: 15 } },
    { save_result: { ability: 'dex', total: 20, dc: 13, success: true } },
    { target_results: [{ target_id: 'creature', damage: 0, save: { success: true, total: 20, dc: 13 } }] },
    { dice: { ...readyIgnitionLog.dice_result.dice, target_results: [{ target_id: 'creature', damage: 0 }] } },
    { dice: { object_results: [{ name: '木箱', damage: 0, damage_type: 'fire', hp_current: 30, hp_max: 30 }] } },
    { total_damage: 4 },
    { type: 'ready_trigger', dice: null },
  ]
  const { rerender } = render(<CombatLogEntry log={readyIgnitionLog} />)
  for (const changes of variants) {
    rerender(<CombatLogEntry log={{ ...readyIgnitionLog, dice_result: { ...readyIgnitionLog.dice_result, ...changes } }} />)
    expect(screen.getByLabelText('战报骰子')).toHaveTextContent('伤害 0')
    expect(screen.queryByLabelText('战报效果')).not.toBeInTheDocument()
  }
})
