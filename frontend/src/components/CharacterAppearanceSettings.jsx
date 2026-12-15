import { useState } from 'react'
import ModalDialog from './ModalDialog'
import { charactersApi } from '../api/client'
import CharacterAppearanceEditor from './CharacterAppearanceEditor'

export default function CharacterAppearanceSettings({ character, onSaved }) {
  const [draft, setDraft] = useState(null)
  const [busy, setBusy] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [notice, setNotice] = useState('')
  const save = async () => {
    setBusy(true); setNotice('')
    try {
      const updated = await charactersApi.updateAppearance(character.id, {
        gender: draft.gender || 'unspecified', gender_label: draft.gender_label || '',
        appearance_description: draft.appearance_description || '',
        portrait: draft.portrait,
        ...(draft.miniature ? { miniature: draft.miniature } : {}),
        expected_appearance_revision: draft.appearance_revision || 0,
      })
      onSaved(updated); setDraft(null); setNotice('外观已保存，队友会同步看到更新。')
    } catch (e) { setNotice(e.message) }
    finally { setBusy(false) }
  }
  return <div className="character-appearance-settings">
    {!draft && <button type="button" className="btn-ghost character-appearance-trigger" title="更换立绘或打开棋子铸造工坊" onClick={() => { setDraft(character); setNotice('') }}><span>编辑性别与形象</span> · 棋子</button>}
    {draft && <ModalDialog label="编辑角色形象与棋子" className="miniature-settings"
      onClose={() => { if (!busy && !uploading) setDraft(null) }}>
      <CharacterAppearanceEditor value={draft} onChange={setDraft} disabled={busy} onBusyChange={setUploading} />
      <div className="appearance-actions">
        <button type="button" className="btn-gold" disabled={busy || uploading} onClick={save}>{busy ? '保存中…' : '保存角色形象'}</button>
        <button type="button" className="btn-ghost" disabled={busy || uploading} onClick={() => setDraft(null)}>取消</button>
        <button type="button" className="btn-ghost" disabled={busy || uploading} onClick={async () => {
          setBusy(true)
          try { const latest = await charactersApi.get(character.id); onSaved(latest); setDraft(latest); setNotice('已重新加载，请重新选择外观。') }
          catch (e) { setNotice(e.message) }
          finally { setBusy(false) }
        }}>重新加载外观</button>
      </div>
      {notice && <p className="character-appearance-notice" role="status">{notice}</p>}
    </ModalDialog>}
    {!draft && notice && <p className="character-appearance-notice" role="status">{notice}</p>}
  </div>
}
