import { describe, expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import CombatHudIntentSummary from '../CombatHudIntentSummary'
import CombatHud from '../CombatHud'

describe('CombatHudIntentSummary', () => {
  it('renders the controlled actor Shocking Grasp restriction without spending its reaction', () => {
    const caster = { id: 'caster', name: 'Caster', hp_current: 100, hp_max: 100 }
    const ward = { id: 'ward', name: 'Shield knight', hp_current: 94, hp_max: 100,
      conditions: ['shocking_grasp'], condition_durations: { shocking_grasp: {
        spell_name: 'Shocking Grasp', clock: 'caster_turn',
        expires_on: 'target_turn_start', prevents_reactions: true } } }
    const turnState = Object.freeze({ reaction_used: false, movement_max: 6, movement_used: 0 })
    const props = { session: { player: caster, companions: [ward] }, controlledCharacter: ward,
      entities: { caster, ward }, selectedTarget: 'ward', turnState, skillBar: [], logs: [] }
    const view = render(<CombatHud {...props} />)
    const reaction = within(screen.getByRole('list', { name: '本回合资源' }))
      .getByRole('listitem', { name: '反应 受限' })
    expect(reaction).toHaveAttribute('title', '反应尚未消耗；电爪禁反应：不能使用反应，直到自身下一回合开始。')
    expect(reaction).not.toHaveClass('spent')
    expect(turnState.reaction_used).toBe(false)

    view.rerender(<CombatHud {...props} controlledCharacter={caster} />)
    expect(screen.getByRole('listitem', { name: '反应 可用' })).toBeInTheDocument()
    view.rerender(<CombatHud {...props} controlledCharacter={{ ...ward, condition_durations: {} }} />)
    expect(screen.getByRole('listitem', { name: '反应 可用' })).toBeInTheDocument()
    view.rerender(<CombatHud {...props} controlledCharacter={{ ...ward, condition_durations: {
      shocking_grasp: { prevents_reactions: false, expires_on: 'target_turn_start' } } }} />)
    expect(screen.getByRole('listitem', { name: '反应 可用' })).toBeInTheDocument()
    view.rerender(<CombatHud {...props} controlledCharacter={{ ...ward, condition_durations: {
      shocking_grasp: { prevents_reactions: true, expires_on: 'world_time', remaining_seconds: 6 } } }} />)
    expect(screen.getByRole('listitem', { name: '反应 受限' })).toHaveAttribute('title',
      '反应尚未消耗；电爪禁反应：不能使用反应，剩余 6 秒游戏时间，时间推进后解除。')
    view.rerender(<CombatHud {...props} turnState={{ ...turnState, reaction_used: true }} />)
    expect(screen.getByRole('listitem', { name: '反应 已用' })).toHaveClass('spent')
    view.rerender(<CombatHud {...props} controlledCharacter={{ ...ward, conditions: [], condition_durations: {} }} />)
    expect(screen.getByRole('listitem', { name: '反应 可用' })).toBeInTheDocument()
  })

  it('explains the saved two-handed mode and current automatic weapon-die reroll', () => {
    render(<CombatHudIntentSummary prediction={{ weapon_name: '长剑', weapon_grip: 'two_handed',
      great_weapon_fighting: true, damage_dice: '1d10+3', damage_min: 4, damage_max: 13 }} />)
    expect(screen.getByLabelText('当前武器伤害预览')).toHaveTextContent('双手攻击')
    expect(screen.getByLabelText('当前武器伤害预览')).toHaveTextContent('巨武器战斗：武器伤害骰1或2可逐骰选择重掷一次')
  })
  it('identifies the Dueling bonus already included in server damage prediction', () => {
    render(<CombatHudIntentSummary prediction={{ weapon_name: '长剑', damage_dice: '1d8+5', damage_min: 6, damage_max: 13,
      damage_type: '切割', dueling_bonus: 2 }} />)
    expect(screen.getByLabelText('当前武器伤害预览')).toHaveTextContent('已含决斗 +2：单手持一件近战武器')
    expect(screen.getByLabelText('当前武器伤害预览')).toHaveTextContent('1d8+5 · 基础伤害 6–13')
  })
  it('keeps selected weapon damage visible before committing an attack', () => {
    render(<CombatHudIntentSummary prediction={{ weapon_name: '轻弩', damage_dice: '1d8+2', damage_min: 3, damage_max: 10, damage_type: '穿刺' }} />)
    expect(screen.getByLabelText('当前武器伤害预览')).toHaveTextContent('轻弩1d8+2 · 基础伤害 3–10 穿刺')
    expect(screen.getByLabelText('当前武器伤害预览')).toHaveTextContent('抗性与反应以实际结算为准')
  })
  it('summarizes the player turn and prompts for a needed target', () => {
    render(
      <CombatHudIntentSummary
        turnState={{
          action_used: false,
          bonus_action_used: true,
          reaction_used: false,
          movement_used: 2,
          movement_max: 6,
        }}
        skillBar={[{ k: 'atk', label: '攻击', kind: 'attack', available: true }]}
        isPlayerTurn
      />,
    )

    const summary = screen.getByRole('region', { name: '战斗意图摘要' })
    expect(summary).toHaveClass('combat-intent-summary')
    expect(within(summary).getByRole('status')).toHaveTextContent('选择目标')
    expect(summary).toHaveTextContent('攻击或法术需要目标')

    const economy = within(summary).getByRole('list', { name: '本回合资源' })
    expect(within(economy).getByRole('listitem', { name: '动作 可用' })).toHaveClass('ready')
    expect(within(economy).getByRole('listitem', { name: '附赠 已用' })).toHaveClass('spent')
    expect(within(economy).queryByText('2/6')).not.toBeInTheDocument()
    expect(within(economy).getByRole('listitem', { name: '移动 4/6' })).toHaveClass('ready')
    expect(within(economy).getByRole('listitem', { name: '反应 可用' })).toHaveClass('ready')

    const target = within(summary).getByLabelText('当前战斗目标')
    expect(target).toHaveClass('empty')
    expect(target).toHaveTextContent('未选择')
    expect(target).toHaveTextContent('先点选战场单位')
  })

  it('keeps selected target, weapon mode, hit chance, and rule chips in one scan area', () => {
    render(
      <CombatHudIntentSummary
        turnState={{
          action_used: false,
          bonus_action_used: false,
          reaction_used: false,
          movement_used: 0,
          movement_max: 6,
        }}
        skillBar={[{ k: 'atk', label: '攻击', kind: 'attack', available: true }]}
        selectedTarget="enemy-1"
        entities={{
          'enemy-1': {
            id: 'enemy-1',
            name: 'Guard Behind Pillar',
            is_enemy: true,
            hp_current: 18,
            hp_max: 24,
            ac: 14,
            conditions: ['restrained'],
            condition_durations: { restrained: 1 },
          },
        }}
        prediction={{
          hit_rate: 0.55,
          disadvantage: true,
          target_ac: 14,
          effective_target_ac: 19,
          cover_bonus: 5,
          cover_detail: { bonus: 5, raw_bonus: 5 },
        }}
        isPlayerTurn
        isRanged
        selectedWeaponName="Longbow"
      />,
    )

    const summary = screen.getByRole('region', { name: '战斗意图摘要' })
    expect(within(summary).getByRole('status')).toHaveTextContent('目标锁定')
    expect(summary).toHaveTextContent('远程 / Longbow')
    expect(summary).toHaveTextContent('Guard Behind Pillar')
    expect(summary).toHaveTextContent('敌方 / HP 18/24 / AC 14 / 命中 55%')

    const rules = within(summary).getByRole('list', { name: '目标规则摘要' })
    expect(rules).toHaveClass('combat-intent-rules')
    expect(within(rules).getAllByRole('listitem').length).toBeGreaterThan(0)
  })

  it('prioritizes sync-blocked guidance over normal action prompts', () => {
    render(
      <CombatHudIntentSummary
        turnState={{ action_used: false, movement_used: 0, movement_max: 6 }}
        skillBar={[{ k: 'atk', label: '攻击', kind: 'attack', available: true }]}
        isPlayerTurn
        syncBlocked
      />,
    )

    const summary = screen.getByRole('region', { name: '战斗意图摘要' })
    expect(within(summary).getByRole('status')).toHaveTextContent('同步暂停')
    expect(summary).toHaveTextContent('等待房间状态恢复')
    expect(summary).not.toHaveTextContent('选择目标')
  })

  it('does not treat the generic spell picker as a selected-target requirement', () => {
    render(
      <CombatHudIntentSummary
        turnState={{ action_used: false, movement_used: 0, movement_max: 6 }}
        skillBar={[{ k: 'spell', label: '法术', kind: 'spell', available: true }]}
        isPlayerTurn
      />,
    )

    const summary = screen.getByRole('region', { name: '战斗意图摘要' })
    expect(within(summary).getByRole('status')).toHaveTextContent('可行动')
    expect(summary).not.toHaveTextContent('攻击或法术需要目标')
    expect(summary).toHaveTextContent('可直接执行非目标动作')
  })
})
