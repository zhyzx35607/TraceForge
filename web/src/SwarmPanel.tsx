import { ArrowRight, Check, FileCode2, GitBranch, LockKeyhole, X } from 'lucide-react'
import { isVerified } from './verification'
import type { Evidence, Patch, Run } from './types'

const statusLabels: Record<string, string> = {
  queued: '排队中', investigating: '调查中', completed: '已完成', failed: '失败', cancelled: '已取消',
}

const tokens = (value: unknown) => typeof value === 'number' ? value.toLocaleString('zh-CN') : '—'

function PatchPreview({ patch }: { patch: Patch }) {
  return <details className="swarm-diff">
    <summary><FileCode2 size={14}/><code>{patch.path}</code></summary>
    <p>{patch.reason}</p>
    <div className="diff-code">
      {patch.before.split('\n').map((line, index) => <div className="diff-line removed" key={`old-${index}`}><span>−</span><code>{line || ' '}</code></div>)}
      {patch.after.split('\n').map((line, index) => <div className="diff-line added" key={`new-${index}`}><span>+</span><code>{line || ' '}</code></div>)}
    </div>
  </details>
}

function BranchEvidence({ ids, evidence, onEvidence }: { ids: string[]; evidence: Map<string, Evidence>; onEvidence: () => void }) {
  return <ul className="swarm-evidence">
    {ids.map(id => {
      const item = evidence.get(id)
      return item && <li key={id}><details>
        <summary><FileCode2 size={13}/>{item.path || item.source}{item.line_start > 0 && `:${item.line_start}–${item.line_end}`}</summary>
        <pre>{item.content}</pre>
        <button className="link-button" onClick={onEvidence}>全部证据<ArrowRight size={12}/></button>
      </details></li>
    })}
  </ul>
}

export default function SwarmPanel({ run, busy, onEvidence, onVerification, onDecide }: {
  run: Run
  busy: string
  onEvidence: () => void
  onVerification: () => void
  onDecide: (decision: 'approve' | 'reject', digest: string) => unknown
}) {
  const swarm = run.state.swarm
  if (!swarm?.branches.length) return <p className="muted">等待并行分支记录。</p>

  const evidence = new Map(run.state.evidence?.map(item => [item.id, item]))
  const { approval, patch_digest: defaultDigest } = run.state

  return <section>
    <div className="section-intro">
      <div><h3>假设分支对比</h3><p>{swarm.branches.length} 条分支 · {swarm.candidates.length} 个候选方案</p></div>
    </div>
    <div className="swarm-grid">
      {swarm.branches.map(branch => {
        const rank = swarm.candidates.findIndex(candidate => candidate.branch_id === branch.id)
        const candidate = swarm.candidates[rank]
        const diagnosis = candidate?.diagnosis || branch.diagnosis
        const isApproved = Boolean(candidate && approval?.decision === 'approve' && approval.patch_digest === candidate.patch_digest)
        const verification = isApproved ? run.state.verification : undefined
        return <article className="swarm-branch" key={branch.id}>
          <header><GitBranch size={15}/><code>{branch.id}</code><span>{statusLabels[branch.status] || branch.status}</span></header>
          <h4>{branch.hypothesis}</h4>
          {candidate && <span className="small-tag">候选 {rank + 1}</span>}
          {diagnosis && <><strong>{diagnosis.summary}</strong><p>{diagnosis.root_cause}</p></>}
          <dl className="swarm-usage">
            <div><dt>输入 Tokens</dt><dd>{tokens(branch.usage?.input_tokens)}</dd></div>
            <div><dt>输出 Tokens</dt><dd>{tokens(branch.usage?.output_tokens)}</dd></div>
          </dl>
          <h5>分支证据 · {branch.evidence_ids.length}</h5>
          <BranchEvidence ids={branch.evidence_ids} evidence={evidence} onEvidence={onEvidence}/>
          {diagnosis?.limitations.map((item, index) => <p className="muted" key={index}>{item}</p>)}
          {!!diagnosis?.patches.length && <div className="swarm-patches">{diagnosis.patches.map((patch, index) => <PatchPreview key={`${patch.path}-${index}`} patch={patch}/>)}</div>}
          {candidate && <div className="swarm-approval">
            <div className="digest-line"><LockKeyhole size={13}/><code aria-label="补丁 SHA256">{candidate.patch_digest}</code></div>
            {run.status === 'awaiting_approval' && <button className="button primary small" disabled={!!busy} onClick={() => onDecide('approve', candidate.patch_digest)}><Check size={14}/>批准并验证</button>}
          </div>}
          <div className="swarm-verification">
            {verification
              ? <button className="link-button" onClick={onVerification}>{isVerified(verification) ? '回归修复已验证' : '尚未证明回归修复'}<ArrowRight size={13}/></button>
              : <span>{isApproved && run.status === 'verifying' ? '正在执行验证' : '未执行验证'}</span>}
          </div>
        </article>
      })}
    </div>
    {run.status === 'awaiting_approval' && defaultDigest && <div className="approval-actions">
      <button className="button danger-quiet" disabled={!!busy} onClick={() => onDecide('reject', defaultDigest)}><X size={15}/>拒绝本次调查的方案</button>
    </div>}
  </section>
}
