import { describe, it, expect, vi } from 'vitest'
import { render, fireEvent, screen } from '@testing-library/react'
import IsoBattlefield from '../IsoBattlefield'
import { buildAoeCells, buildSpellAoePreview } from '../../../utils/combat'

vi.mock('../../Sprite', () => ({
  default: () => <div data-testid="sprite" />,
}))

describe('IsoBattlefield', () => {
  it.each([null, 'standing'])('allows movement on a legacy null turn state (%s)', jumpMode => {
    const onMoveTo = vi.fn()
    render(<IsoBattlefield viewWidth={3} viewHeight={1} cam={{ x0: 0, y0: 0 }}
      walls={new Set()} hazards={new Set()} threatCells={new Set()} aoeCells={{ center: null, ring: new Set() }}
      entityPositions={{ hero: { x: 0, y: 0, z: 20 } }}
      entities={{ hero: { name: 'Hero', hp_current: 20, derived: { jump: { standing_long_jump_feet: 10 } } } }}
      playerId="hero" currentTurnCharacterId="hero" turnState={null}
      moveMode previewMovement jumpMode={jumpMode} onMoveTo={onMoveTo} />)

    const destinationName = jumpMode ? '立定跳远10尺' : /移动到 2, 0/
    fireEvent.click(screen.getByRole('button', { name: destinationName }))
    expect(screen.getByRole('status')).toHaveTextContent('路线预览 · 2 格移动力')
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    expect(onMoveTo).toHaveBeenCalledOnce()
    expect(onMoveTo).toHaveBeenCalledWith(2, 0)
  })

  it('only advertises Ice Storm hits for units at or below the cylinder top', () => {
    const aoePreview = buildSpellAoePreview({ aoe: true, area_shape: 'cylinder',
      name: '冰风暴', name_en: 'Ice Storm', type: 'damage' })
    const origin = { x: 0, y: 3 }
    const aoeCells = buildAoeCells({ aoePreview, aoeHover: '2_3', origin })
    render(<IsoBattlefield viewWidth={3} viewHeight={1} cam={{ x0: 2, y0: 3 }}
      walls={new Set()} hazards={new Set()} threatCells={new Set()}
      entityPositions={{ edge: { x: 2, y: 3, z: 40 }, above: { x: 3, y: 3, z: 45 } }}
      entities={{ edge: { name: '圆柱上沿守卫', is_enemy: true, hp_current: 20 },
        above: { name: '高空同伴', hp_current: 20 } }}
      playerId="caster" aoePreview={aoePreview} aoeCells={aoeCells} aoeHover="2_3" />)

    expect(screen.getByRole('button', { name: /选择 圆柱上沿守卫/ })).toHaveAttribute(
      'title', '选择 圆柱上沿守卫 · 范围命中：敌方')
    expect(screen.getByRole('button', { name: /选择 高空同伴/ })).toHaveAttribute('title', '选择 高空同伴')
    const cell = screen.getByRole('button', { name: /预览范围中心 4, 3/ })
    expect(cell).toHaveAttribute('title', '预览范围中心 4, 3；点击锁定 · 命中 1：敌方 圆柱上沿守卫')
  })

  it('keeps battlefield interactions wired through a unit cell', () => {
    const onSelectTarget = vi.fn()
    const onMoveTo = vi.fn()
    const onAoeHover = vi.fn()

    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 2, y0: 3 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{ enemy: { x: 2, y: 3 } }}
        entities={{
          enemy: {
            id: 'enemy',
            name: 'Target',
            is_enemy: true,
            hp_current: 3,
            hp_max: 6,
          },
        }}
        selectedTarget="enemy"
        currentTurnCharacterId="enemy"
        threatCells={new Set(['2_3'])}
        aoeCells={{ center: '2_3', ring: new Set(['2_3']) }}
        moveMode
        aoePreview={{ radius: 1 }}
        aoeHover={null}
        playerId="player"
        onSelectTarget={onSelectTarget}
        onMoveTo={onMoveTo}
        onAoeHover={onAoeHover}
      />
    )

    const cell = container.querySelector('.iso-cell')
    const grid = container.querySelector('.iso-grid')
    expect(grid).toHaveStyle({
      '--iso-grid-columns': 'repeat(1, var(--combat-cell-size, 54px))',
      '--iso-grid-rows': 'repeat(1, var(--combat-cell-size, 54px))',
    })
    expect(grid.style.gridTemplateColumns).toBe('')
    expect(grid.style.gridTemplateRows).toBe('')
    expect(cell).toBeTruthy()
    expect(cell.className).toContain('target')
    expect(cell.className).toContain('aoe-center')
    expect(cell).toHaveAttribute('role', 'button')
    expect(cell).toHaveAttribute('title', '选择 Target · 范围命中：敌方')
    const unit = container.querySelector('.iso-unit.enemy')
    expect(unit).toBeTruthy()
    expect(unit).not.toHaveAttribute('style')
    const hpFill = unit.querySelector('.micro-hp .iso-unit-hp-fill')
    expect(hpFill).toBeInTheDocument()
    expect(hpFill).toHaveStyle({ '--iso-unit-hp-width': '50%' })

    fireEvent.click(cell)
    expect(onSelectTarget).toHaveBeenCalledWith('enemy')
    expect(onMoveTo).not.toHaveBeenCalled()

    fireEvent.mouseEnter(cell)
    expect(onAoeHover).toHaveBeenCalledWith('2_3')

  })

  it('surfaces selected attack rule hints on the battlefield cell', () => {
    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{ enemy: { x: 0, y: 0 } }}
        entities={{
          enemy: {
            id: 'enemy',
            name: 'Guard Behind Pillar',
            is_enemy: true,
            hp_current: 18,
            hp_max: 18,
            ac: 14,
          },
        }}
        selectedTarget="enemy"
        prediction={{
          hit_rate: 0.55,
          disadvantage: true,
          target_ac: 14,
          effective_target_ac: 19,
          cover_bonus: 5,
          cover_detail: { bonus: 5, raw_bonus: 5 },
          disadvantage_sources: ['attacker poisoned', 'target invisible'],
        }}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode={false}
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        playerId="player"
        onSelectTarget={vi.fn()}
        onMoveTo={vi.fn()}
        onAoeHover={vi.fn()}
      />,
    )

    const cell = container.querySelector('.iso-cell')
    expect(cell).toHaveAttribute(
      'title',
      '选择 Guard Behind Pillar · 命中 55% · 劣势 · 3/4 掩护 +5 AC · 有效 AC 19',
    )
  })

  it('supports keyboard selection for interactive battlefield cells', () => {
    const onSelectTarget = vi.fn()

    render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{ enemy: { x: 0, y: 0 } }}
        entities={{
          enemy: {
            id: 'enemy',
            name: 'Target',
            is_enemy: true,
            hp_current: 3,
            hp_max: 6,
          },
        }}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode={false}
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        playerId="player"
        onSelectTarget={onSelectTarget}
        onMoveTo={vi.fn()}
        onAoeHover={vi.fn()}
      />,
    )

    const cell = screen.getByRole('button', { name: '选择 Target' })
    fireEvent.keyDown(cell, { key: 'Enter' })
    expect(onSelectTarget).toHaveBeenCalledWith('enemy')
  })

  it('routes allied unit clicks to Help while help mode is active', () => {
    const onSelectTarget = vi.fn()
    const onHelpTarget = vi.fn()
    const onMoveTo = vi.fn()

    const { container } = render(
      <IsoBattlefield
        viewWidth={2}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{
          ally: { x: 0, y: 0 },
          enemy: { x: 1, y: 0 },
        }}
        entities={{
          ally: {
            id: 'ally',
            name: 'Ally',
            is_enemy: false,
            hp_current: 8,
            hp_max: 10,
          },
          enemy: {
            id: 'enemy',
            name: 'Enemy',
            is_enemy: true,
            hp_current: 8,
            hp_max: 10,
          },
        }}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode={false}
        helpMode
        aoePreview={null}
        aoeHover={null}
        playerId="player"
        onSelectTarget={onSelectTarget}
        onHelpTarget={onHelpTarget}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
      />
    )

    const cells = container.querySelectorAll('.iso-cell')
    fireEvent.click(cells[0])
    expect(onHelpTarget).toHaveBeenCalledWith('ally', expect.objectContaining({ name: 'Ally' }))
    expect(onSelectTarget).not.toHaveBeenCalled()
    expect(container.querySelector('.help-ring')).toBeTruthy()
    expect(cells[0]).toHaveAttribute('title', '协助 Ally')

    fireEvent.click(cells[1])
    expect(onSelectTarget).toHaveBeenCalledWith('enemy')
    expect(onHelpTarget).toHaveBeenCalledTimes(1)
  })

  it('keeps dying allies selectable for rescue spells instead of treating them as dead', () => {
    const onSelectTarget = vi.fn()

    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{ ally: { x: 0, y: 0 } }}
        entities={{
          ally: {
            id: 'ally',
            name: 'Downed Ally',
            is_enemy: false,
            hp_current: 0,
            hp_max: 10,
            life_state: 'dying',
            death_saves: { successes: 0, failures: 1, stable: false },
          },
        }}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode={false}
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        playerId="player"
        onSelectTarget={onSelectTarget}
        onMoveTo={vi.fn()}
        onAoeHover={vi.fn()}
      />
    )

    const cell = container.querySelector('.iso-cell')
    expect(container.querySelector('.iso-unit.life-dying')).toBeTruthy()
    fireEvent.click(cell)
    expect(onSelectTarget).toHaveBeenCalledWith('ally')
  })

  it('explains blocked wall cells and inert empty cells', () => {
    const onSelectTarget = vi.fn()
    const onMoveTo = vi.fn()

    const { container } = render(
      <IsoBattlefield
        viewWidth={2}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set(['0_0'])}
        hazards={new Set()}
        entityPositions={{}}
        entities={{}}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode={false}
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        playerId="player"
        onSelectTarget={onSelectTarget}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
      />,
    )

    const cells = container.querySelectorAll('.iso-cell')
    expect(cells[0]).toHaveAttribute('aria-disabled', 'true')
    expect(cells[0]).toHaveAttribute('title', '墙体阻挡，无法选择或移动')
    expect(cells[1]).toHaveAttribute('aria-disabled', 'true')
    expect(cells[1]).toHaveAttribute('title', '开启移动模式后可选择空格移动')

    fireEvent.click(cells[0])
    fireEvent.click(cells[1])
    expect(onSelectTarget).not.toHaveBeenCalled()
    expect(onMoveTo).not.toHaveBeenCalled()
  })

  it('marks authored objective cells without blocking movement', () => {
    const onMoveTo = vi.fn()

    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set()}
        hazards={new Set()}
        objectives={new Set(['0_0'])}
        entityPositions={{}}
        entities={{}}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        playerId="player"
        onSelectTarget={vi.fn()}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
      />,
    )

    const cell = container.querySelector('.iso-cell')
    expect(cell.className).toContain('objective')
    fireEvent.click(cell)
    expect(onMoveTo).toHaveBeenCalledWith(0, 0)
  })

  it('labels legal empty movement cells while move mode is active', () => {
    const onMoveTo = vi.fn()

    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 4, y0: 7 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{}}
        entities={{}}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        playerId="player"
        onSelectTarget={vi.fn()}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
      />,
    )

    const cell = container.querySelector('.iso-cell')
    expect(cell).toHaveAttribute('role', 'button')
    expect(cell).not.toHaveAttribute('aria-disabled')
    expect(cell).toHaveAttribute('title', '移动到 4, 7')

    fireEvent.click(cell)
    expect(onMoveTo).toHaveBeenCalledWith(4, 7)
  })

  it('adds terrain consequences to movement cell titles', () => {
    const onMoveTo = vi.fn()

    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 1, y0: 2 }}
        walls={new Set()}
        hazards={new Set(['1_2'])}
        terrainDetails={{
          '1_2': {
            terrain: 'hazard',
            label: 'Fire jet',
            damageDice: '2d6',
            saveDc: 13,
            saveAbility: 'dex',
          },
        }}
        entityPositions={{}}
        entities={{}}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set() }}
        moveMode
        helpMode={false}
        aoePreview={null}
        aoeHover={null}
        playerId="player"
        onSelectTarget={vi.fn()}
        onMoveTo={onMoveTo}
        onAoeHover={vi.fn()}
      />,
    )

    const cell = container.querySelector('.iso-cell')
    expect(cell.className).toContain('hazard')
    expect(cell).toHaveAttribute('title', '移动到 1, 2 · 危险地形: Fire jet 2d6 DC 13 DEX')

    fireEvent.click(cell)
    expect(onMoveTo).toHaveBeenCalledWith(1, 2)
  })

  it('locks an AoE center by clicking an empty battlefield cell', () => {
    const onAoeHover = vi.fn()
    const onAoeLockCenter = vi.fn()
    const onMoveTo = vi.fn()
    const onSelectTarget = vi.fn()

    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 4, y0: 7 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{}}
        entities={{}}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: '4_7', ring: new Set(['4_7']) }}
        moveMode={false}
        helpMode={false}
        aoePreview={{ radius: 1 }}
        aoeHover="4_7"
        aoeLockedCenter="4_7"
        playerId="player"
        onSelectTarget={onSelectTarget}
        onMoveTo={onMoveTo}
        onAoeHover={onAoeHover}
        onAoeLockCenter={onAoeLockCenter}
      />,
    )

    const cell = container.querySelector('.iso-cell')
    expect(cell).toHaveAttribute('role', 'button')
    expect(cell).toHaveAttribute('title', '已锁定范围中心 4, 7 · 命中 0')

    fireEvent.mouseLeave(cell)
    expect(onAoeHover).not.toHaveBeenCalledWith(null)

    fireEvent.click(cell)
    expect(onAoeLockCenter).toHaveBeenCalledWith('4_7')
    expect(onMoveTo).not.toHaveBeenCalled()
    expect(onSelectTarget).not.toHaveBeenCalled()
  })

  it('summarizes affected units in AoE placement titles', () => {
    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{
          player: { x: 5, y: 5 },
          enemy: { x: 1, y: 0 },
          ally: { x: 2, y: 0 },
          dead: { x: 3, y: 0 },
        }}
        entities={{
          player: { id: 'player', name: 'Wizard', is_enemy: false, hp_current: 10 },
          enemy: { id: 'enemy', name: 'Goblin', is_enemy: true, hp_current: 7 },
          ally: { id: 'ally', name: 'Companion', is_enemy: false, hp_current: 8 },
          dead: { id: 'dead', name: 'Fallen', is_enemy: true, hp_current: 0 },
        }}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: '0_0', ring: new Set(['0_0', '1_0', '2_0', '3_0', '5_5']) }}
        moveMode={false}
        helpMode={false}
        aoePreview={{ radius: 2, template: 'sphere' }}
        aoeHover="0_0"
        aoeLockedCenter="0_0"
        playerId="player"
        onSelectTarget={vi.fn()}
        onMoveTo={vi.fn()}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
      />,
    )

    const cell = container.querySelector('.iso-cell')
    expect(cell).toHaveAttribute('title', '已锁定范围中心 0, 0 · 命中 3：敌方 Goblin；友方 Companion；自身 Wizard · 误伤风险')
  })

  it('does not warn friendly fire for healing AoE placement titles', () => {
    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 0, y0: 0 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{
          player: { x: 5, y: 5 },
          ally: { x: 2, y: 0 },
        }}
        entities={{
          player: { id: 'player', name: 'Cleric', is_enemy: false, hp_current: 10 },
          ally: { id: 'ally', name: 'Rogue', is_enemy: false, hp_current: 8 },
        }}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: '0_0', ring: new Set(['0_0', '2_0', '5_5']) }}
        moveMode={false}
        helpMode={false}
        aoePreview={{ radius: 2, template: 'sphere', spellType: 'heal' }}
        aoeHover="0_0"
        aoeLockedCenter="0_0"
        playerId="player"
        onSelectTarget={vi.fn()}
        onMoveTo={vi.fn()}
        onAoeHover={vi.fn()}
        onAoeLockCenter={vi.fn()}
      />,
    )

    const cell = container.querySelector('.iso-cell')
    expect(cell).toHaveAttribute('title', '已锁定范围中心 0, 0 · 命中 2：友方 Rogue；自身 Cleric')
  })

  it('labels directional AoE cells by template before locking', () => {
    const onAoeHover = vi.fn()

    const { container } = render(
      <IsoBattlefield
        viewWidth={1}
        viewHeight={1}
        cam={{ x0: 4, y0: 7 }}
        walls={new Set()}
        hazards={new Set()}
        entityPositions={{}}
        entities={{}}
        selectedTarget={null}
        currentTurnCharacterId="player"
        threatCells={new Set()}
        aoeCells={{ center: null, ring: new Set(), template: 'cone' }}
        moveMode={false}
        helpMode={false}
        aoePreview={{ radius: 3, template: 'cone' }}
        aoeHover={null}
        aoeLockedCenter={null}
        playerId="player"
        onSelectTarget={vi.fn()}
        onMoveTo={vi.fn()}
        onAoeHover={onAoeHover}
        onAoeLockCenter={vi.fn()}
      />,
    )

    const cell = container.querySelector('.iso-cell')
    expect(cell).toHaveAttribute('title', '预览锥形方向点 4, 7；点击锁定')

    fireEvent.mouseEnter(cell)
    expect(onAoeHover).toHaveBeenCalledWith('4_7')
  })
})
