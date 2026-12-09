import type { ServiceTimingSummary as ServiceTiming } from './types'
import './service-timing.css'

export default function ServiceTimingSummary({
  services,
  selectedService,
  onSelectService,
  loading = false,
}: {
  services: ServiceTiming[]
  selectedService: string | null
  onSelectService: (service: string | null) => void
  loading?: boolean
}) {
  const sortedServices = [...services].sort((left, right) =>
    right.total_duration_ns - left.total_duration_ns || left.service.localeCompare(right.service),
  )

  return <section className="service-timing" aria-label="服务耗时汇总">
    <div className="service-timing-heading">
      <strong>服务耗时分布</strong>
      {loading && <span role="status">正在筛选请求…</span>}
    </div>
    {sortedServices.length ? <div className="service-timing-list">
      <button
        type="button"
        className={`service-timing-item service-timing-all${selectedService === null ? ' is-selected' : ''}`}
        aria-label="显示全部请求"
        aria-pressed={selectedService === null}
        onClick={() => onSelectService(null)}
      >
        <strong>全部服务</strong>
        <span>显示该 trace 的全部请求</span>
      </button>
      {sortedServices.map(item => <button
        type="button"
        className={`service-timing-item${selectedService === item.service ? ' is-selected' : ''}`}
        key={item.service}
        aria-label={`筛选 ${item.service} 请求`}
        aria-pressed={selectedService === item.service}
        onClick={() => onSelectService(item.service)}
      >
        <strong>{item.service}</strong>
        <span>调用 {item.calls.toLocaleString('zh-CN')} 次 · 累计 {(item.total_duration_ns / 1_000_000).toFixed(2)} ms · 平均 {(item.average_duration_ns / 1_000_000).toFixed(2)} ms</span>
      </button>)}
    </div> : <p className="service-timing-empty">暂无服务耗时数据。</p>}
  </section>
}
