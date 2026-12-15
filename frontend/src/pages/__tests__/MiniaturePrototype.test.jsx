import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../../App'
import { startFoundry } from '../../prototype/engine'
import { readModel, exportModel } from '../../utils/miniatureModels'

vi.mock('../../prototype/engine', () => ({ startFoundry: vi.fn() }))
vi.mock('../../utils/miniatureModels', async importOriginal => ({ ...await importOriginal(), readModel: vi.fn(), exportModel: vi.fn() }))
vi.mock('../../components/AtmosphereBG', () => ({ default: () => null }))
vi.mock('../../components/AudioRuntime', () => ({ default: () => null }))

const engine = { setConfig: vi.fn(), replace: vi.fn(), resetCamera: vi.fn(), model: vi.fn(() => ({})), dispose: vi.fn() }
const config = () => engine.setConfig.mock.calls.at(-1)[0]
const button = name => screen.getByRole('button', { name })
beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  history.pushState({}, '', '/prototype/miniatures')
  startFoundry.mockReturnValue(engine)
})
afterEach(cleanup)

describe('公开微缩工坊', () => {
  it('opens without login, switches stage and display, and keeps all actions local', async() => {
    const { unmount } = render(<App/>)
    expect(await screen.findByText('灯塔门廊与岸钟石阶')).toBeVisible()
    expect(config().units).toHaveLength(6)
    expect(screen.getByLabelText(/360 度旋转鉴赏台/)).toBeVisible()
    fireEvent.click(button('全立体'))
    expect(config().units.every(u => u.format === 'sculpt')).toBe(true)
    fireEvent.click(button('全立牌'))
    expect(config().units.every(u => u.format === 'card')).toBe(true)
    fireEvent.click(button('混合展示'))
    for (const u of config().units) expect(u.format).toBe(u.side === 'enemy' ? 'card' : 'sculpt')
    const events = startFoundry.mock.calls[0][1]
    act(() => events.select('rogue'))
    expect(config().selected).toBe('rogue')
    act(() => events.cell({ x: 4, y: 3, z_ft: 0 }))
    expect(config().units[1].x).toBe(4)
    fireEvent.click(button('击倒'))
    expect(config().units[1].lifeState).toBe('unconscious')
    fireEvent.click(button('起身'))
    fireEvent.click(button('转向挥击'))
    expect(config().action).toEqual({ actor: 'rogue', target: 'goblin' })
    fireEvent.click(button('受击'))
    expect(config().action).toEqual({ target: 'rogue' })
    fireEvent.click(button('20 尺火球'))
    expect(config().spell).toBe('sphere')
    fireEvent.click(button('敲响岸钟'))
    expect(config().triggered).toEqual(['alarm_bell'])
    fireEvent.change(screen.getByLabelText('法术体积'), { target: { value: 'cube' } })
    act(() => events.cell({ x: 1, y: 2 }))
    expect(config().aim).toEqual({ x: 1, y: 2 })
    fireEvent.click(button('灰灯矿井'))
    expect(config().selected).toBe('paladin')
    expect(config().triggered).toEqual([])
    unmount()
    expect(engine.dispose).toHaveBeenCalled()
  })

  it('previews a new casting without replacing the tactical slot or changing the rest of the table', async() => {
    render(<App/>)
    const picker = await screen.findByRole('combobox', { name: '雕像预设' })
    expect(picker.options.length).toBeGreaterThanOrEqual(27)
    const others = config().units.slice(1)
    fireEvent.change(picker, { target: { value: 'artificer' } })
    expect(config().units[0]).toMatchObject({ id: 'paladin', preset: 'artificer', format: 'sculpt' })
    expect(config().units.slice(1)).toEqual(others)
    expect(config().focus).toBe(true)
  })

  it('locally mounts, paints, exports and removes the active custom model', async() => {
    const model = {}
    readModel.mockResolvedValue(model)
    render(<App/>)
    const input = await screen.findByLabelText('选择本地 GLB 文件')
    fireEvent.change(input, { target: { files: [new File(['mesh'], 'knight.glb')] } })
    await waitFor(() => expect(engine.replace).toHaveBeenCalledWith('paladin', model))
    expect(config().focus).toBe(true)
    expect(config().units[0].format).toBe('custom')
    fireEvent.click(button('暗金古铜'))
    expect(config().units[0].finish).toBe('brass')
    fireEvent.click(button(/\+90°/))
    expect(config().units[0].facing).toBe(90)
    fireEvent.click(button('自转'))
    expect(config().spin).toBe(true)
    fireEvent.click(button('导出棋子 GLB'))
    await waitFor(() => expect(button('恢复原型')).toBeEnabled())
    expect(exportModel).toHaveBeenCalledOnce()
    fireEvent.click(button('恢复原型'))
    expect(engine.replace).toHaveBeenLastCalledWith('paladin', null)
    expect(config().units[0].format).toBe('sculpt')
  })
})
