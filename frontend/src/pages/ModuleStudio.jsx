import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { modulesApi } from '../api/client'
import { downloadBlob, filenameStem } from '../utils/downloadBlob'
import '../styles/module-studio.css'

const EXAMPLE = `# 灰灯矿井
## 封门前的证人
矿井停工三日。门外的矿工说，井下仍有人敲打铁轨。
- NPC：老矿工雷曼
- 公开线索：铁轨上的泥印来自昨夜。
- DM 暗线：有人故意熄灭运矿灯，把巡队引向空坑。
- 被动低语：察觉 DC 12：第二次敲击来自墙后。

## 下沉轨道
轨道尽头传来劫掠者的争吵。路障之后有一条狭窄侧道。
- 危机时钟：15 分钟后，运矿门完全关闭。
- 战斗：哥布林伏击
- 物件：油桶、木掩体

## 封印台
石室的铜铃开始摇晃，石台上的裂纹显露封印走向。
- 战斗：骷髅守卫
- 物件：警钟、吊灯
- 奖励：矿工公会的谢礼`

const THEMES = { dungeon: '幽暗地城', mine: '废弃矿道', forest: '月下林地', ruins: '古代遗迹' }
const SKILLS = {
  insight: '洞悉', perception: '察觉', investigation: '调查', arcana: '奥秘', religion: '宗教',
  history: '历史', nature: '自然', survival: '求生', medicine: '医药',
}
const PROPS = { brazier: '火盆', chandelier: '吊灯', oil_barrel: '油桶', barricade: '木掩体', alarm_bell: '警钟' }
const INITIAL = {
  name: '', outline_text: '', tone: '暗黑悬疑奇幻', level_min: 1, level_max: 3,
  recommended_party_size: 4, battlefield_theme: 'dungeon',
}

function Topology({ topology, modulePackage }) {
  const names = new Map(topology.scenes.map(scene => [scene.id, scene.name]))
  return (
    <>
      <ol className="studio-topology">
        {topology.scenes.map(scene => {
          const exits = topology.edges.filter(edge => edge.source === scene.id)
          return (
            <li key={scene.id}>
              <article className="studio-scene">
                <h3>{scene.name}</h3>
                {scene.has_combat && <span className="studio-combat-tag">怪物遭遇</span>}
                <dl>
                  <div><dt>被动低语</dt><dd>{scene.whisper_skills.map(key => SKILLS[key] || key).join('、') || '—'}</dd></div>
                  <div><dt>战场物件</dt><dd>{scene.prop_kinds.map(key => PROPS[key] || key).join('、') || '—'}</dd></div>
                  <div><dt>NPC</dt><dd>{scene.npc_names.join('、') || '—'}</dd></div>
                </dl>
              </article>
              {exits.length > 0 && <div className="studio-scene-edge">↓ 通往 {exits.map(edge => names.get(edge.target)).join('、')}</div>}
            </li>
          )
        })}
      </ol>
      <section className="studio-audit">
        <div>
          <h3>危机时钟</h3>
          <ol className="studio-clock">
            {topology.crisis_events.map(event => <li key={event.id}>
              <strong>第 {event.due_minute} 分钟</strong> {event.description}
            </li>)}
          </ol>
        </div>
        <div>
          <h3>契约检查</h3>
          <dl>
            <div><dt>公开线索</dt><dd>{topology.clue_layers.party_count}</dd></div>
            <div><dt>DM 暗线</dt><dd>{topology.clue_layers.dm_count}</dd></div>
            <div><dt>怪物数据</dt><dd>{topology.monster_count}</dd></div>
            <div><dt>奖励</dt><dd>{topology.reward_count}</dd></div>
          </dl>
        </div>
      </section>
      <details className="studio-json">
        <summary>查看模组包 JSON</summary>
        <pre>{JSON.stringify(modulePackage, null, 2)}</pre>
      </details>
    </>
  )
}

