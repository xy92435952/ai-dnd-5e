import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import SessionChronicleModal from '../SessionChronicleModal'
import { gameApi } from '../../api/client'
import { downloadBlob } from '../../utils/downloadBlob'

vi.mock('../../api/client', () => ({ gameApi: { getChronicle: vi.fn(), commemorateChronicle: vi.fn() } }))
vi.mock('../../utils/downloadBlob', async importOriginal => ({
  ...await importOriginal(), downloadBlob: vi.fn(),
}))

const chronicle = {
  header: { module_name: '灰灯矿井', campaign_status: '凯旋结案', elapsed_minutes: 13, total_logs: 6, combat_victories: 1 },
  stats: { nat20_count: 1, nat1_count: 0, whispers_revealed: 1, props_triggered: 1, enemies_subdued: 2 },
  highlights: [{ id: 'one', kind: 'parley', text: '盗匪放下武器。' }, {
    id: 'two', kind: 'whisper', text: '细沙掩住了石门下方的暗格，只有侧面的暗纹不断延伸。',
    private: true,
  }],
  party_honors: [{ character_id: 'hero', name: '赛琳', race: '人类', char_class: '战士', level: 2,
    life_state: 'alive', suggested_title: '兵不血刃的调停官', suggested_scar: '毫发无伤的剑锷',
    already_commemorated: false, can_commemorate: true }],
}

afterEach(() => vi.restoreAllMocks())

describe('SessionChronicleModal', () => {
  it('renders the projected poster and saves eligible honors once', async () => {
    gameApi.getChronicle.mockResolvedValue(chronicle)
    gameApi.commemorateChronicle.mockResolvedValue({
      ...chronicle, party_honors: [{ ...chronicle.party_honors[0], already_commemorated: true }],
    })
    const onClose = vi.fn()
    render(<SessionChronicleModal sessionId="session-1" onClose={onClose} />)
    const dialog = await screen.findByRole('dialog', { name: '灰灯矿井' })
    expect(within(dialog).getByText('盗匪放下武器。')).toBeInTheDocument()
    expect(within(dialog).getByText('技能低语 · 私密')).toBeInTheDocument()
    expect(within(dialog).getByText('兵不血刃的调停官')).toBeInTheDocument()
    const save = within(dialog).getByRole('button', { name: '铭刻头衔与伤疤至人物志' })
    fireEvent.click(save)
    expect(await within(dialog).findByRole('button', { name: '✓ 已铭刻至人物志' })).toBeDisabled()
    expect(within(dialog).getByText('· 已铭刻')).toBeInTheDocument()
    expect(gameApi.commemorateChronicle).toHaveBeenCalledExactlyOnceWith('session-1')
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭编年史' }))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('draws and downloads a 2x PNG with content taken from the visible snapshot', async () => {
    gameApi.getChronicle.mockResolvedValue(chronicle)
    const ctx = {
      scale: vi.fn(), measureText: text => ({ width: Array.from(text).length * 20 }),
      createLinearGradient: () => ({ addColorStop: vi.fn() }),
      fillText: vi.fn(), fillRect: vi.fn(), strokeRect: vi.fn(), stroke: vi.fn(),
      beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(),
    }
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx)
    const toBlob = vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation(function (resolve) {
      expect(this.width).toBe(1680)
      expect(this.height).toBeGreaterThan(900)
      resolve(new Blob(['PNG'], { type: 'image/png' }))
    })
    render(<SessionChronicleModal sessionId="session-1" onClose={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: '导出暗金画报 PNG' }))
    await waitFor(() => expect(downloadBlob).toHaveBeenCalledWith(expect.any(Blob), '灰灯矿井-编年史.png'))
    expect(toBlob).toHaveBeenCalledWith(expect.any(Function), 'image/png')
    expect(ctx.scale).toHaveBeenCalledWith(2, 2)
    expect(ctx.fillText).toHaveBeenCalledWith('盗匪放下武器。', expect.any(Number), expect.any(Number))
  })
})
