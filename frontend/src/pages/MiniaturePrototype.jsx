import { miniatureLabels } from '../utils/miniaturePresetResolver'
import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { startFoundry } from '../prototype/engine'
import { cast, stages } from '../prototype/stages'
import { disposeModel, exportModel, finishes, readModel } from '../utils/miniatureModels'
import '../styles/miniature-prototype.css'

const paths = {
  forge: 'M12 1 22 7v10l-10 6-10-6V7z M2 7l10 6 10-6M12 13v10M7 4l10 6v5M7 15l2 1',
  beacon: 'M6 22h12M8 22l2-12h4l2 12M9 10V6l3-3 3 3v4zM2 5l4 1M2 10l4-1M22 5l-4 1M22 10l-4-1M11 18h2',
  mine: 'M3 20h18M4 20v-9l5-7h6l5 7v9M8 20v-7l4-5 4 5v7M5 12h14M10 20l1-5m3 5-1-5',
  reset: 'M4 10a8 8 0 1 1 2 8M4 4v6h6',
  plus: 'M5 12h14M12 5v14', minus: 'M5 12h14',
  aim: 'M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5M12 8l4 4-4 4-4-4z',
  help: 'M12 22a10 10 0 1 1 .01 0M9 9a3 3 0 1 1 4 2.8l-1 1V14M12 17v.3',
  card: 'M5 19h14M3 22h18M6 19V3h12v16M9 14l3-5 3 5z',
  mix: 'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  cast: 'M12 2c4 0 4 5 1 6v2h3l-2 2c0 5 4 4 4 7H6c0-3 4-2 4-7l-2-2h3V8c-3-1-3-6 1-6M5 22h14',
  upload: 'M4 15v5h16v-5M12 16V3M6 9l6-6 6 6',
  save: 'M4 15v5h16v-5M12 3v13m-6-6 6 6 6-6',
  wand: 'M10 5l1.8 6.2L18 13l-6.2 1.8L10 21l-1.8-6.2L2 13l6.2-1.8zM18 2v6m-3-3h6M19 17v4m-2-2h4',
  orbit: 'M6 10C-4 15 4 19 12 19s16-4 6-9M8 16l4 3-4 3M12 3l4 4-4 4-4-4z',
  check: 'M5 12l5 5L20 7', close: 'M5 5l14 14M5 19 19 5',
  turn: 'M5 5h5L8 2M5 5l2 3M5 5a9 9 0 1 1-2 9',
  map: 'M2 5l7-3 6 3 7-3v17l-7 3-6-3-7 3zM9 2v17M15 5v17',
  hand: 'M6 11V6a1.5 1.5 0 0 1 3 0v5-8a1.5 1.5 0 0 1 3 0v8-7a1.5 1.5 0 0 1 3 0v7-5a1.5 1.5 0 0 1 3 0v10l-3 5H9L3 12q0-3 3-1Z',
  edit: 'M4 16L17 3l4 4L8 20l-5 1zM14 6l4 4',
  bell: 'M5 17l2-3V9a5 5 0 1 1 10 0v5l2 3zM10 20q2 3 4 0M12 4V2',
}
function Icon({ id, size = 18 }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d={paths[id]}/></svg>
}

const modes = [['sculpt', 'cast', '全立体'], ['mix', 'mix', '混合展示'], ['card', 'card', '全立牌']]
const spells = { none: '无法术', sphere: '20 尺火球', cylinder: '冰风暴', cube: '雷鸣波', cone: '燃烧之手', line: '闪电束' }
function initial(stage) {
  const units = cast(stage)
  return { stage, units, selected: units[0].id, markers: true, spin: false, focus: false,
    triggered: [], spell: 'none', aim: { x: 3, y: 2 } }
}

function Toggle({ value, children, change }) {
  return <button type="button" className="mf-toggle" aria-pressed={value} onClick={change}>
    <i/>{children}
  </button>
}

function Range({ label, value, min, max, step, suffix, update, disabled }) {
  return <label className="mf-range">
    <span>{label}</span>
    <input type="range" disabled={disabled} aria-label={label} value={value} min={min} max={max} step={step}
      style={{ '--fill': (value - min) / (max - min) * 100 + '%' }} onChange={e => update(Number(e.target.value))} />
    <output>{value}{suffix}</output>
  </label>
}

