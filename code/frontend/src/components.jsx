import { useState } from 'react'

export function Head({ title, children }) {
  return (
    <div className="head">
      <div>
        <h2>{title}</h2>
        <p>{children}</p>
      </div>
    </div>
  )
}

export function Err({ error }) {
  if (!error) return null
  return <div className="err" style={{ marginTop: '.8rem' }}><strong>Error:</strong> {error}</div>
}

export function Spinner({ label = 'working' }) {
  return <span className="muted" style={{ fontSize: '.85rem' }}><span className="spin" /> {label}…</span>
}

/** Collapsible raw JSON — the bridge between the GUI and what Swagger would show. */
export function RawJson({ data, label = 'raw response' }) {
  const [open, setOpen] = useState(false)
  if (!data) return null
  return (
    <div style={{ marginTop: '.8rem' }}>
      <button className="btn btn-outline btn-sm" onClick={() => setOpen(!open)}>
        {open ? 'hide' : 'show'} {label}
      </button>
      {open && <pre className="out" style={{ marginTop: '.5rem' }}>{JSON.stringify(data, null, 2)}</pre>}
    </div>
  )
}

/** Where an agent can run — the four states, with the reason on hover. */
export const RUNS_ON = {
  local:   { label: 'local only',     tone: 'muted',   hint: 'A JSON file on disk. Runs in the backend process, with any provider.' },
  both:    { label: 'local + Foundry', tone: '',       hint: 'A JSON file here AND a hosted agent of the same name in Azure. Either lane works.' },
  foundry: { label: 'Foundry only',   tone: 'gold',    hint: 'Hosted in Azure with no local file — created in the portal, or its file was removed.' },
  unknown: { label: 'Foundry: unknown', tone: 'muted', hint: 'Could not ask the Agent Service, so hosted state is genuinely unknown.' },
}

export function RunsOnBadge({ runsOn, reason }) {
  const s = RUNS_ON[runsOn] || RUNS_ON.unknown
  return <span className={`badge ${s.tone}`} title={runsOn === 'unknown' && reason ? reason : s.hint}>{s.label}</span>
}

/* --- guardrails ------------------------------------------------------------
   Shared between the Chat view (what fired on this answer) and the Governance
   view (what fired on text you pasted), so the two can never drift into
   describing the same finding differently. */

export const SEVERITY_TONE = { critical: 'crimson', high: 'crimson', medium: 'gold', low: 'muted' }

export const ACTION_HINT = {
  block: 'The request was refused. No model call was made.',
  quarantine: 'The offending passage was dropped; the answer was built from what survived.',
  redact: 'The matched value was replaced with a typed placeholder before it went any further.',
  warn: 'Reported only — nothing was withheld or changed.',
}

/** One guardrail finding, with the rule, what it did, and the evidence. */
export function FindingList({ findings }) {
  if (!findings?.length) return null
  return (
    <div style={{ marginTop: '.6rem' }}>
      {findings.map((f, i) => (
        <div className="finding" key={`${f.rule}-${f.stage}-${i}`}
             data-severity={f.severity}>
          <div className="finding-head">
            <span className={`badge ${SEVERITY_TONE[f.severity] || 'muted'}`}>{f.severity}</span>
            <span className="badge muted" title={ACTION_HINT[f.action]}>{f.action}</span>
            <span className="badge muted">{f.stage}</span>
            <strong>{f.title}</strong>
          </div>
          <div className="finding-detail">{f.detail}</div>
          <div className="finding-evidence">
            <span className="faint">matched:</span> <code>{f.evidence}</code>
            {f.location && <span className="faint"> · in {f.location}</span>}
          </div>
        </div>
      ))}
    </div>
  )
}

/** The compact summary that sits in a chat answer's badge row. */
export function GuardrailBadge({ report }) {
  if (!report) {
    return (
      <span className="badge crimson" title="guardrails=false was sent with this request — nothing was screened at any checkpoint">
        guardrails off
      </span>
    )
  }
  const n = report.findings?.length || 0
  if (report.blocked) {
    return (
      <span className="badge crimson" title={`Refused at the ${report.blocked_at} checkpoint`}>
        blocked · {report.blocked_at}
      </span>
    )
  }
  if (!n) {
    return <span className="badge" title={`${report.stages_run} checkpoint(s) ran in ${report.duration_ms} ms and found nothing`}>guardrails clean</span>
  }
  const actions = [...new Set(report.findings.map((f) => f.action))]
  return (
    <span className="badge gold" title={actions.map((a) => ACTION_HINT[a]).join(' ')}>
      {n} finding{n > 1 ? 's' : ''} · {actions.join(', ')}
    </span>
  )
}

export function ChunkList({ chunks }) {
  if (!chunks?.length) return null
  return (
    <div>
      {chunks.map((c) => (
        <div className="chunk" key={c.index}>
          <div className="chunk-head">
            <span>chunk [{c.index}]</span>
            <span>{c.chars} chars · ~{c.approx_tokens} tokens</span>
          </div>
          {c.text}
        </div>
      ))}
    </div>
  )
}

export function Hits({ hits }) {
  if (!hits?.length) return <p className="faint">No hits.</p>
  return (
    <table>
      <thead>
        <tr><th style={{ width: '5.5rem' }}>score</th><th>chunk</th><th style={{ width: '7rem' }}>source</th></tr>
      </thead>
      <tbody>
        {hits.map((h) => (
          <tr key={h.id}>
            <td className="mono" style={{ color: 'var(--c-gold)' }}>{h.score.toFixed(4)}</td>
            <td>{h.text}</td>
            <td className="faint">{h.source}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
