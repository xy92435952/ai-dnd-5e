import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import CombatStage from '../CombatStage'

vi.mock('../../Sprite', () => ({
  default: () => <div data-testid="sprite" />,
}))

describe('CombatStage', () => {
  it('keeps the selected target while hiding its floating card during movement and restoring it afterward', () => {
    const hero = { id: 'hero', name: 'Hero', hp_current: 20, hp_max: 20, is_enemy: false }
    const onMoveTo = vi.fn()
    const props = { viewWidth: 2, viewHeight: 1, cam: { x0: 5, y0: 5 },
      walls: new Set(), hazards: new Set(), objectives: new Set(), threatCells: new Set(),
      aoeCells: { center: null, ring: new Set() }, tacticalContext: { hasContext: false },
      entities: { hero }, entityPositions: { hero: { x: 5, y: 5 } },
      selectedTarget: 'hero', selectedTargetEntity: hero, playerId: 'hero', currentTurnCharacterId: 'hero',
      turnState: { movement_used: 1, movement_max: 6 }, floats: [], onMoveTo }
    const { container, rerender } = render(<CombatStage {...props} moveMode={false} />)
    expect(screen.getByLabelText('当前目标 Hero')).toBeInTheDocument()
    rerender(<CombatStage {...props} moveMode />)
    expect(container.querySelector('.target-card-wrap')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '定位目标', exact: true })).toBeEnabled()
    expect(container.querySelector('[data-entity-id="hero"] .token-target-corners')).toBeInTheDocument()
    fireEvent.click(container.querySelector('[data-grid-key="6_5"]'))
    expect(screen.getByRole('button', { name: '确认移动' })).toBeEnabled()
    expect(onMoveTo).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    expect(onMoveTo).toHaveBeenCalledExactlyOnceWith(6, 5)
    rerender(<CombatStage {...props} moveMode={false} />)
    expect(screen.getByLabelText('当前目标 Hero')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '确认移动' })).not.toBeInTheDocument()
  })

  it('keeps a spectator battlefield mounted after handing away the only controlled character', () => {
    const props = { viewWidth: 2, viewHeight: 1, cam: { x0: 5, y0: 5 },
      walls: new Set(), hazards: new Set(), objectives: new Set(), threatCells: new Set(),
      aoeCells: { center: null, ring: new Set() }, tacticalContext: { hasContext: false },
      entities: { hero: { id: 'hero', name: 'Hero', hp_current: 20 } },
      entityPositions: { hero: { x: 5, y: 5 } }, currentTurnCharacterId: 'hero',
      turnState: {}, floats: [], moveMode: false }
    const { rerender } = render(<CombatStage {...props} playerId="hero" />)
    expect(screen.getByRole('button', { name: '定位我的角色' })).toBeEnabled()
    rerender(<CombatStage {...props} playerId={undefined} />)
    expect(screen.getByRole('button', { name: '定位我的角色' })).toBeDisabled()
    expect(screen.getByRole('group', { name: '战场视野' })).toBeInTheDocument()
    rerender(<CombatStage {...props} playerId={null} />)
    expect(screen.getByRole('group', { name: '战场视野' })).toBeInTheDocument()
    rerender(<CombatStage {...props} playerId="hero" />)
    expect(screen.getByRole('button', { name: '定位我的角色' })).toBeEnabled()
  })

  it('restores the in-flight notice from a combat snapshot and clears it after landing', () => {
    const props = { viewWidth: 2, viewHeight: 1, cam: { x0: 5, y0: 5 },
      walls: new Set(), hazards: new Set(), objectives: new Set(), threatCells: new Set(),
      aoeCells: { center: null, ring: new Set() }, tacticalContext: { hasContext: false },
      entities: { hero: { id: 'hero', name: 'Hero', hp_current: 20 } },
      entityPositions: { hero: { x: 6, y: 5 } }, playerId: 'hero', currentTurnCharacterId: 'hero', floats: [] }
    const { rerender } = render(<CombatStage {...props} turnState={{ jump_in_flight: { distance_feet: 15 } }} />)
    expect(screen.getByText(/跳远途中暂停：已跃过 15 尺/)).toBeInTheDocument()
    rerender(<CombatStage {...props} turnState={{ movement_used: 6 }} />)
    expect(screen.queryByText(/跳远途中暂停/)).not.toBeInTheDocument()
  })
  it('previews and submits a running jump with its explicit approach and movement budget', () => {
    const onMoveTo = vi.fn()
    const { container } = render(<CombatStage viewWidth={8} viewHeight={2} cam={{ x0: 0, y0: 0 }}
      walls={new Set()} hazards={new Set()} objectives={new Set()} threatCells={new Set()}
      aoeCells={{ center: null, ring: new Set() }} tacticalContext={{ hasContext: false }}
      entities={{ hero: { id: 'hero', name: 'Hero', hp_current: 20, is_enemy: false,
        derived: { jump: { standing_long_jump_feet: 9, running_long_jump_feet: 22 } } } }}
      entityPositions={{ hero: { x: 1, y: 1 } }} playerId="hero" currentTurnCharacterId="hero"
      turnState={{ movement_used: 0, movement_max: 6 }} floats={[]} moveMode onMoveTo={onMoveTo} />)
    fireEvent.change(screen.getByRole('combobox', { name: '移动方式' }), { target: { value: 'running' } })
    fireEvent.click(container.querySelector('[data-grid-key="7_1"]'))
    expect(screen.getByText('路线预览 · 6 格移动力')).toBeInTheDocument()
    expect(screen.getByText(/先助跑10尺，再跳远20尺/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    expect(onMoveTo).toHaveBeenCalledWith(7, 1, { jumpMode: 'running' })
    fireEvent.change(screen.getByRole('combobox', { name: '移动方式' }), { target: { value: 'standing' } })
    expect(screen.queryByRole('button', { name: '确认移动' })).not.toBeInTheDocument()
    fireEvent.click(container.querySelector('[data-grid-key="3_1"]'))
    expect(container.querySelector('[data-grid-key="3_1"]')).toHaveAttribute('aria-disabled', 'true')
    expect(onMoveTo).toHaveBeenCalledTimes(1)
  })
  it('passes evasive footwork only for the selected next movement', () => {
    const onMoveTo = vi.fn()
    const { container } = render(<CombatStage viewWidth={2} viewHeight={1} cam={{ x0: 5, y0: 5 }}
      walls={new Set()} hazards={new Set()} objectives={new Set()} threatCells={new Set()}
      aoeCells={{ center: null, ring: new Set() }} tacticalContext={{ hasContext: false }}
      entities={{ hero: { id: 'hero', name: 'Hero', hp_current: 20, is_enemy: false } }}
      entityPositions={{ hero: { x: 5, y: 5 } }} playerId="hero" currentTurnCharacterId="hero"
      turnState={{ movement_used: 0, movement_max: 6 }} floats={[]} moveMode evasiveAvailable onMoveTo={onMoveTo} />)
    const toggle = screen.getByRole('checkbox', { name: /下次移动使用闪避步法/ })
    fireEvent.click(toggle)
    fireEvent.click(container.querySelector('[data-grid-key="6_5"]'))
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    expect(onMoveTo).toHaveBeenCalledWith(6, 5, { evasiveFootwork: true })
    expect(toggle).not.toBeChecked()
  })
  it('derives and displays the selected target cover path from prediction metadata', () => {
    const { container } = render(
      <CombatStage
        viewWidth={4}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set(['2_0'])}
        hazards={new Set()}
        objectives={new Set()}
        terrainDetails={{
          '2_0': { terrain: 'cover', label: 'Low barricade', coverLevel: 'half' },
        }}
        tacticalContext={{ hasContext: false }}
        entityPositions={{ enemy: { x: 3, y: 0 } }}
        entities={{
          enemy: {
            id: 'enemy',
            name: 'Guard',
            is_enemy: true,
            hp_current: 18,
            hp_max: 18,
            ac: 14,
          },
        }}
        selectedTarget="enemy"
        selectedTargetEntity={{
          id: 'enemy',
          name: 'Guard',
          is_enemy: true,
          hp_current: 18,
          hp_max: 18,
          ac: 14,
        }}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode={false}
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        aoeLockedCenter={null}
        playerId="player"
        prediction={{
          hit_rate: 0.55,
          target_ac: 14,
          effective_target_ac: 16,
          cover_bonus: 2,
          cover_detail: {
            bonus: 2,
            raw_bonus: 2,
            cells: [{ cell: '2_0', terrain: 'cover', weight: 1 }],
          },
        }}
        canInspectTarget={false}
        inspectBusy={false}
        floats={[]}
        combatOver={false}
        onSelectTarget={vi.fn()}
        onInspectTarget={vi.fn()}
        onHelpTarget={vi.fn()}
        onMoveTo={vi.fn()}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const coverPathCell = container.querySelector('[data-grid-key="2_0"]')
    const stageWash = container.querySelector('.combat-stage-wash')
    expect(stageWash).toBeInTheDocument()
    expect(stageWash).not.toHaveAttribute('style')
    expect(coverPathCell).toHaveClass('cover-path')
    expect(coverPathCell).toHaveAttribute(
      'title',
      '掩体: Low barricade阻挡，无法选择或移动 · 掩护路径 cover：半掩护 +2 AC',
    )

    const legend = screen.getByLabelText('战场图例')
    expect(legend).toHaveTextContent('半掩护 +2 AC 路径')
    expect(within(legend).getByTitle('掩护使本次攻击的 AC 从 14 提升到 16。路径经过 2_0 cover。')).toBeInTheDocument()

    const targetRules = screen.getByLabelText('攻击规则标签 Guard')
    expect(targetRules).toHaveTextContent('半掩护 +2 AC')
    expect(targetRules).toHaveTextContent('有效 AC 16')
  })

  it('derives speed-zero movement blocking from the player entity', () => {
    const onMoveTo = vi.fn()
    const { container } = render(
      <CombatStage
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 4, y0: 7 }}
        walls={new Set()}
        hazards={new Set()}
        objectives={new Set()}
        terrainDetails={{}}
        tacticalContext={{ hasContext: false }}
        entityPositions={{}}
        entities={{
          player: {
            id: 'player',
            name: 'Hero',
            is_enemy: false,
            hp_current: 12,
            conditions: ['grappled'],
            condition_durations: { grappled: 1 },
          },
        }}
        selectedTarget={null}
        selectedTargetEntity={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        aoeLockedCenter={null}
        playerId="player"
        prediction={null}
        canInspectTarget={false}
        inspectBusy={false}
        floats={[]}
        combatOver={false}
        onSelectTarget={vi.fn()}
        onInspectTarget={vi.fn()}
        onHelpTarget={vi.fn()}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const cell = container.querySelector('[data-grid-key="4_7"]')
    expect(cell).toHaveAttribute('aria-disabled', 'true')
    expect(cell).toHaveAttribute('title', '被擒抱 (1轮) · 移动速度为 0')

    fireEvent.click(cell)
    expect(onMoveTo).not.toHaveBeenCalled()
  })

  it('projects floating combat text position through named CSS variables', () => {
    const { container } = render(
      <CombatStage
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set()}
        hazards={new Set()}
        objectives={new Set()}
        terrainDetails={{}}
        tacticalContext={{ hasContext: false }}
        entityPositions={{}}
        entities={{}}
        selectedTarget={null}
        selectedTargetEntity={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode={false}
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        aoeLockedCenter={null}
        playerId="player"
        prediction={null}
        canInspectTarget={false}
        inspectBusy={false}
        floats={[{ id: 'float-1', kind: 'dmg', x: 42, y: 37, val: '-8' }]}
        combatOver={false}
        onSelectTarget={vi.fn()}
        onInspectTarget={vi.fn()}
        onHelpTarget={vi.fn()}
        onMoveTo={vi.fn()}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const floatText = container.querySelector('.float-text.dmg')
    expect(floatText).toHaveTextContent('-8')
    expect(floatText.style.getPropertyValue('--combat-float-x')).toBe('42%')
    expect(floatText.style.getPropertyValue('--combat-float-y')).toBe('37%')
    expect(floatText.style.left).toBe('')
    expect(floatText.style.top).toBe('')
  })

  it('derives frightened source movement blocking per target cell', () => {
    const onMoveTo = vi.fn()
    const { container } = render(
      <CombatStage
        viewWidth={2}
        viewHeight={1}
        cam={{ x0: 5, y0: 5 }}
        walls={new Set()}
        hazards={new Set()}
        objectives={new Set()}
        terrainDetails={{}}
        tacticalContext={{ hasContext: false }}
        entityPositions={{
          player: { x: 5, y: 5 },
          'enemy-1': { x: 8, y: 5 },
        }}
        entities={{
          player: {
            id: 'player',
            name: 'Hero',
            is_enemy: false,
            hp_current: 12,
            conditions: ['frightened'],
            condition_durations: { frightened: { duration: 2, source_id: 'enemy-1' } },
          },
          'enemy-1': {
            id: 'enemy-1',
            name: 'Fear Source',
            is_enemy: true,
            hp_current: 12,
          },
        }}
        selectedTarget={null}
        selectedTargetEntity={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        aoeLockedCenter={null}
        playerId="player"
        prediction={null}
        canInspectTarget={false}
        inspectBusy={false}
        floats={[]}
        combatOver={false}
        onSelectTarget={vi.fn()}
        onInspectTarget={vi.fn()}
        onHelpTarget={vi.fn()}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const closerCell = container.querySelector('[data-grid-key="6_5"]')
    expect(closerCell).toHaveAttribute('aria-disabled', 'true')
    expect(closerCell).toHaveAttribute('title', '恐慌 · 不能主动靠近恐惧来源')

    fireEvent.click(closerCell)
    expect(onMoveTo).not.toHaveBeenCalled()
  })

  it('derives grapple drag movement notices and blocks over-budget drag cells', () => {
    const onMoveTo = vi.fn()
    const { container } = render(
      <CombatStage
        viewWidth={3}
        viewHeight={1}
        cam={{ x0: 7, y0: 5 }}
        walls={new Set()}
        hazards={new Set()}
        objectives={new Set()}
        terrainDetails={{}}
        tacticalContext={{ hasContext: false }}
        entityPositions={{
          player: { x: 5, y: 5 },
          'enemy-1': { x: 6, y: 5 },
        }}
        entities={{
          player: {
            id: 'player',
            name: 'Hero',
            is_enemy: false,
            hp_current: 12,
          },
          'enemy-1': {
            id: 'enemy-1',
            name: 'Dragged Duelist',
            is_enemy: true,
            hp_current: 12,
            conditions: ['grappled'],
            condition_durations: { grappled: { source_id: 'player' } },
          },
        }}
        selectedTarget={null}
        selectedTargetEntity={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        aoeLockedCenter={null}
        playerId="player"
        turnState={{ movement_used: 0, movement_max: 6, base_movement_max: 6 }}
        prediction={null}
        canInspectTarget={false}
        inspectBusy={false}
        floats={[]}
        combatOver={false}
        onSelectTarget={vi.fn()}
        onInspectTarget={vi.fn()}
        onHelpTarget={vi.fn()}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const legalCell = container.querySelector('[data-grid-key="7_5"]')
    expect(legalCell).not.toHaveAttribute('aria-disabled')
    expect(legalCell).toHaveAttribute(
      'title',
      '移动到 7, 5 · 拖拽 Dragged Duelist：移动消耗翻倍，此移动消耗 4 格（剩余 6 格）',
    )

    const blockedCell = container.querySelector('[data-grid-key="9_5"]')
    expect(blockedCell).toHaveAttribute('aria-disabled', 'true')
    expect(blockedCell).toHaveAttribute(
      'title',
      '拖拽 Dragged Duelist 需要 8 格移动力，当前剩余 6 格',
    )

    fireEvent.click(legalCell)
    expect(onMoveTo).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    expect(onMoveTo).toHaveBeenCalledWith(7, 5)
    fireEvent.click(blockedCell)
    expect(onMoveTo).toHaveBeenCalledTimes(1)
  })

  it('derives prone stand-up movement notices from the player entity and turn state', () => {
    const onMoveTo = vi.fn()
    const { container } = render(
      <CombatStage
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 4, y0: 7 }}
        walls={new Set()}
        hazards={new Set()}
        objectives={new Set()}
        terrainDetails={{}}
        tacticalContext={{ hasContext: false }}
        entityPositions={{}}
        entities={{
          player: {
            id: 'player',
            name: 'Hero',
            is_enemy: false,
            hp_current: 12,
            conditions: ['prone'],
            condition_durations: { prone: 1 },
          },
        }}
        selectedTarget={null}
        selectedTargetEntity={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        aoeLockedCenter={null}
        playerId="player"
        turnState={{ movement_used: 0, movement_max: 6, base_movement_max: 6 }}
        prediction={null}
        canInspectTarget={false}
        inspectBusy={false}
        floats={[]}
        combatOver={false}
        onSelectTarget={vi.fn()}
        onInspectTarget={vi.fn()}
        onHelpTarget={vi.fn()}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const cell = container.querySelector('[data-grid-key="4_7"]')
    expect(cell).not.toHaveAttribute('aria-disabled')
    expect(cell).toHaveAttribute('title', '移动到 4, 7 · 倒地 (1轮) · 移动前会先起身，消耗 3 格')

    fireEvent.click(cell)
    expect(onMoveTo).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    expect(onMoveTo).toHaveBeenCalledWith(4, 7)
  })

  it('derives prone stand-up blocking when remaining movement is insufficient', () => {
    const onMoveTo = vi.fn()
    const { container } = render(
      <CombatStage
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 4, y0: 7 }}
        walls={new Set()}
        hazards={new Set()}
        objectives={new Set()}
        terrainDetails={{}}
        tacticalContext={{ hasContext: false }}
        entityPositions={{}}
        entities={{
          player: {
            id: 'player',
            name: 'Hero',
            is_enemy: false,
            hp_current: 12,
            conditions: ['prone'],
          },
        }}
        selectedTarget={null}
        selectedTargetEntity={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        aoeLockedCenter={null}
        playerId="player"
        turnState={{ movement_used: 4, movement_max: 6, base_movement_max: 6 }}
        prediction={null}
        canInspectTarget={false}
        inspectBusy={false}
        floats={[]}
        combatOver={false}
        onSelectTarget={vi.fn()}
        onInspectTarget={vi.fn()}
        onHelpTarget={vi.fn()}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const cell = container.querySelector('[data-grid-key="4_7"]')
    expect(cell).toHaveAttribute('aria-disabled', 'true')
    expect(cell).toHaveAttribute('title', '倒地 · 起身需要 3 格移动力，当前剩余 2 格')

    fireEvent.click(cell)
    expect(onMoveTo).not.toHaveBeenCalled()
  })

  it('explains difficult terrain movement cost and blocks over-budget destinations', () => {
    const onMoveTo = vi.fn()
    const { container } = render(
      <CombatStage
        viewWidth={2}
        viewHeight={1}
        cam={{ x0: 6, y0: 5 }}
        walls={new Set()}
        hazards={new Set(['6_5'])}
        objectives={new Set()}
        terrainDetails={{
          '6_5': { terrain: 'difficult', label: 'Mud slick' },
        }}
        tacticalContext={{ hasContext: false }}
        entityPositions={{
          player: { x: 5, y: 5 },
          'enemy-1': { x: 9, y: 5 },
        }}
        entities={{
          player: {
            id: 'player',
            name: 'Hero',
            is_enemy: false,
            hp_current: 12,
          },
          'enemy-1': {
            id: 'enemy-1',
            name: 'Guard',
            is_enemy: true,
            hp_current: 12,
          },
        }}
        selectedTarget={null}
        selectedTargetEntity={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        aoeLockedCenter={null}
        playerId="player"
        turnState={{ movement_used: 4, movement_max: 6, base_movement_max: 6 }}
        prediction={null}
        canInspectTarget={false}
        inspectBusy={false}
        floats={[]}
        combatOver={false}
        onSelectTarget={vi.fn()}
        onInspectTarget={vi.fn()}
        onHelpTarget={vi.fn()}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const difficultCell = container.querySelector('[data-grid-key="6_5"]')
    expect(difficultCell).not.toHaveAttribute('aria-disabled')
    expect(difficultCell).toHaveAttribute('title', expect.stringContaining('困难地形 Mud slick'))
    expect(difficultCell).toHaveAttribute('title', expect.stringContaining('此移动消耗 2 格'))

    const farCell = container.querySelector('[data-grid-key="7_5"]')
    expect(farCell).toHaveAttribute('aria-disabled', 'true')
    expect(farCell).toHaveAttribute('title', '困难地形需要 3 格移动力，当前剩余 2 格')

    fireEvent.click(difficultCell)
    expect(onMoveTo).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    expect(onMoveTo).toHaveBeenCalledWith(6, 5)
    fireEvent.click(farCell)
    expect(onMoveTo).toHaveBeenCalledTimes(1)
  })
})