export default function MiniaturePrototype() {
  const [config, setConfig] = useState(() => initial(stages[0]))
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [drag, setDrag] = useState(false)
  const canvas = useRef(null), engine = useRef(null), fileInput = useRef(null), guide = useRef(null)
  const operation = useRef(0), preview = useRef(null)
  const { units, stage, selected, triggered, spell, focus, markers, spin } = config
  const hero = units.find(u => u.id === selected)
  const card = hero.format === 'card'
  const mode = units.every(u => u.format === 'card') ? 'card' : units.every(u => u.format !== 'card') ? 'sculpt' : 'mix'
  function patch(changes) {
    setConfig(prev => ({ ...prev, ...changes }))
  }
  function modify(changes, id = selected) {
    setConfig(prev => ({ ...prev, units: prev.units.map(u => u.id === id ? { ...u, ...changes } : u) }))
  }
  const opponent = units.find(u => u.id === config.target && u.lifeState === 'alive' && (u.side === 'enemy') !== (hero.side === 'enemy')) ||
    units.find(u => u.lifeState === 'alive' && (u.side === 'enemy') !== (hero.side === 'enemy'))
  function faceTarget(source, target) {
    return Math.round(Math.atan2(target.x - source.x, target.y - source.y) * 180 / Math.PI)
  }
  function select(id, closeup = false) {
    const next = units.find(u => u.id === id)
    const hostile = (hero.side === 'enemy') !== (next.side === 'enemy')
    if (hostile) modify({ facing: faceTarget(hero, next) })
    patch({ selected: id, target: hostile ? selected : null, spin: false, ...(closeup ? { focus: true } : {}) })
  }
  function strike() {
    modify({ facing: faceTarget(hero, opponent) })
    patch({ focus: false, action: { actor: selected, target: opponent.id } })
    setNotice(hero.name + ' → ' + opponent.name)
  }
  function rotate(deg) {
    modify({ facing: (hero.facing + deg + 540) % 360 - 180 })
  }
  function switchStage(next) {
    if (busy) return
    if (next === stage) for (const unit of units) if (unit.filename) engine.current?.replace(unit.id, null)
    setConfig(initial(next))
    engine.current?.resetCamera()
    setNotice('')
  }
  function switchMode(value) {
    patch({ spin: false, units: units.map(u => ({ ...u,
      format: value === 'card' || (value === 'mix' && u.side === 'enemy') ? 'card' : u.filename ? 'custom' : 'sculpt' })) })
  }
  function prop(id) {
    const used = triggered.includes(id)
    const data = stage.props.find(([key]) => key === id)
    patch({ triggered: used ? triggered.filter(key => key !== id) : [...triggered, id] })
    setNotice(used ? data[3] + '已复原' : data[4] + ' · 再次点击可复原')
  }
  const onCell = useEffectEvent(cell => {
    if (config.spell !== 'none') {
      patch({ aim: { x: cell.x, y: cell.y } })
      return
    }
    if (cell.prop) return prop(cell.prop.id)
    if (cell.blocked || units.some(u => u.x === cell.x && u.y === cell.y)) {
      setNotice('此处已有占位，请选择其他地格')
      return
    }
    modify({ x: cell.x, y: cell.y })
    setNotice(hero.name + ' · 地势 +' + cell.z_ft + ' 尺')
  })
  const onProp = useEffectEvent(prop)
  const onSelect = useEffectEvent(select)
  useEffect(() => {
    const el = canvas.current
    const active = operation
    try {
      engine.current = startFoundry(el, { select: (...args) => onSelect(...args), prop: id => onProp(id), cell: c => onCell(c), error: setError }, preview.current)
    } catch (e) {
      setError(e.message)
    }
    return () => {
      active.current++
      engine.current?.dispose()
      engine.current = null
    }
  }, [])
  useEffect(() => { engine.current?.setConfig(config) }, [config])
  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice(''), 4200)
    return () => clearTimeout(timer)
  }, [notice])
  async function upload(file) {
    if (!file || !engine.current || busy) return
    const token = ++operation.current
    setBusy(true)
    try {
      const body = await readModel(file)
      if (token !== operation.current) return disposeModel(body)
      engine.current.replace(selected, body)
      modify({ format: 'custom', filename: file.name, scale: 1, facing: 0, finish: 'paint', lifeState: 'alive' })
      patch({ focus: true, selected, spin: false })
      setNotice('已贴合底座 · 可切换原彩与桌游涂装')
    } catch (e) {
      setNotice(e.message?.slice(0, 96) || '模型读取失败')
    } finally {
      if (token === operation.current) setBusy(false)
    }
  }
  async function download() {
    const model = engine.current?.model(selected)
    if (!model || busy) return
    setBusy(true)
    try { await exportModel(model, hero.preset ? miniatureLabels[hero.preset] : hero.name); setNotice('已导出独立模型 · 可重新导入试装') }
    catch { setNotice('导出失败，请换一个模型重试') }
    finally { setBusy(false) }
  }
  return <main className="mf-shell" data-stage={stage.id} onDragOver={e => { e.preventDefault(); setDrag(true) }}
    onDragLeave={e => { if (!e.currentTarget.contains(e.relatedTarget)) setDrag(false) }}
    onDrop={e => { e.preventDefault(); setDrag(false); upload(e.dataTransfer.files[0]) }}>
    <header className="mf-top">
      <div className="mf-brand"><Icon id="forge" size={36}/><div>微缩铸造展厅<small>MINIATURE FOUNDRY</small></div></div>
      <nav aria-label="切换模组舞台">{stages.map(s =>
        <button key={s.id} disabled={busy} aria-pressed={s === stage} onClick={() => { if (stage !== s) switchStage(s) }}>
          <Icon id={s === stages[0] ? 'beacon' : 'mine'} size={20}/>{s.name}
        </button>)}</nav>
      <div className="mf-tools">
        <button aria-label="重置沙盘" disabled={busy} onClick={() => switchStage(stage)}><Icon id="reset"/><span>重置沙盘</span></button>
        <button aria-label="操作说明" title="操作说明" onClick={() => guide.current.showModal()}><Icon id="help" size={21}/></button>
      </div>
    </header>
    <section className="mf-board" style={{ '--backdrop': `url(/assets/scene-library-v2/${stage.environment}-v1-1280.webp)` }} aria-label="微缩战场">
      <canvas ref={canvas} aria-label="拖动旋转，滚轮缩放，点棋子选中，点空地移动"/>
      <div className="mf-caption">
        <small><i/> {stage === stages[0] ? '第一幕' : '第二幕'} · {stage.name}</small><h1>{stage.title}</h1>
      </div>
      <button className="mf-focus" aria-pressed={focus} onClick={() => patch({ focus: !focus })}>
        <Icon id={focus ? 'map' : 'aim'}/>{focus ? '沙盘全景' : '棋子特写'}
      </button>
      <div className="mf-camera">
        <button aria-label="放大" onClick={() => engine.current?.zoom(.83)}><Icon id="plus"/></button>
        <button aria-label="缩小" onClick={() => engine.current?.zoom(1.2)}><Icon id="minus"/></button>
        <button aria-label="恢复视角" title="恢复视角" onClick={() => engine.current?.resetCamera()}><Icon id="reset"/></button>
      </div>
      <section className="mf-dock" aria-label="沙盘工具">
        <div className="mf-modes">{modes.map(([id, icon, title]) =>
          <button key={id} aria-pressed={mode === id} onClick={() => switchMode(id)}><Icon id={icon}/>{title}</button>)}</div>
        <div className="mf-actions" aria-label="战术动作演示">
          <button disabled={!opponent || hero.lifeState !== 'alive'} onClick={strike} title={opponent ? '面向' + opponent.name + '挥击' : '没有可用目标'}>转向挥击</button>
          <button onClick={() => patch({ action: { target: selected } })}>受击</button>
          <button aria-pressed={hero.lifeState !== 'alive'} onClick={() => modify({ lifeState: hero.lifeState === 'alive' ? 'unconscious' : 'alive' })}>{hero.lifeState === 'alive' ? '击倒' : '起身'}</button>
          <button aria-pressed={spell === 'sphere'} onClick={() => patch({ spell: spell === 'sphere' ? 'none' : 'sphere', focus: false })}>20 尺火球</button>
        </div>
        <label data-on={spell !== 'none'}><Icon id="wand"/><select aria-label="法术体积" value={spell}
          onChange={e => patch({ spell: e.target.value, focus: false })}>
          {Object.entries(spells).map(([k, v]) => <option key={k} value={k}>{k === 'none' ? '法术预览' : v}</option>)}
        </select></label>
      </section>
      <p className="mf-hint"><Icon id="hand" size={15}/> 拖动环视 <b>·</b> 滚轮缩放 <b>·</b> {spell === 'none' ? '点地格移动棋子' : '点地格移动法术范围'}</p>
      {(notice || error || drag) && <div role="status" className="mf-toast">{error || (drag ? '松开以导入本地 GLB 模型' : notice)}</div>}
    </section>

    <aside className="mf-inspector" aria-label="棋子工坊">
      <h2>场上棋子 <small>0{units.length}</small><i/></h2>
      <div className="mf-roster">{units.map(u => <button key={u.id} type="button" aria-pressed={selected === u.id}
        aria-label={u.name} title={u.name} data-side={u.side} onClick={() => select(u.id)}>
        <img src={u.art.url} alt=""/><span><Icon id={u.format === 'card' ? 'card' : 'cast'} size={13}/></span></button>)}</div>
      <div className="mf-identity">
        <h3>{hero.name}</h3>
        <select className="mf-preset" disabled={!!hero.filename || busy} aria-label="雕像预设" title="为此席位试装其他雕像"
          value={hero.preset || hero.id} onChange={e => {
            modify({ preset: e.target.value, format: 'sculpt', facing: 12, scale: 1, lifeState: 'alive' })
            patch({ focus: true, spin: false })
          }}>
          {Object.entries(miniatureLabels).map(([id, label]) =>
            <option key={id} value={id}>{id === hero.id ? hero.role : label}</option>)}
        </select>
        <div>HP {hero.hp} / {hero.max}</div>
      </div>
      <div className="mf-hp"><i style={{ width: hero.hpRatio * 100 + '%' }}/></div>
      <div className="mf-table">
        <canvas ref={preview} aria-label="360 度旋转鉴赏台，左右拖动查看雕塑" />
        <small>360°</small>
        <Toggle value={spin} change={() => patch({ spin: !spin })}>自转</Toggle>
      </div>
      <div className="mf-format">
        <button aria-pressed={!card} onClick={() => modify({ format: hero.filename ? 'custom' : 'sculpt' })}>
          <Icon id="forge"/>{hero.filename ? '导入模型' : '3D 棋子'}</button>
        <button aria-pressed={card} onClick={() => { modify({ format: 'card' }); patch({ spin: false }) }}>
          <Icon id="card"/>2.5D 立牌</button>
      </div>
      <h2>桌面涂装<i/></h2>
      <div className="mf-paints">{Object.entries(finishes).map(([key, [title]]) =>
        <button key={key} disabled={card} aria-pressed={!card && hero.finish === key} onClick={() => modify({ finish: key })}>
          <i data-paint={key}>{!card && hero.finish === key && <Icon id="check" size={17}/>}</i>{title}
        </button>)}</div>
      <Range label="尺寸" value={Math.round(hero.scale * 100)} min={60} max={160} step={5} suffix="%" update={v => modify({ scale: v / 100 })}/>
      <Range label="朝向" value={hero.facing} min={-180} max={180} step={1} suffix="°" disabled={card}
        update={v => { patch({ spin: false }); modify({ facing: v }) }}/>
      <div className="mf-switches">
        <button disabled={card} onClick={() => rotate(-90)}>↶ −90°</button>
        <button disabled={card} onClick={() => rotate(90)}>↷ +90°</button>
        <Toggle value={markers} change={() => patch({ markers: !markers })}>战术环</Toggle>
      </div>
      <div className="mf-files">
        <input type="file" hidden ref={fileInput} aria-label="选择本地 GLB 文件" accept=".glb,model/gltf-binary"
          onChange={e => { upload(e.target.files[0]); e.target.value = '' }}/>
        <button disabled={busy || !!error} className="mf-import" onClick={() => fileInput.current.click()}>
          <Icon id="upload" size={21}/><span>{busy ? '正在处理…' : hero.filename || '导入 .GLB 模型'}
            <small>{hero.filename ? '点击替换 · 仅保存在本页' : '点击或拖入 · 本地处理 · ≤ 8 MB'}</small>
          </span>
        </button>
        <div className="mf-export">
          {hero.filename && <button disabled={busy} onClick={() => {
            engine.current?.replace(selected, null)
            modify({ filename: null, format: 'sculpt', finish: 'paint', scale: 1 })
          }}><Icon id="reset" size={16}/>恢复原型</button>}
          <button disabled={card || busy || !!error} onClick={download} title="仅导出模型和涂装，不包含沙盘或底座">
            <Icon id="save" size={16}/>导出棋子 GLB</button>
        </div>
      </div>
      <h2>环境交互<i/></h2>
      <div className="mf-props">{stage.props.map(([id,,, name, action]) =>
        <button key={id} aria-pressed={triggered.includes(id)} onClick={() => prop(id)}>
          {triggered.includes(id) ? '复原' + name : action}</button>)}</div>
    </aside>
    <dialog ref={guide} className="mf-guide">
      <button aria-label="关闭说明" onClick={() => guide.current.close()}><Icon id="close"/></button>
      <h2>微缩沙盘操作说明</h2>
      <p>拖动环视，滚轮或双指缩放。选择棋子后点击空地移动，打开「棋子特写」可查看涂装细节。开启法术预览后点击地格改变法术中心。</p>
      <p>混合展示时敌方使用立牌。选择敌对棋子可让上一尊转向它，再选回己方挥击。拖动右侧鉴赏台可独立旋转雕像。点击火盆、岸钟等场景物件可预演触发，再点复原。展厅试装只在本页有效。要带上棋子冒险，请导出 GLB，再到建卡页或角色卡的「棋子铸造工坊」上传并保存。</p>
      <p>可先导出一枚立体棋子，再把文件拖回沙盘试装。支持自带纹理的静态 GLB 2.0，上限 8 MB、40 万三角面。导出不含底座。切换舞台、重置或刷新会清除临时模型。</p>
    </dialog>
  </main>
}
