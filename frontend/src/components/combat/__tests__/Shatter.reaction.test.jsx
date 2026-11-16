import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import ReactionPrompt from '../ReactionPrompt'
import { getPendingReactionPrompt } from '../../../utils/combatSession'

it('restores shared Cutting Words as the original caster roll, with no Bard injury or hidden object inference', () => {
  const saved = { trigger: 'area_shared_damage', resolution_stage: 'before_damage',
    pending_reaction_id: 'shared-roll', combat_id: 'battle', reactor_character_id: 'bard',
    reactor_name: '诗人', attacker_id: 'caster', attacker_name: '原施法者', spell_name: '碎裂术',
    damage_roll_before: 12, can_react: true,
    context: '碎裂术的共享伤害骰为12，尚未造成伤害。可用切割之语降低这一次共享骰；多位诗人的减值取最大。',
    options: [{ type: 'cutting_words_damage', name: '切割之语', inspiration_die: 'd6', uses_remaining: 2,
      effect: '消耗反应和一次吟游激励，降低原共享伤害骰。' }] }
  const prompt = getPendingReactionPrompt({ pending_attack_reaction: saved }, 'bard')
  const react = vi.fn(), cancel = vi.fn()
  const view = render(<ReactionPrompt prompt={prompt} currentCharacterId="bard" onReact={react} onCancel={cancel} />)
  expect(screen.getByRole('dialog', { name: '共享伤害：切割之语' })).toBeVisible()
  expect(screen.getByText(/原施法者 的碎裂术/)).toHaveTextContent('12')
  expect(screen.getByText(/原施法者 的碎裂术/)).toHaveTextContent('减值取最大')
  expect(screen.getByRole('dialog')).not.toHaveTextContent(/已命中|承受|HP|AC|豁免|物体数量/)
  const button = screen.getByRole('button', { name: /切割之语.*d6/ })
  expect(button).toHaveTextContent('反应')
  expect(button).toHaveTextContent('2')
  fireEvent.click(button)
  expect(react).toHaveBeenCalledWith('cutting_words_damage', 'caster', 'bard', expect.objectContaining({
    pending_reaction_id: 'shared-roll', combat_id: 'battle' }))
  fireEvent.click(screen.getByRole('button', { name: '不使用切割之语' }))
  expect(cancel).toHaveBeenCalledWith(prompt)
  view.rerender(<ReactionPrompt prompt={prompt} currentCharacterId="caster" onReact={react} onCancel={cancel} />)
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(screen.getByText('诗人 正在选择反应')).toBeVisible()
})
