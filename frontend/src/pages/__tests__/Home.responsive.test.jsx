import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'

const {
  modulesListMock,
  starterMock,
  moduleDeleteMock,
  moduleUploadMock,
  moduleGetMock,
  sessionsListMock,
  sessionDeleteMock,
  getTutorialProgressMock,
} = vi.hoisted(() => ({
  modulesListMock: vi.fn(),
  starterMock: vi.fn(),
  moduleDeleteMock: vi.fn(),
  moduleUploadMock: vi.fn(),
  moduleGetMock: vi.fn(),
  sessionsListMock: vi.fn(),
  sessionDeleteMock: vi.fn(),
  getTutorialProgressMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  modulesApi: {
    list: modulesListMock,
    starter: starterMock,
    upload: moduleUploadMock,
    get: moduleGetMock,
    delete: moduleDeleteMock,
  },
  gameApi: {
    listSessions: sessionsListMock,
    deleteSession: sessionDeleteMock,
  },
}))

vi.mock('../../hooks/useUser', async importOriginal => ({
  ...(await importOriginal()),
  useUser: () => ({ displayName: 'Test Player' }),
}))

vi.mock('../../components/Tutorial', () => ({
  TutorialEntryCard: ({ onOpen }) => (
    <button type="button" className="tutorial-entry-card" onClick={onOpen}>
      Tutorial entry
    </button>
  ),
  TutorialHost: ({ open }) => open ? <div data-testid="tutorial-host" /> : null,
}))

vi.mock('../../utils/tutorialProgress', () => ({
  getTutorialProgress: getTutorialProgressMock,
}))

vi.mock('../../api/moduleArt', () => ({ moduleArtApi: { capabilities: vi.fn() } }))
import { moduleArtApi } from '../../api/moduleArt'

import Home from '../Home'

function renderHome() {
  return render(
    <MemoryRouter>
      <Home />
      <RouteProbe />
    </MemoryRouter>
  )
}

function RouteProbe() {
  const location = useLocation()
  return <output data-testid="route-probe">{location.pathname}{location.state?.entryMode ? ':' + location.state.entryMode : ''}</output>
}

