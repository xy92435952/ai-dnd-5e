import { useEffect, useRef, useState } from 'react'
import { charactersApi } from '../api/client'
import { CHARACTER_ART, BUILTIN_ART, ART_RACES, GENDERS, changeGender, chooseBuiltin, defaultPortrait, portraitAsset, portraitCrop } from '../utils/characterArt'
import CharacterPortrait from './CharacterPortrait'
import CharacterMiniatureEditor from './CharacterMiniatureEditor'
import EntityMedallion from './EntityMedallion'
import PortraitGenerator from './PortraitGenerator'
import { classKey } from './Crests'
import '../styles/character-art.css'

const ART_CLASSES = [...new Map(CHARACTER_ART.map(item => [item.class, item.label.split(' · ')[0]]))]
const PAGE_SIZE = 8

export default function CharacterAppearanceEditor({ value, onChange, disabled = false, onBusyChange, backstory }) {
  const [busy, setBusy] = useState(false)
  const [busyLabel, setBusyLabel] = useState('图片')
  const [error, setError] = useState('')
  const [library, setLibrary] = useState(null)
  const [libraryBusy, setLibraryBusy] = useState(false)
  const [libraryError, setLibraryError] = useState('')
  const [uploading, setUploading] = useState(false)
  const fileInput = useRef(null)
  const uploadController = useRef(null)
  const libraryController = useRef(null)
  const libraryRevision = useRef(0)
  useEffect(() => () => { uploadController.current?.abort(); libraryController.current?.abort() }, [])
  const [raceFilter, setRaceFilter] = useState('all')
  const [classFilter, setClassFilter] = useState('current')
  const [genderFilter, setGenderFilter] = useState('all')
  const [page, setPage] = useState(0)
  const [artKind, setArtKind] = useState('character')
  const locked = disabled || busy
  const portrait = value.portrait || defaultPortrait()
  const asset = portraitAsset(value)
  const selectedClass = classFilter === 'current' ? classKey(value.char_class, 'unknown') : classFilter
  const filteredArt = BUILTIN_ART.filter(item => (item.kind || 'character') === artKind
    && (artKind !== 'character' || selectedClass === 'all' || item.class === selectedClass)
    && (artKind !== 'character' || raceFilter === 'all' || item.race === raceFilter)
    && (genderFilter === 'all' || item.gender === genderFilter))
  const pageCount = Math.max(1, Math.ceil(filteredArt.length / PAGE_SIZE))
  const currentPage = Math.min(page, pageCount - 1)
  const visibleArt = filteredArt.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE)
  // A file upload can finish after another step-one field (e.g. name) changed.
  const latestValue = useRef(value)
  useEffect(() => { latestValue.current = value }, [value])
  const update = fields => onChange({ ...latestValue.current, ...fields })
  const run = async (action, label = '图片') => {
    setBusyLabel(label)
    setBusy(true); onBusyChange?.(true); setError('')
    try { await action() } catch (e) { setError(e.message || '图片操作失败，请重试') }
    finally { setBusy(false); onBusyChange?.(false) }
  }
  const upload = event => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    if (file.size > 5 * 1024 * 1024) { setError('图片不能超过 5 MB'); return }
    const controller = new AbortController()
    uploadController.current = controller
    setUploading(true)
    void run(async () => {
      try {
        const result = await charactersApi.uploadPortrait(file, controller.signal)
        if (controller.signal.aborted) return
        update({ portrait: { ...defaultPortrait(), source: 'upload', asset_id: result.asset_id } })
        libraryRevision.current++
        setLibrary(previous => previous ? [result, ...previous] : [result])
      } catch (e) {
        if (!controller.signal.aborted) throw e
      }
    }).finally(() => { setUploading(false); uploadController.current = null })
  }
  const loadLibrary = async () => {
    setLibraryBusy(true); setLibraryError(''); setLibrary(previous => previous || [])
    const revision = libraryRevision.current
    const controller = new AbortController()
    libraryController.current = controller
    try {
      const items = await charactersApi.portraitLibrary(controller.signal)
      if (!controller.signal.aborted && revision === libraryRevision.current) setLibrary(items)
    } catch (e) { if (!controller.signal.aborted) setLibraryError(e.message || '图库读取失败，请重试') }
    finally { setLibraryBusy(false); libraryController.current = null }
  }
  return <section className="appearance-editor" aria-label="性别与角色形象" aria-busy={busy}>
    <div className="appearance-heading"><div><h3>你的角色形象</h3><p>选一张基础立绘，或导入属于自己的冒险者。</p></div></div>
    <CharacterMiniatureEditor character={value} onChange={miniature => update({ miniature })}
      disabled={locked} run={run} />
    <div className="appearance-layout">
      <div className="appearance-preview">
        <CharacterPortrait entity={value} />
        <div className="appearance-small-previews"><CharacterPortrait entity={value} cropped /><EntityMedallion entity={value} size="lg" /><EntityMedallion entity={value} size="sm" /></div>
        <p>同一张立绘用于角色卡、头像与战场棋子</p>
      </div>
      <div className="appearance-options">
        <label className="appearance-field">角色性别
          <select value={value.gender || 'unspecified'} disabled={locked} onChange={e => onChange(changeGender(value, e.target.value))}>
            {GENDERS.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
        {value.gender === 'custom' && <label className="appearance-field">自定义性别
          <input maxLength={40} value={value.gender_label || ''} disabled={locked} onChange={e => update({ gender_label: e.target.value })} placeholder="按你的角色设定填写" />
        </label>}
        <PortraitGenerator key={value.id || 'draft'} value={value} onChange={onChange} disabled={locked} backstory={backstory} />
        <div className="appearance-modes">
          <button type="button" disabled={locked} aria-pressed={portrait.source === 'auto'} onClick={() => update({ portrait: defaultPortrait() })}>按种族、职业与性别匹配</button>
          <button type="button" disabled={locked} aria-pressed={portrait.source === 'emblem'} onClick={() => update({ portrait: { ...defaultPortrait(), source: 'emblem' } })}>使用职业徽章</button>
        </div>
        <p className="appearance-hint">九个基础种族、十二职业均提供男女基础形象，可按种族筛选，也可导入自设。明确标注男女的图会同步性别；生物图保留你的身份设定，立绘不改变种族、职业或能力。</p>
        <div className="appearance-filters">
          <label className="appearance-field">素材类型<select value={artKind} disabled={locked} onChange={e => { setArtKind(e.target.value); setGenderFilter('all'); setPage(0) }}>
            <option value="character">冒险者立绘</option><option value="npc">NPC 人物</option><option value="monster">生物与敌人</option>
          </select></label>
          {artKind === 'character' && <label className="appearance-field">浏览种族<select value={raceFilter} disabled={locked} onChange={event => { setRaceFilter(event.target.value); setPage(0) }}><option value="all">全部种族</option>{[...new Set(CHARACTER_ART.map(item => item.race))].map(race => <option key={race} value={race}>{ART_RACES[race] || race}</option>)}</select></label>}
          {artKind === 'character' && <label className="appearance-field">浏览职业<select value={classFilter} disabled={locked} onChange={e => { setClassFilter(e.target.value); setPage(0) }}>
            <option value="current">当前职业</option><option value="all">全部职业</option>
            {ART_CLASSES.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select></label>}
          <label className="appearance-field">浏览形象<select value={genderFilter} disabled={locked} onChange={e => { setGenderFilter(e.target.value); setPage(0) }}>
            <option value="all">全部形象</option><option value="male">男性</option><option value="female">女性</option><option value="unspecified">未指定性别</option>
          </select></label>
        </div>
        <p className="appearance-hint" aria-live="polite">{asset?.label ? `当前形象：${asset.kind ? '' : `${ART_RACES[asset.race] || '基础'} · `}${asset.label}。` : ''}符合筛选：{filteredArt.length} 张</p>
        <div className="appearance-gallery" aria-label="内置立绘">
          {visibleArt.map(item => <button type="button" key={item.id} disabled={locked} aria-label={item.label} aria-pressed={asset?.id === item.id}
            onClick={() => onChange(chooseBuiltin(value, item))}>
            <img src={item.path} alt="" loading="lazy" /><span>{item.label}</span>
          </button>)}
        </div>
        {filteredArt.length === 0 && <p className="appearance-hint">{!value.char_class && classFilter === 'current' ? '先选择角色职业，即可查看对应立绘；也可切换「全部职业」提前挑选。' : '暂无此职业的基础立绘，可切换「全部职业」挑选，或导入自设。'}</p>}
        {pageCount > 1 && <nav className="appearance-pagination" aria-label="立绘翻页">
          <button type="button" disabled={locked || currentPage === 0} onClick={() => setPage(currentPage - 1)}>上一页</button>
          <span>第 {currentPage + 1} / {pageCount} 页</span>
          <button type="button" disabled={locked || currentPage === pageCount - 1} onClick={() => setPage(currentPage + 1)}>下一页</button>
        </nav>}
        <div className="appearance-upload">
          <button type="button" disabled={locked} onClick={() => fileInput.current?.click()}>选择本地图片</button>
          <input ref={fileInput} aria-label="导入自设" type="file" accept="image/png,image/jpeg,image/webp" disabled={locked} onChange={upload} />
          <p>PNG / JPEG / WebP，最多 5 MB，至少 64×64。自设图片保留你填写的性别。</p>
          {uploading && <div role="status">图片正在上传… <button type="button" onClick={() => { uploadController.current?.abort(); setError('已取消等待。若图片已上传，可在已上传图库中找回。') }}>取消等待</button></div>}
          <button type="button" disabled={disabled || libraryBusy} onClick={loadLibrary}>{libraryBusy ? '正在读取图库…' : '打开已上传图库'}</button>
        </div>
        {library && <div className="appearance-library" aria-label="我的自设图片">
          {libraryBusy && <p role="status">正在读取已上传图片，不影响选择本地文件。</p>}
          {libraryError && <p role="alert" className="appearance-error">{libraryError}</p>}
          {!libraryBusy && !libraryError && library.length === 0 && <p>尚未导入图片。点击“选择本地图片”从设备中导入。</p>}
          {library.map((item, index) => <div key={item.asset_id}>
            <button type="button" disabled={locked} aria-label={`使用自设 ${index + 1}`} aria-pressed={portrait.asset_id === item.asset_id}
              onClick={() => update({ portrait: { ...defaultPortrait(), source: 'upload', asset_id: item.asset_id } })}>
              <EntityMedallion entity={{ portrait: { source: 'upload', asset_id: item.asset_id } }} size="lg" />
            </button>
            <button type="button" disabled={locked || libraryBusy || portrait.asset_id === item.asset_id} onClick={() => run(async () => {
              await charactersApi.deletePortrait(item.asset_id)
              setLibrary(previous => previous.filter(entry => entry.asset_id !== item.asset_id))
            })} aria-label={`删除未使用自设 ${index + 1}`}>删除未使用</button>
          </div>)}
        </div>}
        {asset && <fieldset className="appearance-crop" disabled={locked}><legend>头像与棋子裁切</legend>
          {[['x', '水平位置', 0, 1, .01], ['y', '垂直位置', 0, 1, .01], ['zoom', '放大', 1, 3, .05]].map(([key, label, min, max, step]) =>
            <label key={key}>{label}<input type="range" min={min} max={max} step={step} value={portraitCrop(value)[key]}
              onChange={e => update({ portrait: { ...portrait, crop: { ...portraitCrop(value), [key]: Number(e.target.value) } } })} /></label>)}
          <button type="button" onClick={() => update({ portrait: { ...portrait, crop: { ...(asset.crop || defaultPortrait().crop) } } })}>重置裁切</button>
        </fieldset>}
        {busy && <p role="status">正在处理{busyLabel}…</p>}
        {error && <p role="alert" className="appearance-error">{error}</p>}
      </div>
    </div>
  </section>
}
