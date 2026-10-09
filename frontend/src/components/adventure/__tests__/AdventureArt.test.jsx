import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { getAdventureSceneArt } from '../../../utils/adventurePresentation'
import AdventureSituation from '../AdventureSituation'
import AdventurePartyHud from '../AdventurePartyHud'
import AdventureQuestHud from '../AdventureQuestHud'

afterEach(() => localStorage.removeItem('adventure-art-hidden'))

describe('adventure art and identity', () => {
  it('uses only the current location and explicit time, not hidden text or elapsed minutes', () => {
    expect(getAdventureSceneArt({ location: '低语森林', time_of_day: '深夜' })).toMatchObject({ id: 'woodland-v1', tone: 'night' })
    expect(getAdventureSceneArt({ location: '旧镇广场', time_of_day: '黄昏' })).toMatchObject({ id: 'settlement-v1', tone: 'dusk' })
    expect(getAdventureSceneArt({ location: '石砌大厅', tension: '危险' })).toMatchObject({ id: 'stone-interior-v1', danger: true })
    expect(getAdventureSceneArt({ location: '无名之地', hidden_description: '森林', elapsed_minutes: 1440 })).toMatchObject({ id: null, tone: 'day' })
    expect(getAdventureSceneArt({ location: '未知空间' }, '低语森林')).toMatchObject({ id: null })
  })

  it.each(['沙漠小镇', '雪地村庄', '热带森林', '森林酒馆门外', '水下洞穴', '低语森林中的塔楼', '地下码头', '梦境石砌大厅', '石砌大厅外的草地', 'outside the stone hall entrance'])('keeps unsupported or mismatched locations neutral: %s', location => {
    expect(getAdventureSceneArt({ location }).id).toBeNull()
  })

  it.each([['森林酒馆', 'tavern-v1'], ['Riverside tavern', 'tavern-v1'], ['雾港码头', 'harbor-v1'], ['Old harbor', 'harbor-v1'],
    ['灯塔干燥储物间', 'room-v1'], ['storage room', 'room-v1'], ['村庄地下洞穴', 'cave-v1'], ['natural cave', 'cave-v1'],
    ['地下通道', 'underground-v1'], ['underground passage', 'underground-v1'], ['林间营地', 'camp-v1'], ['woodland camp', 'camp-v1']])('matches a supported environment: %s', (location, id) => {
    expect(getAdventureSceneArt({ location })).toMatchObject({ id, src: expect.stringContaining('/scene-library-v2/') })
  })

  it('uses the current author asset, then environment, then neutral or legacy names', () => {
    const graph = { current_location_id: 'current', nodes: [
      { id: 'current', name: '没有环境提示的场景名', visual: { asset_id: 'room-v1', environment: 'cave' } },
      { id: 'secret', name: '未来地点', visual: { asset_id: 'harbor-v1' } },
    ] }
    expect(getAdventureSceneArt({}, '开场叙事', graph)).toMatchObject({ id: 'room-v1', location: '没有环境提示的场景名' })
    graph.nodes[0].visual.asset_id = 'unrecognized'
    expect(getAdventureSceneArt({}, '', graph).id).toBe('cave-v1')
    graph.nodes[0].visual.asset_id = 'none'
    expect(getAdventureSceneArt({}, '', graph).id).toBeNull()
    graph.nodes[0].visual = { environment: 'neutral' }
    expect(getAdventureSceneArt({}, '', graph).id).toBeNull()
    graph.nodes[0].visual = { asset_id: 'https://example.invalid/tracker.png' }
    expect(getAdventureSceneArt({}, '', graph).id).toBeNull()
    graph.current_location_id = 'missing'
    expect(getAdventureSceneArt({}, '无名之地', graph).id).toBeNull()
  })

  it('does not reuse stale scene metadata or accept model-supplied visual overrides', () => {
    const graph = { current_location_id: 'old', nodes: [{ id: 'old', name: '酒馆', visual: { asset_id: 'tavern-v1' } }] }
    expect(getAdventureSceneArt({ location: '无名之地', visual: { asset_id: 'tavern-v1' } }, '', graph).id).toBeNull()
    const props = { session: { game_state: { location_graph: graph } }, scene: {} }
    const { container, rerender } = render(<AdventureSituation {...props} />)
    expect(container.querySelector('img')).toHaveAttribute('src', expect.stringContaining('tavern-v1'))
    rerender(<AdventureSituation {...props} scene={{ location: '自然岩洞' }} />)
    expect(container.querySelector('img')).toHaveAttribute('src', expect.stringContaining('cave-v1'))
  })

  it('loads responsive art, keeps actions readable after image failure, and remembers the display preference', () => {
    const actor = { id: 'hero', name: '守林人', char_class: 'Ranger', level: 2, hp_current: 4, hp_max: 16 }
    const props = { scene: { location: '低语森林' }, actor, quest: { quest: '寻找失踪者', next_step: '检查留下的足迹' } }
    const { container, rerender, unmount } = render(<AdventureSituation {...props} />)
    const image = container.querySelector('.adventure-scene-art img')
    expect(image).toHaveAttribute('srcset', expect.stringContaining('640w'))
    expect(image).toHaveAttribute('src', expect.stringContaining('.webp'))
    expect(image.closest('[aria-hidden]')).toHaveAttribute('aria-hidden', 'true')
    expect(screen.getByText('游侠 · 2 级')).toBeInTheDocument()
    fireEvent.error(image)
    expect(container.querySelector('.adventure-scene-art')).toBeNull()
    expect(screen.getByRole('heading', { name: '寻找失踪者' })).toBeInTheDocument()
    rerender(<AdventureSituation {...props} scene={{ location: '旧镇广场' }} />)
    expect(container.querySelector('.adventure-scene-art img')).toHaveAttribute('src', expect.stringContaining('settlement'))
    fireEvent.click(screen.getByRole('button', { name: '隐藏场景插画' }))
    expect(localStorage.getItem('adventure-art-hidden')).toBe('true')
    unmount()
    const next = render(<AdventureSituation {...props} />)
    expect(next.container.querySelector('img')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '显示场景插画' }))
    expect(next.container.querySelector('img')).toBeInTheDocument()
  })

  it('marks the selected actor rather than the login-bound character as current', () => {
    const open = vi.fn()
    render(<AdventurePartyHud activeId="ally" controllers={{ ally: { kind: 'ai' } }} onOpenCharacter={open} allMembers={[
      { id: 'hero', name: '主人公', hp_current: 12, hp_max: 12, char_class: 'Fighter', isPlayer: true },
      { id: 'ally', name: '法师队友', hp_current: 3, hp_max: 12, char_class: 'Wizard' },
    ]} />)
    const ally = screen.getByRole('button', { name: /法师队友 当前角色/ })
    expect(ally).toHaveAttribute('aria-current', 'true')
    expect(screen.getByRole('button', { name: /主人公/ })).not.toHaveAttribute('aria-current')
    expect(within(ally).getByText('AI 托管 · 当前行动')).toBeInTheDocument()
    fireEvent.click(ally)
    expect(open).toHaveBeenCalledWith('ally')
  })

  it('offers clue-card navigation without exposing hidden clues', () => {
    const open = vi.fn()
    render(<AdventureQuestHud clues={[{ id: 'footprint', text: '脚印通向河岸', is_new: true }, { id: 'secret', text: '地下的密室', hidden: true }]} onOpenJournal={open} />)
    expect(screen.queryByText('地下的密室')).not.toBeInTheDocument()
    expect(screen.getByText('新发现')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '在卷宗中查看线索：脚印通向河岸' }))
    expect(open).toHaveBeenCalledWith('clues')
  })
})
