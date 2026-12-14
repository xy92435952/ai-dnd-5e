import { expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { charactersApi } from '../../../api/client'
import SoulMirrorQuickBuilder from '../SoulMirrorQuickBuilder'

vi.mock('../../../api/client', () => ({ charactersApi: { quickDraft: vi.fn() } }))

const draft = {
  character_request: { name: '索恩', race: '人类', char_class: '战士', level: 3, catchphrase: '到我身后。' },
  preview: { archetype_title: '守夜人', hp_max: 28, ac: 17, final_scores: { wis: 15 },
    passive_highlights: [{ skill: 'insight', skill_label: '洞悉', passive_score: 14 }] },
}

it('combines three answers with a concept, previews a hero and invalidates stale choices', async () => {
  charactersApi.quickDraft.mockResolvedValue(draft)
  const apply = vi.fn()
  render(<SoulMirrorQuickBuilder moduleId="m" veteranId="v" autoOpen onApply={apply} partySize={2} />)
  const prompt = screen.getByLabelText('一句话描绘你的英雄')
  expect(prompt).toHaveFocus()
  fireEvent.change(prompt, { target: { value: '精灵游侠' } })
  for (const label of ['暗处的弓刃', '调查与奥秘', '街巷的旧疤', '✦ 凝视铜镜生成英雄 ✦']) fireEvent.click(screen.getByText(label))
  expect(await screen.findByText('洞悉 · 被动 14')).toBeInTheDocument()
  expect(screen.getByText(/HP 28/)).toBeInTheDocument()
  expect(charactersApi.quickDraft).toHaveBeenCalledWith(expect.objectContaining({
    module_id: 'm', inherit_from_character_id: 'v', concept_prompt: '精灵游侠',
    soul_answers: { instinct: 'shadow_precision', inner_voice: 'investigation_arcana', past_mark: 'street_survivor' },
  }), expect.any(AbortSignal))
  fireEvent.click(screen.getByText('载入下方表单微调细节'))
  expect(apply).toHaveBeenCalledWith(draft)
  fireEvent.click(screen.getByText(/✦ 酒馆铜镜/))
  fireEvent.click(screen.getByText('举盾迎敌'))
  expect(screen.queryByText(/一键铸造/)).not.toBeInTheDocument()
})

it('offers the random room path without party management', async () => {
  charactersApi.quickDraft.mockResolvedValue(draft)
  const start = vi.fn()
  render(<SoulMirrorQuickBuilder moduleId="m" roomSessionId="r" onStart={start} />)
  expect(screen.queryByRole('textbox')).toBeNull()
  fireEvent.click(screen.getByText(/✦ 酒馆铜镜/))
  fireEvent.click(screen.getByText(/随机命定/))
  fireEvent.click(await screen.findByText(/一键铸造并入座/))
  expect(start).toHaveBeenCalledWith(draft)
  expect(screen.queryByText(/同行人数/)).toBeNull()
  expect(charactersApi.quickDraft.mock.lastCall[0]).toMatchObject({ room_session_id: 'r', seed: expect.any(Number) })
})
