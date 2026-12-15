import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within, act } from '@testing-library/react'
import CharacterAppearanceEditor from '../CharacterAppearanceEditor'
import CharacterAppearanceSettings from '../CharacterAppearanceSettings'
import { CHARACTER_ART, ART_RACES, defaultPortrait, portraitAsset } from '../../utils/characterArt'
import { charactersApi } from '../../api/client'

vi.mock('../../api/client', () => ({ charactersApi: {
  miniatureLibrary: vi.fn(), uploadMiniature: vi.fn(), deleteMiniature: vi.fn(),
  uploadPortrait: vi.fn(), portraitBlob: vi.fn(), portraitLibrary: vi.fn(),
  updateAppearance: vi.fn(), get: vi.fn(), deletePortrait: vi.fn(),
} }))
vi.mock('../PortraitGenerator', () => ({ default: () => null }))
afterEach(() => { cleanup(); vi.clearAllMocks() })

function Editor({ change = () => {} }) {
  const [value, setValue] = useState({ name: 'Aria', char_class: 'Fighter', gender: 'unspecified', portrait: defaultPortrait() })
  return <CharacterAppearanceEditor value={value} onChange={next => { setValue(next); change(next) }} />
}

describe('character appearance', () => {
  it('configures all 30 sculpts without WebGL and clears the binding for standees', () => {
    const change = vi.fn()
    render(<Editor change={change} />)
    fireEvent.click(screen.getByText('✦ 棋子铸造工坊'))
    expect(screen.getByText(/当前设备无法预览/)).toBeVisible()
    fireEvent.click(screen.getByText('内置雕像'))
    const preset = screen.getByLabelText('雕像预设')
    expect(preset.options).toHaveLength(30)
    fireEvent.change(preset, { target: { value: 'wizard' } })
    fireEvent.click(screen.getByText('暗金古铜'))
    fireEvent.change(screen.getByLabelText('棋子尺寸'), { target: { value: '1.25' } })
    fireEvent.change(screen.getByLabelText('正面校准'), { target: { value: '-41' } })
    expect(change.mock.lastCall[0].miniature).toEqual({ source: 'preset', preset_id: 'wizard',
      asset_id: null, finish: 'brass', scale: 1.25, facing_deg: -41 })
    fireEvent.click(screen.getByText('2.5D 立牌'))
    expect(change.mock.lastCall[0].miniature).toMatchObject({ source: 'standee', preset_id: null, asset_id: null })
    expect(charactersApi.miniatureLibrary).not.toHaveBeenCalled()
  })

  it('uploads from the sheet, manages the library and saves the bound finish', async () => {
    const saved = vi.fn()
    charactersApi.miniatureLibrary.mockResolvedValue([{ asset_id: 'old', label: '旧棋子', triangle_count: 2 }])
    charactersApi.uploadMiniature.mockResolvedValue({ asset_id: 'new', label: '星术师', triangle_count: 3 })
    charactersApi.updateAppearance.mockResolvedValue({ appearance_revision: 9 })
    render(<CharacterAppearanceSettings character={{ id: 'hero', char_class: 'Bard', appearance_revision: 8,
      portrait: defaultPortrait() }} onSaved={saved} />)
    for (const title of ['编辑性别与形象', '✦ 棋子铸造工坊', '我的 GLB']) fireEvent.click(screen.getByText(title))
    fireEvent.click(await screen.findByText('旧棋子 · 2 面'))
    expect(screen.getByText('删除')).toBeDisabled()
    const input = screen.getByLabelText('上传自设 GLB')
    fireEvent.change(input, { target: { files: [new File(['x'], 'art.png')] } })
    expect(await screen.findByText('请选择 .glb 文件')).toBeVisible()
    expect(charactersApi.uploadMiniature).not.toHaveBeenCalled()
    const json = new TextEncoder().encode('{"asset":{"version":"2.0"},"meshes":[{}]}')
    const bytes = new ArrayBuffer(json.length + 20)
    new Uint32Array(bytes, 0, 5).set([0x46546c67, 2, bytes.byteLength, json.length, 0x4e4f534a])
    new Uint8Array(bytes, 20).set(json)
    const file = new File([bytes], 'star.glb')
    Object.defineProperty(file, 'arrayBuffer', { value: async () => bytes })
    fireEvent.drop(input.parentElement, { dataTransfer: { files: [file] } })
    expect(await screen.findByText('星术师 · 3 面')).toHaveAttribute('aria-pressed', 'true')
    expect(charactersApi.uploadMiniature).toHaveBeenCalledWith(file, expect.any(AbortSignal))
    fireEvent.click(screen.getAllByText('删除').find(button => !button.disabled))
    fireEvent.click(screen.getByText('确认删除'))
    await waitFor(() => expect(screen.queryByText('旧棋子 · 2 面')).not.toBeInTheDocument())
    expect(charactersApi.deleteMiniature).toHaveBeenCalledWith('old', expect.any(AbortSignal))
    fireEvent.click(screen.getByText('旧化象牙石膏'))
    fireEvent.click(screen.getByText('保存角色形象'))
    await waitFor(() => expect(saved).toHaveBeenCalledWith({ appearance_revision: 9 }))
    expect(charactersApi.updateAppearance).toHaveBeenCalledWith('hero', expect.objectContaining({
      expected_appearance_revision: 8, miniature: expect.objectContaining({
        source: 'upload', asset_id: 'new', preset_id: null, finish: 'ivory',
      }),
    }))
  })

  it('keeps the local picker enabled while the remote library is waiting', async () => {
    let finish
    charactersApi.portraitLibrary.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    render(<Editor />)
    fireEvent.click(screen.getByText('打开已上传图库'))
    expect(screen.getByText('正在读取图库…')).toBeDisabled()
    expect(screen.getByText('选择本地图片')).toBeEnabled()
    const input = screen.getByLabelText('导入自设')
    expect(input).toBeEnabled()
    const click = vi.spyOn(input, 'click').mockImplementation(() => {})
    fireEvent.click(screen.getByText('选择本地图片'))
    expect(click).toHaveBeenCalledOnce()
    expect(charactersApi.uploadPortrait).not.toHaveBeenCalled()
    fireEvent.change(input, { target: { files: [] } })
    expect(screen.getByText('选择本地图片')).toBeEnabled()
    await act(async () => finish([]))
    click.mockRestore()
  })
  it('lets an interrupted upload release the editor without changing the selected art', async () => {
    charactersApi.uploadPortrait.mockImplementation((file, signal) => new Promise((resolve, reject) => {
      signal.addEventListener('abort', () => reject(new Error('cancelled')))
    }))
    render(<Editor />)
    fireEvent.click(screen.getByRole('button', { name: '战士 · 女性' }))
    fireEvent.change(screen.getByLabelText('导入自设'), { target: { files: [new File(['x'], 'hero.png', { type: 'image/png' })] } })
    expect(screen.getByText('选择本地图片')).toBeDisabled()
    fireEvent.click(screen.getByText('取消等待'))
    await waitFor(() => expect(screen.getByText('选择本地图片')).toBeEnabled())
    expect(screen.getByRole('button', { name: '战士 · 女性' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('alert')).toHaveTextContent('已取消等待')
  })
  it('binds preset gender and updates automatic art without guessing old characters', () => {
    expect(portraitAsset({ name: 'Mira', char_class: 'Fighter' })).toBeNull()
    expect(portraitAsset(null)).toBeNull()
    expect(portraitAsset({ char_class: 'Paladin', gender: 'female' })?.id).toBe('paladin-female-v1')
    const change = vi.fn()
    render(<Editor change={change} />)
    fireEvent.change(screen.getByLabelText('角色性别'), { target: { value: 'female' } })
    expect(screen.getByRole('button', { name: '战士 · 女性' })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.change(screen.getByLabelText('浏览职业'), { target: { value: 'wizard' } })
    fireEvent.click(screen.getByRole('button', { name: '法师 · 男性' }))
    expect(screen.getByLabelText('角色性别')).toHaveValue('male')
    expect(change.mock.lastCall[0].char_class).toBe('Fighter')
    fireEvent.change(screen.getByLabelText('角色性别'), { target: { value: 'female' } })
    expect(change.mock.lastCall[0].portrait.source).toBe('auto')
    fireEvent.change(screen.getByLabelText('浏览职业'), { target: { value: 'current' } })
    expect(screen.getByRole('button', { name: '战士 · 女性' })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.change(screen.getByLabelText('垂直位置'), { target: { value: '0.4' } })
    expect(change.mock.lastCall[0].portrait.crop.y).toBe(.4)
    expect(screen.getByAltText('头像裁切预览').style.objectPosition).toBe('50% 40%')
  })
  it('browses the complete human pack without changing the character until an image is chosen', () => {
    const change = vi.fn()
    render(<Editor change={change} />)
    const gallery = screen.getByLabelText('内置立绘')
    expect(within(gallery).getAllByRole('button')).toHaveLength(Math.min(8, CHARACTER_ART.filter(asset => asset.class === 'fighter').length))
    fireEvent.change(screen.getByLabelText('浏览种族'), { target: { value: 'human' } })
    expect(within(gallery).getAllByRole('button')).toHaveLength(2)
    fireEvent.change(screen.getByLabelText('浏览职业'), { target: { value: 'all' } })
    const labels = new Set()
    for (let page = 0; page < 3; page++) {
      within(gallery).getAllByRole('button').forEach(button => labels.add(button.getAttribute('aria-label')))
      if (page < 2) fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    }
    expect(labels.size).toBe(24)
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('浏览形象'), { target: { value: 'female' } })
    expect(screen.getByText('第 1 / 2 页')).toBeInTheDocument()
    expect(within(gallery).getAllByRole('button').every(button => button.getAttribute('aria-label').endsWith('女性'))).toBe(true)
    expect(change).not.toHaveBeenCalled()
    fireEvent.change(screen.getByLabelText('浏览职业'), { target: { value: 'warlock' } })
    fireEvent.click(screen.getByRole('button', { name: '邪术师 · 女性' }))
    expect(change.mock.lastCall[0]).toMatchObject({ char_class: 'Fighter', gender: 'female', portrait: { asset_id: 'warlock-female-v1' } })
  })
  it('keeps an existing selection when upload fails and reports the error', async () => {
    charactersApi.uploadPortrait.mockRejectedValue(new Error('图片无法读取'))
    render(<Editor />)
    fireEvent.click(screen.getByRole('button', { name: '战士 · 女性' }))
    fireEvent.change(screen.getByLabelText('导入自设'), { target: { files: [new File(['bad'], 'bad.png', { type: 'image/png' })] } })
    expect(await screen.findByRole('alert')).toHaveTextContent('图片无法读取')
    expect(screen.getByRole('button', { name: '战士 · 女性' })).toHaveAttribute('aria-pressed', 'true')
  })
  it('preserves custom identity and saves a persistent upload id and crop', async () => {
    const aid = '11111111-1111-4111-8111-111111111111'
    charactersApi.uploadPortrait.mockResolvedValue({ asset_id: aid })
    charactersApi.portraitBlob.mockResolvedValue(new Blob(['image'], { type: 'image/webp' }))
    const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:portrait')
    const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const saved = vi.fn()
    charactersApi.updateAppearance.mockResolvedValue({ id: 'hero', appearance_revision: 5 })
    render(<CharacterAppearanceSettings character={{ id: 'hero', char_class: 'Fighter', gender: 'custom', gender_label: '流动', appearance_revision: 4 }} onSaved={saved} />)
    fireEvent.click(screen.getByText('编辑性别与形象'))
    fireEvent.change(screen.getByLabelText('导入自设'), { target: { files: [new File(['image'], 'hero.png', { type: 'image/png' })] } })
    await waitFor(() => expect(screen.getByText('保存角色形象')).toBeEnabled())
    expect(screen.getByLabelText('自定义性别')).toHaveValue('流动')
    await waitFor(() => expect(create).toHaveBeenCalled())
    fireEvent.change(screen.getByLabelText('放大'), { target: { value: '1.8' } })
    fireEvent.click(screen.getByText('保存角色形象'))
    await waitFor(() => expect(saved).toHaveBeenCalled())
    expect(charactersApi.updateAppearance).toHaveBeenCalledWith('hero', expect.objectContaining({
      gender: 'custom', gender_label: '流动', expected_appearance_revision: 4,
      portrait: expect.objectContaining({ source: 'upload', asset_id: aid, crop: expect.objectContaining({ zoom: 1.8 }) }),
    }))
    expect(revoke).toHaveBeenCalled()
    create.mockRestore(); revoke.mockRestore()
  })
  it('keeps the draft on a stale save and allows reloading authoritative appearance', async () => {
    charactersApi.updateAppearance.mockRejectedValue(new Error('角色外观已在另一处修改'))
    charactersApi.get.mockResolvedValue({ id: 'hero', gender: 'female', appearance_revision: 2, portrait: defaultPortrait() })
    render(<CharacterAppearanceSettings character={{ id: 'hero', portrait: defaultPortrait() }} onSaved={vi.fn()} />)
    fireEvent.click(screen.getByText('编辑性别与形象'))
    fireEvent.click(screen.getByText('保存角色形象'))
    expect(await screen.findByRole('status')).toHaveTextContent('角色外观已在另一处修改')
    fireEvent.click(screen.getByText('重新加载外观'))
    await waitFor(() => expect(screen.getByLabelText('角色性别')).toHaveValue('female'))
  })
})

it('automatically prefers matching elf art and lets the user browse race without changing identity', () => {
  expect(portraitAsset({race:'精灵',char_class:'Fighter',gender:'female'}).id).toBe('elf-fighter-female-v1')
  expect(portraitAsset({race:'Elf',char_class:'Fighter',gender:'male'}).id).toBe('elf-fighter-male-v1')
  expect(portraitAsset({race:'Unsupported custom race',char_class:'Cleric',gender:'male'}).id).toBe('cleric-male-v1')
  const change = vi.fn()
  render(<Editor change={change} />)
  fireEvent.change(screen.getByLabelText('浏览种族'), { target: { value: 'elf' } })
  expect(within(screen.getByLabelText('内置立绘')).getAllByRole('button')).toHaveLength(2)
  expect(change).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', {name:'战士 · 女性 · 精灵'}))
  expect(change).toHaveBeenCalledWith(expect.objectContaining({gender:'female', portrait:expect.objectContaining({asset_id:'elf-fighter-female-v1'})}))
})

it.each(CHARACTER_ART.filter(asset => asset.race !== 'human'))('automatically matches and selects $id without changing race or class', asset => {
  expect(portraitAsset({race:ART_RACES[asset.race], char_class:asset.class, gender:asset.gender}).id).toBe(asset.id)
  const change = vi.fn()
  render(<Editor change={change} />)
  fireEvent.change(screen.getByLabelText('浏览种族'), {target:{value:asset.race}})
  fireEvent.change(screen.getByLabelText('浏览职业'), {target:{value:asset.class}})
  fireEvent.click(screen.getByRole('button', {name:asset.label}))
  expect(change.mock.lastCall[0]).toMatchObject({char_class:'Fighter', gender:asset.gender, portrait:{asset_id:asset.id}})
  expect(change.mock.lastCall[0].race).toBeUndefined()
})
