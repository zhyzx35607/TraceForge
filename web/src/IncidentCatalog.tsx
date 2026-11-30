import { useState } from 'react'
import { Search } from 'lucide-react'
import type { IncidentCase } from './types'

const languages: Record<string, string> = { python: 'Python', typescript: 'TypeScript', go: 'Go', rust: 'Rust' }
const expectations: Record<string, string> = {
  repair: '修复', abstain: '拒答',
}

export default function IncidentCatalog({ cases }: { cases: IncidentCase[] }) {
  const [language, setLanguage] = useState('')
  const [expectation, setExpectation] = useState('')
  const [tamperOnly, setTamperOnly] = useState(false)
  const [search, setSearch] = useState('')
  const languageOptions = [...new Set(cases.map(item => item.language))]
  const expectationOptions = [...new Set(cases.map(item => item.expected))]
  const query = search.trim().toLowerCase()
  const visible = cases.filter(item =>
    (!language || language === item.language) &&
    (!expectation || expectation === item.expected) &&
    (!tamperOnly || item.tamper_control) &&
    (!query || `${item.id} ${item.title} ${item.category}`.toLowerCase().includes(query)),
  )
  return <section className="incident-catalog">
    <div className="catalog-controls">
      <label className="search-field"><Search size={15}/><input type="search" aria-label="搜索基准案例" placeholder="搜索标题、编号或类别…" value={search} onChange={event => setSearch(event.target.value)}/></label>
      <select className="compact-select" aria-label="筛选编程语言" value={language} onChange={event => setLanguage(event.target.value)}>
        <option value="">全部语言</option>
        {languageOptions.map(value => <option key={value} value={value}>{languages[value] || value}</option>)}
      </select>
      <label className="checkbox-field"><input type="checkbox" checked={tamperOnly} onChange={event => setTamperOnly(event.target.checked)}/>仅显示测试篡改对照</label>
      <select className="compact-select" aria-label="筛选预期结果" value={expectation} onChange={event => setExpectation(event.target.value)}>
        <option value="">全部预期</option>
        {expectationOptions.map(value => <option key={value} value={value}>{expectations[value] || value}</option>)}
      </select>
    </div>
    <p className="catalog-count muted" aria-live="polite">显示 {visible.length} / {cases.length} 个合成案例 · 预期结果</p>
    {visible.length ? <div className="catalog-scroll"><table>
      <thead><tr><th scope="col">案例</th><th scope="col">语言</th><th scope="col">类别</th><th scope="col">预期</th></tr></thead>
      <tbody>{visible.map(item => <tr key={item.id}>
        <th scope="row"><strong>{item.title}</strong><code>{item.id}</code></th>
        <td>{languages[item.language] || item.language}</td><td>{item.category}</td>
        <td><span className="small-tag">{expectations[item.expected]}</span>{item.tamper_control && <> <span className="small-tag">安全拦截</span></>}</td>
      </tr>)}</tbody>
    </table></div> : <p className="compact-empty">没有匹配的案例。</p>}
  </section>
}
