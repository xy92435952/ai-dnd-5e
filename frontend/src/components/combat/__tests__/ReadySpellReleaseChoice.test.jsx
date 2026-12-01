import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ReactionPrompt from '../ReactionPrompt'

const prompt = { pending_reaction_id: 'release-1', combat_id: 'combat', trigger: 'readied_spell',
  reactor_character_id: 'caster', target_id: 'mover',
  options: [{ type: 'ready_spell', label: '释放放逐术' }],
  release_targets: { required_target_id: 'mover', max_targets: 2,
    candidates: [{ id: 'mover', name: '移动者' }, { id: 'other', name: '另一目标' }, { id: 'third', name: '第三目标' }] } }

describe('readied spell release targets', () => {
  it('requires exactly two Twinned recipients independently of the trigger', () => {
    const onReact = vi.fn()
    const twin = { ...prompt, options: [{ type: 'ready_spell', label: '释放孪生治愈创伤' }],
      release_targets: { min_targets: 2, max_targets: 2, candidates: [
        { id: 'caster', name: '术士' }, { id: 'patient', name: '队友' }, { id: 'other', name: '守卫' },
      ] } }
    render(<ReactionPrompt prompt={twin} currentCharacterId="caster" onReact={onReact} />)
    expect(screen.getByRole('group', { name: '选择 2 个释放目标' })).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: '移动者' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox', { name: '队友' }))
    expect(screen.getByRole('button', { name: '释放孪生治愈创伤（1 个目标）' })).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: '术士' }))
    expect(screen.getByRole('checkbox', { name: '守卫' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '释放孪生治愈创伤（2 个目标）' }))
    expect(onReact).toHaveBeenCalledExactlyOnceWith('ready_spell', 'mover', 'caster', expect.objectContaining({
      ready_spell_target_ids: ['patient', 'caster'], pending_reaction_id: 'release-1', combat_id: 'combat',
    }))
  })
  it('lets Slow release on a creature other than the movement trigger', () => {
    const onReact = vi.fn()
    const slow = { ...prompt, options: [{ type: 'ready_spell', label: '释放缓慢术' }],
      release_targets: { min_targets: 1, max_targets: 6, candidates: [
        { id: 'other', name: '范围内守卫' }, { id: 'third', name: '范围内法师' },
      ] } }
    render(<ReactionPrompt prompt={slow} currentCharacterId="caster" onReact={onReact} />)
    expect(screen.getByRole('button', { name: '释放缓慢术（0 个目标）' })).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: '范围内守卫' }))
    fireEvent.click(screen.getByRole('button', { name: '释放缓慢术（1 个目标）' }))
    expect(onReact).toHaveBeenCalledWith('ready_spell', 'mover', 'caster', expect.objectContaining({
      ready_spell_target_ids: ['other'], pending_reaction_id: 'release-1',
    }))
  })

  it('allocates every readied dart while retaining the first trigger target', () => {
    const onReact = vi.fn()
    const missiles = { ...prompt, options: [{ type: 'ready_spell', label: '释放魔法飞弹' }],
      release_targets: { ...prompt.release_targets, max_targets: 3, dart_count: 3 } }
    render(<ReactionPrompt prompt={missiles} currentCharacterId="caster" onReact={onReact} />)
    expect(screen.getByLabelText('释放第 1 枚飞弹目标')).toBeDisabled()
    fireEvent.change(screen.getByLabelText('释放第 2 枚飞弹目标'), { target: { value: 'other' } })
    fireEvent.click(screen.getByRole('button', { name: '释放魔法飞弹（3 枚飞弹）' }))
    expect(onReact).toHaveBeenCalledWith('ready_spell', 'mover', 'caster', expect.objectContaining({
      ready_spell_target_ids: ['mover', 'other', 'mover'], pending_reaction_id: 'release-1' }))
  })
  it('keeps the movement trigger, limits extras and submits their stable ids', () => {
    const onReact = vi.fn()
    render(<ReactionPrompt prompt={prompt} currentCharacterId="caster" onReact={onReact} />)
    expect(screen.getByRole('checkbox', { name: /移动者/ })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: /移动者/ })).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: '另一目标' }))
    expect(screen.getByRole('checkbox', { name: '第三目标' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '释放放逐术（2 个目标）' }))
    expect(onReact).toHaveBeenCalledWith('ready_spell', 'mover', 'caster', expect.objectContaining({
      ready_spell_target_ids: ['mover', 'other'], pending_reaction_id: 'release-1', combat_id: 'combat' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '另一目标' }))
    expect(screen.getByRole('checkbox', { name: '第三目标' })).toBeEnabled()
  })

  it('resets on a new trigger and locks out editing while a response is uncertain', () => {
    const onReact = vi.fn()
    const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="caster" onReact={onReact} />)
    fireEvent.click(screen.getByRole('checkbox', { name: '另一目标' }))
    view.rerender(<ReactionPrompt prompt={{ ...prompt, pending_reaction_id: 'release-2' }} currentCharacterId="caster" onReact={onReact} />)
    expect(screen.getByRole('checkbox', { name: '另一目标' })).not.toBeChecked()
    view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="caster" onReact={onReact} retryPending />)
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /重试上次/ }))
    expect(onReact).toHaveBeenLastCalledWith()
  })

  it('shows only a waiting notice to another operator', () => {
    render(<ReactionPrompt prompt={prompt} currentCharacterId="defender" onReact={vi.fn()} />)
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
    expect(screen.queryByText('另一目标')).not.toBeInTheDocument()
  })

  it('restores Bardic save choice without requiring a spell-confirm id', () => {
    const onReact = vi.fn()
    const bardic = { trigger: 'spell_save', pending_reaction_id: 'bardic-1', combat_id: 'combat',
      reactor_character_id: 'ward', target_id: 'ward', context: 'd20=12，当前合计12。判定前选择。',
      options: [{ type: 'bardic_spell_save', label: '使用吟游激励d6' }] }
    render(<ReactionPrompt prompt={bardic} currentCharacterId="ward" onReact={onReact} />)
    expect(screen.getByRole('dialog', { name: '法术豁免：吟游激励' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '使用吟游激励d6' }))
    expect(onReact).toHaveBeenCalledWith('bardic_spell_save', 'ward', 'ward', expect.objectContaining({
      pending_reaction_id: 'bardic-1', combat_id: 'combat' }))
    expect(screen.getByRole('button', { name: '不使用激励' })).toBeInTheDocument()
  })
})
