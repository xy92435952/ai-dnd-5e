import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import ModuleStudio from '../ModuleStudio'
import { modulesApi } from '../../api/client'
import { downloadBlob } from '../../utils/downloadBlob'

vi.mock('../../api/client', () => ({ modulesApi: { compileStudio: vi.fn(), publishStudio: vi.fn() } }))
vi.mock('../../utils/downloadBlob', async importOriginal => ({
  ...await importOriginal(), downloadBlob: vi.fn(),
}))

const modulePackage = { format: 'ai-dnd-5e.module', schema_version: 1, name: '灰灯矿井' }
const topology = {
  scenes: [
    { id: 'entrance', name: '矿门', has_combat: false, whisper_skills: ['perception'], prop_kinds: [], npc_names: ['老矿工'] },
    { id: 'seal', name: '封印台', has_combat: true, whisper_skills: ['history'], prop_kinds: ['chandelier'], npc_names: [] },
  ],
  edges: [{ source: 'entrance', target: 'seal' }],
  crisis_events: [{ id: 'crisis', due_minute: 15, description: '出口将在此时关闭。' }],
  clue_layers: { party_count: 2, dm_count: 1 }, monster_count: 1, reward_count: 1,
}

function renderStudio() {
  return render(<MemoryRouter initialEntries={['/studio']}>
    <Routes>
      <Route path="/studio" element={<ModuleStudio />} />
      <Route path="/setup/:moduleId" element={<p>新模组建角</p>} />
    </Routes>
  </MemoryRouter>)
}

describe('ModuleStudio', () => {
  it('compiles the example, displays the topology, exports the package, and publishes into setup', async () => {
    modulesApi.compileStudio.mockResolvedValue({ module_package: modulePackage, topology })
    modulesApi.publishStudio.mockResolvedValue({ id: 'published-1', status: 'done' })
    renderStudio()
    fireEvent.click(screen.getByRole('button', { name: '载入示例大纲' }))
    expect(screen.getByLabelText('模组标题')).toHaveValue('灰灯矿井')
    fireEvent.click(screen.getByRole('button', { name: '编译可执行模组包' }))
    const preview = within(screen.getByRole('region', { name: '场景拓扑与契约' }))
    expect(await preview.findByText('↓ 通往 封印台')).toBeInTheDocument()
    expect(preview.getByText('察觉')).toBeInTheDocument()
    expect(preview.getByText('吊灯')).toBeInTheDocument()
    expect(preview.getByText('老矿工')).toBeInTheDocument()
    expect(preview.getByText('第 15 分钟')).toBeInTheDocument()
    expect(preview.getByText('DM 暗线')).toBeInTheDocument()
    expect(modulesApi.compileStudio).toHaveBeenCalledWith(expect.objectContaining({
      name: '灰灯矿井', level_min: 1, level_max: 3, recommended_party_size: 4, battlefield_theme: 'mine',
    }))
    fireEvent.click(preview.getByRole('button', { name: '导出 .module.json' }))
    expect(downloadBlob).toHaveBeenCalledWith(expect.any(Blob), '灰灯矿井.module.json')
    fireEvent.click(preview.getByRole('button', { name: '发布到模组库并立即开团' }))
    expect(await screen.findByText('新模组建角')).toBeInTheDocument()
    expect(modulesApi.publishStudio).toHaveBeenCalledWith(modulePackage)
  })

  it('requires recompilation after editing the input', async () => {
    renderStudio()
    fireEvent.click(screen.getByRole('button', { name: '载入示例大纲' }))
    fireEvent.click(screen.getByRole('button', { name: '编译可执行模组包' }))
    expect(await screen.findByText('↓ 通往 封印台')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('模组标题'), { target: { value: '新的矿井' } })
    await waitFor(() => expect(screen.queryByRole('button', { name: '发布到模组库并立即开团' })).not.toBeInTheDocument())
  })
})