export default function ModuleStudio() {
  const navigate = useNavigate()
  const [form, setForm] = useState(INITIAL)
  const [compiled, setCompiled] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const modulePackage = compiled?.module_package
  const update = (key, value) => {
    setForm(previous => ({ ...previous, [key]: value }))
    setCompiled(null)
    setError('')
  }

  async function compile(event) {
    event.preventDefault()
    if (busy) return
    if (Number(form.level_min) > Number(form.level_max)) {
      setError('最低等级须小于或等于最高等级。')
      return
    }
    setError('')
    setCompiled(null)
    setBusy('compile')
    try {
      setCompiled(await modulesApi.compileStudio({
        ...form, level_min: Number(form.level_min), level_max: Number(form.level_max),
        recommended_party_size: Number(form.recommended_party_size),
      }))
    } catch (err) {
      setError(err.message || '模组编译失败。')
    } finally {
      setBusy('')
    }
  }

  async function publish() {
    if (!modulePackage || busy) return
    setBusy('publish')
    setError('')
    try {
      const result = await modulesApi.publishStudio(modulePackage)
      navigate(`/setup/${result.id}`)
    } catch (err) {
      setError(err.message || '模组发布失败。')
    } finally {
      setBusy('')
    }
  }

  return (
    <main className="module-studio">
      <header className="studio-masthead">
        <Link to="/" className="btn-ghost">← 冒险者大厅</Link>
        <div>
          <h1>模组造物主工坊</h1>
          <p>用 Markdown 或文字大纲制作可直接开团的 5e 模组。</p>
        </div>
      </header>
      {error && <p className="studio-error" role="alert">{error}</p>}
      <div className="studio-workbench">
        <section className="studio-panel studio-input" aria-labelledby="studio-outline-title">
          <h2 id="studio-outline-title">冒险大纲</h2>
          <form onSubmit={compile}>
            <fieldset disabled={Boolean(busy)}>
              <label>模组标题<input required maxLength={200} value={form.name}
                onChange={event => update('name', event.target.value)} /></label>
              <div className="studio-fields">
                <label>最低等级<input type="number" required min="1" max="20" value={form.level_min}
                  onChange={event => update('level_min', event.target.value)} /></label>
                <label>最高等级<input type="number" required min="1" max="20" value={form.level_max}
                  onChange={event => update('level_max', event.target.value)} /></label>
                <label>队伍人数<input type="number" required min="1" max="6" value={form.recommended_party_size}
                  onChange={event => update('recommended_party_size', event.target.value)} /></label>
              </div>
              <label>基调<input maxLength={120} value={form.tone} onChange={event => update('tone', event.target.value)} /></label>
              <label>战场主题<select value={form.battlefield_theme} onChange={event => update('battlefield_theme', event.target.value)}>
                {Object.entries(THEMES).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
              </select></label>
              <label>大纲 / Markdown<textarea required minLength={10} maxLength={40000} rows={10}
                value={form.outline_text} onChange={event => update('outline_text', event.target.value)}
                placeholder="可用 Markdown 标题分场，再写下人物、线索、战斗和危机时钟。" /></label>
              <div className="studio-actions">
                <button type="button" className="btn-ghost" onClick={() => {
                  setForm({ ...INITIAL, name: '灰灯矿井', outline_text: EXAMPLE, battlefield_theme: 'mine' })
                  setCompiled(null)
                  setError('')
                }}>载入示例大纲</button>
                <button type="submit" className="btn-gold">{busy === 'compile' ? '编译中…' : '编译可执行模组包'}</button>
              </div>
            </fieldset>
          </form>
        </section>
        <section className="studio-panel studio-preview" aria-labelledby="studio-preview-title" aria-busy={busy === 'compile'}>
          <h2 id="studio-preview-title">场景拓扑与契约</h2>
          {compiled ? (
            <>
              <Topology topology={compiled.topology} modulePackage={modulePackage} />
              <div className="studio-actions">
                <button type="button" className="btn-ghost" disabled={Boolean(busy)} onClick={() => downloadBlob(
                  new Blob([JSON.stringify(modulePackage, null, 2)], { type: 'application/json' }),
                  `${filenameStem(modulePackage.name || form.name, 'adventure')}.module.json`,
                )}>导出 .module.json</button>
                <button type="button" className="btn-gold" disabled={Boolean(busy)} onClick={publish}>
                  {busy === 'publish' ? '发布中…' : '发布到模组库并立即开团'}
                </button>
              </div>
            </>
          ) : <p className="studio-empty" role="status">{busy === 'compile' ? '正在离线编译并校验模组包…' : '编译后查看场景连线、危机时钟和线索分层。'}</p>}
        </section>
      </div>
    </main>
  )
}