describe('Home responsive shell', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    moduleArtApi.capabilities.mockResolvedValue({ enabled: false })
    localStorage.setItem('tutorial_seen', '1')
    localStorage.removeItem('token')
    localStorage.removeItem('user')
    sessionStorage.clear()
    getTutorialProgressMock.mockReturnValue(4)
    moduleDeleteMock.mockResolvedValue({})
    sessionDeleteMock.mockResolvedValue({})
    modulesListMock.mockResolvedValue([
      {
        id: 'module-1',
        name: 'Road to Candlekeep With An Exceptionally Long Module Name',
        setting: 'A coastal road, a locked archive, and far too many rumors.',
        parse_status: 'done',
        level_min: 1,
        level_max: 3,
        recommended_party_size: 4,
      },
      {
        id: 'module-2',
        name: 'Parsing Module',
        setting: 'Still being prepared.',
        parse_status: 'processing',
      },
    ])
    sessionsListMock.mockResolvedValue([
      {
        id: 'session-1',
        save_name: 'A very long save name that should wrap cleanly across narrow home cards',
        player_name: 'Mira',
        player_race: 'Human',
        player_class: 'Wizard',
        module_name: 'Road to Candlekeep',
        is_multiplayer: true,
        room_code: '123456',
        combat_active: true,
        updated_at: '2026-06-02T10:20:30Z',
      },
    ])
  })

  it('lets a fresh account start a private adventure and retry a failed copy', async () => {
    modulesListMock.mockResolvedValue([])
    sessionsListMock.mockResolvedValue([])
    starterMock.mockRejectedValueOnce(new Error('连接中断')).mockResolvedValue({ id: 'starter-1' })
    renderHome()
    fireEvent.click(await screen.findByRole('button', { name: '开始入门冒险' }))
    expect(await screen.findByText('连接中断')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '开始入门冒险' }))
    await waitFor(() => expect(screen.getByTestId('route-probe')).toHaveTextContent('/setup/starter-1'))
    expect(starterMock).toHaveBeenCalledTimes(2)
    cleanup()
  })

  it('renders the module hub with responsive page, header, tabs, and card actions', async () => {
    const { container } = renderHome()

    await screen.findByText('Road to Candlekeep With An Exceptionally Long Module Name')

    expect(modulesListMock).toHaveBeenCalledTimes(1)
    expect(sessionsListMock).toHaveBeenCalledTimes(1)

    expect(container.querySelector('.home-page')).toBeInTheDocument()
    expect(container.querySelector('.home-header')).toBeInTheDocument()
    expect(container.querySelector('.home-header-actions')).toBeInTheDocument()
    expect(container.querySelector('.home-tutorial-complete')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重温教程' })).toHaveClass('home-tutorial-replay')
    const tabs = screen.getByRole('tablist', { name: '大厅内容' })
    expect(tabs).toHaveClass('home-tabs')
    expect(within(tabs).getAllByRole('tab')).toHaveLength(2)
    expect(within(tabs).getByRole('tab', { name: '✦ 模组库' })).toHaveAttribute('data-active', 'true')
    expect(within(tabs).getByRole('tab', { name: '❦ 存档档案' })).toHaveAttribute('data-active', 'false')
    const upload = screen.getByRole('button', { name: '上传新模组' })
    expect(upload).toHaveClass('home-upload-panel')
    expect(upload.querySelector('.home-upload-input')).toBeInTheDocument()
    expect(upload.querySelector('.home-upload-icon')).toHaveTextContent('✦')
    expect(upload.querySelector('.home-upload-title')).toHaveTextContent('点击上传新模组')
    expect(upload.querySelector('.home-upload-formats')).toHaveTextContent('支持 PDF · DOCX · Markdown · TXT')
    expect(container.querySelector('.home-module-grid')).toBeInTheDocument()
    expect(container.querySelectorAll('.home-module-card')).toHaveLength(2)
    const featuredCard = container.querySelector('.home-module-card.is-featured')
    expect(featuredCard).toBeInTheDocument()
    expect(featuredCard).toHaveAttribute('data-ready', 'true')
    expect(featuredCard.querySelector('.home-module-featured-tag')).toHaveTextContent('最近加入')
    expect(featuredCard.querySelector('.home-module-cover img')).toHaveAttribute('alt', '')
    expect(featuredCard.querySelector('.home-module-title')).toHaveTextContent('Road to Candlekeep With An Exceptionally Long Module Name')
    expect(featuredCard.querySelector('.home-module-setting')).toHaveTextContent('先准备你的角色')
    expect(screen.queryByText('A coastal road, a locked archive, and far too many rumors.')).not.toBeInTheDocument()
    expect(featuredCard.querySelector('.home-module-meta')).toBeInTheDocument()
    expect(featuredCard.querySelectorAll('.home-module-tag')).toHaveLength(2)
    expect(container.querySelector('.home-card-actions')).toBeInTheDocument()
    expect(featuredCard.querySelector('.home-module-delete')).toHaveClass('btn-ghost')
    const processingCard = container.querySelector('.home-module-card[data-ready="false"]')
    expect(processingCard).toBeInTheDocument()
    expect(processingCard.querySelector('.home-status-badge')).toHaveAttribute('data-processing', 'true')

    cleanup()
  })

  it('switches to saves with responsive save cards and wrapping metadata', async () => {
    const { container } = renderHome()

    await screen.findByText('Road to Candlekeep With An Exceptionally Long Module Name')
    const tabs = screen.getByRole('tablist', { name: '大厅内容' })
    fireEvent.click(within(tabs).getByRole('tab', { name: '❦ 存档档案' }))

    await waitFor(() => {
      expect(screen.getByText('A very long save name that should wrap cleanly across narrow home cards')).toBeInTheDocument()
    })

    expect(within(tabs).getByRole('tab', { name: '✦ 模组库' })).toHaveAttribute('data-active', 'false')
    expect(within(tabs).getByRole('tab', { name: '❦ 存档档案' })).toHaveAttribute('data-active', 'true')
    expect(container.querySelector('.home-save-grid')).toBeInTheDocument()
    expect(container.querySelector('.home-save-card')).toBeInTheDocument()
    expect(container.querySelector('.home-save-title')).toBeInTheDocument()
    expect(container.querySelector('.home-save-subtitle')).toBeInTheDocument()
    expect(container.querySelector('.home-save-meta')).toBeInTheDocument()
    expect(container.querySelector('.home-save-room')).toBeInTheDocument()
    expect(container.querySelector('.home-save-status.combat')).toBeInTheDocument()
    expect(container.querySelector('.home-save-date')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '↩' })).toHaveClass('home-save-action')

    cleanup()
  })

  it('renders stable empty-state shells for modules and saves', async () => {
    modulesListMock.mockResolvedValue([])
    sessionsListMock.mockResolvedValue([])
    const { container } = renderHome()

    expect(await screen.findByRole('status', { name: '暂无模组' })).toHaveClass('home-empty-state')
    expect(screen.getByText('还没有模组，上传一个开始冒险吧')).toHaveClass('home-empty-text')

    fireEvent.click(screen.getByRole('tab', { name: '❦ 存档档案' }))
    expect(await screen.findByRole('status', { name: '暂无存档' })).toHaveClass('home-empty-state')
    expect(screen.getByText('还没有存档，选择一个模组开始冒险吧')).toHaveClass('home-empty-text')
    expect(container.querySelectorAll('.home-empty-icon')).toHaveLength(1)

    cleanup()
  })

  it('makes an imported JSON package playable immediately without polling', async () => {
    moduleUploadMock.mockResolvedValue({ id: 'authored', name: '雾港最后的灯火', status: 'done' })
    moduleGetMock.mockResolvedValue({ id: 'authored', name: '雾港最后的灯火', parse_status: 'done', level_min: 1, level_max: 2, recommended_party_size: 4 })
    renderHome()
    const picker = (await screen.findByRole('button', { name: '上传新模组' })).querySelector('input')
    expect(picker.accept).toContain('.json')
    const file = new File(['{}'], 'beacon.json', { type: 'application/json' })
    fireEvent.change(picker, { target: { files: [file] } })
    expect(await screen.findByText('雾港最后的灯火')).toBeInTheDocument()
    expect(moduleUploadMock).toHaveBeenCalledWith(file)
    expect(moduleGetMock).toHaveBeenCalledWith('authored')
    cleanup()
  })

  it.each([true, false])('uploads with the visible auto-art choice: %s', async enabled => {
    moduleArtApi.capabilities.mockResolvedValue({ enabled: true, max_images: 6, daily_limit: 24, attempts_today: 0 })
    moduleUploadMock.mockResolvedValue({ id: 'art-import', name: '配图测试', status: 'done' })
    moduleGetMock.mockResolvedValue({ id: 'art-import', name: '配图测试', parse_status: 'done' })
    renderHome()
    const option = await screen.findByRole('checkbox', { name: /上传后自动配图/ })
    expect(option).toBeChecked()
    if (!enabled) fireEvent.click(option)
    const picker = screen.getByRole('button', { name: '上传新模组' }).querySelector('input')
    const file = new File(['{}'], 'art.json', { type: 'application/json' })
    fireEvent.change(picker, { target: { files: [file] } })
    expect(await screen.findByText('配图测试')).toBeInTheDocument()
    expect(moduleUploadMock).toHaveBeenCalledWith(...(enabled ? [file, true] : [file]))
    cleanup()
  })

  it('opens the upload picker from click and keyboard activation', async () => {
    const clickSpy = vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(() => {})
    renderHome()

    const upload = await screen.findByRole('button', { name: '上传新模组' })
    fireEvent.click(upload)
    fireEvent.keyDown(upload, { key: 'Enter' })
    fireEvent.keyDown(upload, { key: ' ' })
    fireEvent.keyDown(upload, { key: 'Escape' })

    expect(clickSpy).toHaveBeenCalledTimes(3)
    clickSpy.mockRestore()
    cleanup()
  })

  it('confirms logout through the in-app confirmation dialog', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    localStorage.setItem('token', 'session-token')
    localStorage.setItem('user', JSON.stringify({ id: 'user-1' }))
    const { container } = renderHome()

    await screen.findByText('Road to Candlekeep With An Exceptionally Long Module Name')
    const logoutButton = container.querySelector('.home-header-actions .btn-ghost:last-child')
    fireEvent.click(logoutButton)

    const dialog = screen.getByRole('dialog', { name: '退出登录' })
    expect(dialog).toHaveClass('home-confirm-dialog')
    expect(screen.getByText('你将返回登录页，当前本地登录状态会被清除。')).toHaveAttribute('id', 'home-confirm-desc')
    expect(screen.getByRole('group', { name: '退出登录确认操作' })).toHaveClass('home-confirm-actions')
    expect(screen.getByRole('button', { name: '确认退出' })).toHaveClass('home-confirm-submit')
    expect(confirmSpy).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '取消' }))

    expect(screen.queryByRole('dialog', { name: '退出登录' })).not.toBeInTheDocument()
    expect(localStorage.getItem('token')).toBe('session-token')
    expect(localStorage.getItem('user')).toBe(JSON.stringify({ id: 'user-1' }))

    const journal = 'combat-reaction:user-1:campaign:combat'
    sessionStorage.setItem(journal, 'pending')
    fireEvent.click(logoutButton)
    fireEvent.click(screen.getByRole('button', { name: '确认退出' }))

    expect(localStorage.getItem('token')).toBeNull()
    expect(localStorage.getItem('user')).toBeNull()
    expect(sessionStorage.getItem(journal)).toBeNull()
    expect(confirmSpy).not.toHaveBeenCalled()

    confirmSpy.mockRestore()
    cleanup()
  })

  it('cancels module delete from the in-app confirmation dialog', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    const { container } = renderHome()

    await screen.findByText('Road to Candlekeep With An Exceptionally Long Module Name')
    fireEvent.click(container.querySelector('.home-module-delete'))

    const dialog = screen.getByRole('dialog', { name: '删除模组' })
    expect(dialog).toHaveClass('home-confirm-dialog')
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(screen.getByText('删除后需要重新上传并解析这个模组。')).toHaveAttribute('id', 'home-confirm-desc')
    expect(screen.getByRole('group', { name: '删除确认操作' })).toHaveClass('home-confirm-actions')
    expect(moduleDeleteMock).not.toHaveBeenCalled()
    expect(confirmSpy).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '取消' }))

    expect(screen.queryByRole('dialog', { name: '删除模组' })).not.toBeInTheDocument()
    expect(moduleDeleteMock).not.toHaveBeenCalled()

    confirmSpy.mockRestore()
    cleanup()
  })

  it('renders module delete failures inline without using a browser alert', async () => {
    moduleDeleteMock.mockRejectedValueOnce(new Error('Module delete failed'))
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    const { container } = renderHome()

    await screen.findByText('Road to Candlekeep With An Exceptionally Long Module Name')
    fireEvent.click(container.querySelector('.home-module-delete'))
    expect(moduleDeleteMock).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog', { name: '删除模组' })).toHaveClass('home-confirm-dialog')
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }))

    expect(moduleDeleteMock).toHaveBeenCalledWith('module-1')
    const actionError = await screen.findByRole('alert')
    expect(actionError).toHaveClass('home-action-error')
    expect(actionError).toHaveTextContent('Module delete failed')
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(alertSpy).not.toHaveBeenCalled()

    confirmSpy.mockRestore()
    alertSpy.mockRestore()
    cleanup()
  })

  it('renders save delete failures inline without using a browser alert', async () => {
    sessionsListMock.mockResolvedValue([
      {
        id: 'session-delete',
        save_name: 'Solo delete save',
        player_name: 'Mira',
        player_race: 'Human',
        player_class: 'Wizard',
        module_name: 'Road to Candlekeep',
        is_multiplayer: false,
        combat_active: false,
        updated_at: '2026-06-02T10:20:30Z',
      },
    ])
    sessionDeleteMock.mockRejectedValueOnce(new Error('Session delete failed'))
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
    const { container } = renderHome()

    await screen.findByText('Road to Candlekeep With An Exceptionally Long Module Name')
    fireEvent.click(screen.getAllByRole('tab')[1])
    await screen.findByText('Solo delete save')
    fireEvent.click(container.querySelector('.home-save-action'))
    expect(sessionDeleteMock).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog', { name: '删除存档' })).toHaveClass('home-confirm-dialog')
    expect(screen.getByText('删除后无法恢复这个冒险进度。')).toHaveAttribute('id', 'home-confirm-desc')
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }))

    expect(sessionDeleteMock).toHaveBeenCalledWith('session-delete')
    const actionError = await screen.findByRole('alert')
    expect(actionError).toHaveClass('home-action-error')
    expect(actionError).toHaveTextContent('Session delete failed')
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(alertSpy).not.toHaveBeenCalled()

    confirmSpy.mockRestore()
    alertSpy.mockRestore()
    cleanup()
  })

  it('distinguishes failed loading from an empty library and recovers on retry', async () => {
    modulesListMock.mockRejectedValueOnce(new Error('offline'))
    renderHome()
    expect(await screen.findByRole('alert')).toHaveTextContent('冒险列表暂时没有读到')
    expect(screen.queryByRole('status', { name: '暂无模组' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新读取' }))
    expect(await screen.findByText('Road to Candlekeep With An Exceptionally Long Module Name')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    cleanup()
  })

  it.each([
    [{ is_multiplayer: true, combat_active: false }, '/room/resume'],
    [{ is_multiplayer: false, combat_active: true }, '/combat/resume'],
    [{ is_multiplayer: false, combat_active: false }, '/adventure/resume'],
  ])('continues the recent save at its appropriate entry: %j', async (state, route) => {
    sessionsListMock.mockResolvedValue([{ id: 'resume', module_name: 'Recently played', ...state }])
    renderHome()
    fireEvent.click(await screen.findByRole('button', { name: /继续最近冒险/ }))
    expect(screen.getByTestId('route-probe')).toHaveTextContent(route)
    cleanup()
  })

  it('provides a direct join entry and an explicit module start button', async () => {
    renderHome()
    const start = await screen.findByRole('button', { name: /开始冒险：Road to Candlekeep/ })
    fireEvent.click(start)
    expect(screen.getByTestId('route-probe')).toHaveTextContent('/setup/module-1')
    fireEvent.click(screen.getByRole('button', { name: '加入朋友的房间' }))
    expect(screen.getByTestId('route-probe')).toHaveTextContent('/lobby:join')
    cleanup()
  })
})
