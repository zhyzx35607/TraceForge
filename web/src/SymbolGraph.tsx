import { ArrowRight, GitFork } from 'lucide-react'
import type { SymbolNode, SymbolTrace } from './types'

function Node({ node }: { node: SymbolNode }) {
  return <span className="symbol-node"><code>{node.name}</code><small>{node.path}:{node.line}</small></span>
}

export default function SymbolGraph({ traces }: { traces: SymbolTrace[] }) {
  return <section className="symbol-graph">
    <h3><GitFork size={17}/>符号调用链</h3>
    {traces.map((trace, index) => {
      const nodes = new Map(trace.nodes.map(node => [node.id, node]))
      const connected = new Set(trace.edges.flatMap(edge => [edge.source, edge.target]))
      return <details key={`${trace.symbol}-${index}`} open={index === 0}>
        <summary><code>{trace.symbol}</code><span>{trace.nodes.length} 个符号 · {trace.edges.length} 条关联</span></summary>
        {trace.edges.length > 0 && <ul aria-label="按调用方向显示关联">
          {trace.edges.map(edge => {
            const source = nodes.get(edge.source)
            const target = nodes.get(edge.target)
            return source && target && <li key={`${source.id}-${target.id}`}><Node node={source}/><ArrowRight size={15} aria-label="调用"/><Node node={target}/></li>
          })}
        </ul>}
        <div className="symbol-isolated">{trace.nodes.filter(node => !connected.has(node.id)).map(node => <Node node={node} key={node.id}/>)}</div>
        {!trace.nodes.length && <p className="muted">索引中没有匹配符号。</p>}
      </details>
    })}
  </section>
}
