interface Datum { name: string; value: number; fill: string }

export default function GrantStateChart({ data }: { data: Datum[] }) {
  const maximum = Math.max(1, ...data.map(item => item.value))
  return <div className="grant-distribution" aria-label="Grant state distribution" role="group">{data.map(item => <div className="distribution-row" key={item.name} aria-label={`${item.name}: ${item.value}`}><span className="distribution-label"><i style={{ background: item.fill }} />{item.name}</span><span className="distribution-track"><span className="distribution-fill" style={{ width: `${item.value === 0 ? 0 : Math.max(6, item.value / maximum * 100)}%`, background: item.fill }} /></span><strong>{item.value}</strong></div>)}</div>
}
