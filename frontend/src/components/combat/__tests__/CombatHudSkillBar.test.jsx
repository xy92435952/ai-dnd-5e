import { describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import CombatHudSkillBar from '../CombatHudSkillBar'

const attack = { k: 'atk', label: '攻击', glyph: 'A', cost: '动作', key: '1', kind: 'attack', available: true }
function setup(overrides = {}) {
  const props = { skillBar: [attack], session: { player: { derived: {} } }, entities: { e: { id: 'e', name: '守卫', is_enemy: true } }, selectedTarget: 'e', turnState: { action_used: false }, onSkillClick: vi.fn(), isPlayerTurn: true, ...overrides }
  return { props, ...render(<CombatHudSkillBar {...props} />) }
}
const selectAttack = () => fireEvent.click(screen.getByRole('button', { name: /^攻击：/ }))

describe('CombatHudSkillBar decision flow', () => {
  it('lets the player choose either shove result before spending an attack', async () => {
    const shove = { k: 'shove', label: '推撞', kind: 'attack', available: true }
    const { props } = setup({ skillBar: [shove] })
    const choose = () => fireEvent.click(screen.getByRole('button', { name: /^推撞：/ }))
    choose()
    fireEvent.change(screen.getByRole('combobox', { name: '推撞方式' }), { target: { value: 'push' } })
    expect(screen.getByRole('combobox', { name: '推撞方式' })).toHaveValue('push')
    expect(props.onSkillClick).not.toHaveBeenCalled()
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '继续：推撞' })))
    expect(props.onSkillClick).toHaveBeenNthCalledWith(1, { ...shove, shove_type: 'push' })
    choose()
    expect(screen.getByRole('combobox', { name: '推撞方式' })).toHaveValue('prone')
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '继续：推撞' })))
    expect(props.onSkillClick).toHaveBeenNthCalledWith(2, { ...shove, shove_type: 'prone' })
  })
  it('opens the spellbook without a target after the action is spent, but still blocks during sync', async () => {
    const spellbook = { k: 'spell', label: '法术书', kind: 'spell', cost: '选择法术', available: true, requires_target: false }
    const { props, rerender } = setup({ skillBar: [spellbook], selectedTarget: null, turnState: { action_used: true } })
    fireEvent.click(screen.getByRole('button', { name: /^法术书：/ }))
    expect(screen.getByRole('region', { name: '行动预览' })).toHaveTextContent('选定法术后按学习来源显示')
    expect(screen.getByRole('region', { name: '行动预览' })).not.toHaveTextContent('法术 DC')
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '继续：法术书' })))
    expect(props.onSkillClick).toHaveBeenCalledExactlyOnceWith(spellbook)
    rerender(<CombatHudSkillBar {...props} syncBlocked />)
    fireEvent.click(screen.getByRole('button', { name: /^法术书：/ }))
    expect(screen.getByRole('button', { name: '继续：法术书' })).toBeDisabled()
  })

  it('selects a specific bonded weapon even when the names match', async () => {
    const skill = { k: 'weapon_recall', label: '召回绑定武器', kind: 'bonus', available: true,
      weapon_choices: [{ value: 'first', label: 'Dagger' }, { value: 'second', label: 'Dagger' }] }
    const { props } = setup({ skillBar: [skill] })
    fireEvent.click(screen.getByRole('button', { name: /^召回绑定武器：/ }))
    fireEvent.change(screen.getByRole('combobox', { name: '召回哪把武器' }), { target: { value: 'second' } })
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '继续：召回绑定武器' })))
    expect(props.onSkillClick).toHaveBeenCalledWith({ ...skill, weapon_id: 'second' })
  })
  it('selects a visible teleport point without spending an action until confirmed', async () => {
    const skill = { k: 'arcane_charge', label: '奥能冲锋', kind: 'free', available: true, requires_destination: true }
    const { props, rerender } = setup({ skillBar: [skill], character: { id: 'hero' },
      turnState: { action_used: true, bonus_action_used: true, action_surge_used_this_turn: true },
      combat: { entity_positions: { hero: { x: 5, y: 5 }, e: { x: 6, y: 5 } }, grid_data: {} } })
    fireEvent.click(screen.getByRole('button', { name: /^奥能冲锋：/ }))
    expect(screen.getByRole('button', { name: '继续：奥能冲锋' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '单位 6,5 · 5 尺' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '空格 5,6 · 5 尺' }))
    expect(props.onSkillClick).not.toHaveBeenCalled()
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '继续：奥能冲锋' })))
    expect(props.onSkillClick).toHaveBeenCalledWith({ ...skill, destination: '5_6' })
    rerender(<CombatHudSkillBar {...props} turnState={{ ...props.turnState, arcane_charge_used: true }} />)
    fireEvent.click(screen.getByRole('button', { name: /^奥能冲锋：/ }))
    expect(screen.getByRole('button', { name: '继续：奥能冲锋' })).toBeDisabled()
  })
  it('warns about an Arcane Charge drop and sends the selected grid key', async () => {
    const skill = { k: 'arcane_charge', label: '奥能冲锋', kind: 'free', available: true, requires_destination: true }
    const { props } = setup({ skillBar: [skill], character: { id: 'hero' },
      turnState: { action_surge_used_this_turn: true },
      combat: { entity_positions: { hero: { x: 5, y: 5, z: 20 } },
        grid_data: { '8_5': { terrain: 'drop', label: 'Broken ledge' } } } })
    fireEvent.click(screen.getByRole('button', { name: /^奥能冲锋：/ }))
    const drop = screen.getByRole('button', { name: '落差 8,5 · 15 尺' })
    expect(drop).toHaveTextContent('↓')
    fireEvent.click(drop)
    expect(screen.getByRole('status')).toHaveTextContent('落点有落差，可能触发坠落')
    expect(props.onSkillClick).not.toHaveBeenCalled()
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '继续：奥能冲锋' })))
    expect(props.onSkillClick).toHaveBeenCalledExactlyOnceWith({ ...skill, destination: '8_5' })
  })

  it('inspects and selects a supported beast before confirming', async () => {
    const shape={k:'wild_shape',label:'野性变身',kind:'action',available:true,cost:'动作',form_choices:[
      {value:'Wolf',label:'狼',detail:'HP 11'}, {value:'Bear',label:'棕熊',detail:'HP 34'}]}
    const {props}=setup({skillBar:[shape]})
    fireEvent.click(screen.getByRole('button',{name:/^野性变身：/}))
    fireEvent.change(screen.getByRole('combobox',{name:'野兽形态'}),{target:{value:'Bear'}})
    expect(props.onSkillClick).not.toHaveBeenCalled()
    await act(async()=>fireEvent.click(screen.getByRole('button',{name:'继续：野性变身'})))
    expect(props.onSkillClick).toHaveBeenCalledWith({...shape,form_name:'Bear'})
  })

  it('shows names and explains an action before spending anything', async () => {
    const { props } = setup()
    expect(screen.getByText('攻击')).toBeInTheDocument()
    selectAttack()
    expect(props.onSkillClick).not.toHaveBeenCalled()
    const preview = screen.getByRole('region', { name: '行动预览' })
    expect(preview).toHaveTextContent('守卫（敌方）')
    expect(preview).toHaveTextContent('动作')
    await act(async () => fireEvent.click(within(preview).getByRole('button', { name: '继续：攻击' })))
    expect(props.onSkillClick).toHaveBeenCalledExactlyOnceWith(attack)
  })

  it('allows reading blocked skills and enables confirmation after selecting a target', async () => {
    const { props, rerender } = setup({ selectedTarget: null })
    selectAttack()
    expect(screen.getByRole('button', { name: '继续：攻击' })).toBeDisabled()
    expect(screen.getByRole('region', { name: '行动预览' })).toHaveTextContent('需要先选择目标')
    rerender(<CombatHudSkillBar {...props} selectedTarget="e" />)
    expect(screen.getByRole('button', { name: '继续：攻击' })).toBeEnabled()
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '继续：攻击' })))
    expect(props.onSkillClick).toHaveBeenCalledOnce()
  })

  it('revalidates resources and synchronization after preview selection', () => {
    const { props, rerender } = setup()
    selectAttack()
    rerender(<CombatHudSkillBar {...props} turnState={{ action_used: true }} />)
    expect(screen.getByRole('button', { name: '继续：攻击' })).toBeDisabled()
    rerender(<CombatHudSkillBar {...props} syncBlocked />)
    fireEvent.click(screen.getByRole('button', { name: '继续：攻击' }))
    expect(props.onSkillClick).not.toHaveBeenCalled()
  })

  it('supports keyboard inspection and cancellation without execution', () => {
    const { props } = setup()
    fireEvent.keyDown(screen.getByRole('button', { name: /^攻击：/ }), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: '取消选择' }))
    expect(screen.queryByRole('button', { name: '继续：攻击' })).not.toBeInTheDocument()
    expect(props.onSkillClick).not.toHaveBeenCalled()
  })

  it('uses the latest target and prediction instead of a stale preview', () => {
    const { props, rerender } = setup()
    selectAttack()
    rerender(<CombatHudSkillBar {...props} entities={{ f: { id: 'f', name: '弓手', is_enemy: true } }} selectedTarget="f" prediction={{ hit_rate: .7, disadvantage: true, modifiers: ['劣势'] }} />)
    expect(screen.getByRole('region', { name: '行动预览' })).toHaveTextContent('弓手')
    expect(screen.getByLabelText('当前攻击预览')).toHaveTextContent('命中 70%')
    expect(screen.getByLabelText('当前攻击预览')).toHaveTextContent('劣势')
  })

  it('offers scoped number-key inspection without submitting a command', () => {
    const { props } = setup()
    fireEvent.keyDown(screen.getByRole('button', { name: /^攻击：/ }), { key: '1' })
    expect(screen.getByRole('button', { name: '继续：攻击' })).toBeEnabled()
    expect(props.onSkillClick).not.toHaveBeenCalled()
  })

  it('explains the next target selection step for Help and spell panels', () => {
    const help = { k: 'help', label: '协助', kind: 'action', available: true }
    const { props, rerender } = setup({ skillBar: [help] })
    fireEvent.click(screen.getByRole('button', { name: /^协助：/ }))
    expect(screen.getByRole('region', { name: '行动预览' })).toHaveTextContent('在战场点击要协助的友方')
    const spell = { k: 'spell', label: '施法', kind: 'spell', available: true }
    rerender(<CombatHudSkillBar {...props} skillBar={[spell]} />)
    fireEvent.click(screen.getByRole('button', { name: /^施法：/ }))
    expect(screen.getByRole('region', { name: '行动预览' })).toHaveTextContent('在施法面板确认法术')
    expect(props.onSkillClick).not.toHaveBeenCalled()
  })

  it('does not submit twice while the first confirmation is outstanding', async () => {
    let finish
    const pending = new Promise(resolve => { finish = resolve })
    const { props } = setup({ onSkillClick: vi.fn(() => pending) })
    selectAttack()
    fireEvent.click(screen.getByRole('button', { name: '继续：攻击' }))
    fireEvent.click(screen.getByRole('button', { name: '继续：攻击' }))
    expect(props.onSkillClick).toHaveBeenCalledOnce()
    await act(async () => { finish(); await pending })
  })
})
