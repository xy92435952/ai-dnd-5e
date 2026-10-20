import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import CombatOutcomeOverlay from '../CombatOutcomeOverlay'

describe('CombatOutcomeOverlay', () => {
  it('distinguishes a failed objective from party death', () => {
    render(<CombatOutcomeOverlay combatOver="objective_failed" onReturn={vi.fn()}
      encounterResult={{ title: '撤离矿洞', summary: '通道塌方，需要寻找另一条出路。', reward_ids: [] }} />)
    expect(screen.getByRole('dialog', { name: '目标未完成' })).toBeInTheDocument()
    expect(screen.getByText('通道塌方，需要寻找另一条出路。')).toBeInTheDocument()
    expect(screen.queryByText('全队阵亡')).not.toBeInTheDocument()
    expect(screen.queryByText(/奖励已解锁/)).not.toBeInTheDocument()
  })
  it('offers a result-read retry and shows unlocked rewards without implying automatic payment', () => {
    const retry = vi.fn()
    const { rerender } = render(<CombatOutcomeOverlay combatOver="objective_success" onReturn={vi.fn()}
      resultError="网络暂时不可用" onRetryResult={retry} />)
    fireEvent.click(screen.getByRole('button', { name: '重新读取结果' }))
    expect(retry).toHaveBeenCalledTimes(1)
    rerender(<CombatOutcomeOverlay combatOver="objective_success" onReturn={vi.fn()}
      encounterResult={{ title: '撤离矿洞', summary: '队伍已撤出。', reward_ids: ['loot_gold_0'] }} />)
    expect(screen.getByText('奖励已解锁，返回冒险后在战利品中领取。')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '回收投掷武器' })).not.toBeInTheDocument()
  })

  it('renders nothing before combat is over', () => {
    const { container } = render(<CombatOutcomeOverlay combatOver={null} onReturn={vi.fn()} />)

    expect(container).toBeEmptyDOMElement()
  })

  it('shows recoverable thrown weapons on victory and calls the recovery handler', () => {
    const onRecover = vi.fn()
    render(
      <CombatOutcomeOverlay
        combatOver="victory"
        recoverableThrownWeapons={[
          { id: 'thrown-1', weapon: 'Javelin', quantity: 1 },
        ]}
        onRecoverThrownWeapons={onRecover}
        onReturn={vi.fn()}
      />,
    )

    const dialog = screen.getByRole('dialog', { name: '战斗胜利' })
    expect(dialog).toHaveClass('victory')
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(dialog).toHaveAttribute('aria-labelledby', 'combat-outcome-title')
    expect(dialog).toHaveAttribute('aria-describedby', 'combat-outcome-recovery')
    expect(within(dialog).getByText('战斗胜利')).toHaveClass('combat-outcome-title')

    const recovery = within(dialog).getByRole('region', { name: '投掷武器回收' })
    expect(recovery).toHaveAttribute('id', 'combat-outcome-recovery')
    expect(recovery).toHaveAttribute('data-testid', 'thrown-recovery-panel')
    expect(within(recovery).getByRole('status')).toHaveTextContent('可回收 Javelin x1')

    fireEvent.click(screen.getByRole('button', { name: '回收投掷武器' }))
    expect(onRecover).toHaveBeenCalledTimes(1)
  })

  it('shows recovered thrown weapons after recovery', () => {
    render(
      <CombatOutcomeOverlay
        combatOver="victory"
        recoveredThrownWeapons={[
          { id: 'thrown-1', weapon: 'Javelin', quantity: 1 },
        ]}
        onReturn={vi.fn()}
      />,
    )

    const recovery = screen.getByRole('region', { name: '投掷武器回收' })
    expect(within(recovery).getByRole('status')).toHaveTextContent('已回收 Javelin x1')
    expect(screen.queryByRole('button', { name: '回收投掷武器' })).not.toBeInTheDocument()
  })

  it('reports recovery errors and busy recovery state', () => {
    render(
      <CombatOutcomeOverlay
        combatOver="victory"
        recoverableThrownWeapons={[
          { id: 'thrown-1', weapon: 'Javelin', quantity: 1 },
        ]}
        recoveryError="回收失败"
        isRecoveringThrownWeapons
        onRecoverThrownWeapons={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const recovery = screen.getByRole('region', { name: '投掷武器回收' })
    expect(within(recovery).getByRole('alert')).toHaveTextContent('回收失败')
    const button = within(recovery).getByRole('button', { name: '回收中...' })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'true')
  })

  it('does not show recovery controls on defeat', () => {
    render(
      <CombatOutcomeOverlay
        combatOver="defeat"
        recoverableThrownWeapons={[
          { id: 'thrown-1', weapon: 'Javelin', quantity: 1 },
        ]}
        onRecoverThrownWeapons={vi.fn()}
        onReturn={vi.fn()}
      />,
    )

    const dialog = screen.getByRole('dialog', { name: '全队阵亡' })
    expect(dialog).toHaveClass('defeat')
    expect(dialog).toHaveAttribute('aria-labelledby', 'combat-outcome-title')
    expect(dialog).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByTestId('thrown-recovery-panel')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '回收投掷武器' })).not.toBeInTheDocument()
  })

  it('returns to adventure from the victory overlay', () => {
    const onReturn = vi.fn()

    render(<CombatOutcomeOverlay combatOver="victory" onReturn={onReturn} />)

    const dialog = screen.getByRole('dialog', { name: '战斗胜利' })
    expect(within(dialog).getByText('战斗胜利')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /返回冒险/ }))
    expect(onReturn).toHaveBeenCalledTimes(1)
  })
})
