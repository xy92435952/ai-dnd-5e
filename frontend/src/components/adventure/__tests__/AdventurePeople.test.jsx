import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import AdventurePeople from '../AdventurePeople'
import DialogueStagePlayer from '../DialogueStagePlayer'
import { publicSpeaker } from '../../../utils/publicSpeaker'
import { portraitAsset, chooseBuiltin, changeGender, WORLD_ART } from '../../../utils/characterArt'

const person = { id: 'guard', name: '艾拉', location_name: '码头',
  portrait: { source: 'builtin', asset_id: 'npc-guard-v1' }, facts: [{ id: 'met', text: '守卫请求你帮助灯塔。' }] }

describe('public world portraits', () => {
  it.each(['active', 'return_pending', 'departed'])('keeps %s NPC knowledge while blocking local conversation, then refreshes a return', status => {
    const onDraft = vi.fn()
    const away = { ...person, location_name: undefined, banishment: { status } }
    const { rerender } = render(<AdventurePeople people={[away]} onDraft={onDraft} />)
    fireEvent.click(screen.getByText('已知人物'))
    fireEvent.click(screen.getByRole('button', { name: '查看人物 艾拉' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('守卫请求你帮助灯塔。')
    expect(screen.getByRole('status')).toHaveTextContent('目前无法在此处交谈')
    const talk = screen.getByRole('button', { name: '准备交谈内容' })
    expect(talk).toBeDisabled()
    fireEvent.click(talk)
    expect(onDraft).not.toHaveBeenCalled()
    rerender(<AdventurePeople people={[person]} onDraft={onDraft} />)
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '准备交谈内容' })).not.toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '准备交谈内容' }))
    expect(onDraft).toHaveBeenCalledWith('我想与艾拉交谈：')
  })
  it('updates the dialogue portrait when public knowledge is revoked', () => {
    const props = { dialogueQueue: [{role:'npc',speaker:'艾拉',text:'请帮助灯塔。'}],dialogueIdx:0,typingText:'请帮助灯塔。',typingDone:true,onAdvanceDialogue:()=>{} }
    const { rerender } = render(<DialogueStagePlayer {...props} people={[person]} />)
    expect(screen.getByAltText('艾拉的立绘')).toBeInTheDocument()
    rerender(<DialogueStagePlayer {...props} people={[]} />)
    expect(screen.queryByAltText('艾拉的立绘')).not.toBeInTheDocument()
    expect(screen.getByText('请帮助灯塔。')).toBeInTheDocument()
  })
  it('shows only received public information and removes a revoked person from an open detail', () => {
    const { rerender } = render(<AdventurePeople people={[person]} />)
    fireEvent.click(screen.getByText('已知人物'))
    fireEvent.click(screen.getByRole('button', { name: '查看人物 艾拉' }))
    expect(screen.getByRole('dialog', { name: '人物：艾拉' })).toHaveTextContent('守卫请求你帮助灯塔。')
    expect(screen.getByAltText('艾拉的立绘')).toHaveAttribute('src', '/assets/world-library-v1/npc-guard-v1.webp')
    rerender(<AdventurePeople people={[]} />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
  it('does not guess a portrait for an unknown or ambiguous speaker', () => {
    expect(publicSpeaker({ role: 'npc', speaker: '守卫' }, [person])).toBeNull()
    expect(publicSpeaker({ role: 'npc', speaker: '艾拉' }, [person, { ...person, id: 'other' }])).toBeNull()
    expect(publicSpeaker({ role: 'npc', speaker: '艾拉', speaker_id: 'hidden' }, [person])).toBeNull()
    expect(publicSpeaker({ role: 'npc', speaker_id: 'guard' }, [person])).toBe(person)
  })
  it('retains custom identity for creatures and uses the individual recommended crop', () => {
    const wolf = WORLD_ART.find(a => a.id === 'monster-wolf-v1')
    const selected = chooseBuiltin({ name: '角色', gender: 'custom', gender_label: '流动' }, wolf)
    expect(selected.gender_label).toBe('流动')
    expect(selected.portrait.crop).toEqual(wolf.crop)
    expect(changeGender(selected, 'female').portrait.asset_id).toBe(wolf.id)
    expect(portraitAsset({ name: '狼', is_enemy: true })).toBeNull()
    expect(portraitAsset({ portrait: { source: 'builtin', asset_id: '../../secret' } })).toBeNull()
  })
})
