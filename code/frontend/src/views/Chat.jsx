import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { Err, RunsOnBadge } from '../components'

// How much of the conversation to fold into the next question, and how much of
// each past answer to keep. The backend is stateless — /ask takes one string —
// so multi-turn is this component's job.
//
// The catch, and it is worth understanding rather than hiding: the string sent
// as `question` is also the string that gets embedded for retrieval. Including
// the previous turn genuinely helps a follow-up like "and for EUR?", which is
// meaningless on its own; including six turns starts to drown the actual
// question in old text and retrieval drifts. Two exchanges, with past answers
// clipped, is the compromise. The selector lets a reviewer watch it matter.
const HISTORY_CHOICES = [0, 1, 2, 4]
const ANSWER_CLIP = 320

function buildQuestion(messages, text, turns) {
  if (!turns) return text
  const pairs = []
  for (let i = messages.length - 1; i >= 0 && pairs.length < turns; i--) {
    if (messages[i].role !== 'bot') continue
    const answer = messages[i].data?.answer || ''
    const question = messages[i].askedText
    if (!question) continue
    pairs.unshift(
      `User: ${question}\nAssistant: ${answer.length > ANSWER_CLIP ? `${answer.slice(0, ANSWER_CLIP)}…` : answer}`,
    )
  }
  if (!pairs.length) return text
  return `CONVERSATION SO FAR:\n${pairs.join('\n\n')}\n\nCURRENT QUESTION:\n${text}`
}

/** Which documents grounded an answer, collapsed from chunk level to document level. */
function documentsUsed(retrieved) {
  const byDoc = new Map()
  for (const hit of retrieved) {
    const key = hit.source || 'unknown'
    const existing = byDoc.get(key)
    if (existing) {
      existing.chunks += 1
      existing.best = Math.max(existing.best, hit.score)
    } else {
      byDoc.set(key, {
        source: key, title: hit.title, effective: hit.effective,
        status: hit.status, product: hit.product, best: hit.score, chunks: 1,
      })
    }
  }
  return [...byDoc.values()].sort((a, b) => b.best - a.best)
}

export default function Chat({ agents, hostedOnly = [], foundry }) {
  const [messages, setMessages] = useState([])
  const [question, setQuestion] = useState('')
  const [agent, setAgent] = useState('default')
  const [useRag, setUseRag] = useState(true)
  const [mode, setMode] = useState('local')
  const [topK, setTopK] = useState(5)
  const [historyTurns, setHistoryTurns] = useState(2)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const endRef = useRef(null)

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages, busy])

  async function send() {
    const text = question.trim()
    if (!text || busy) return
    const sent = buildQuestion(messages, text, historyTurns)
    setQuestion(''); setError(null); setBusy(true)
    setMessages((m) => [...m, { role: 'user', text, withHistory: sent !== text }])
    try {
      const data = await api.ask({
        question: sent, use_rag: useRag, top_k: Number(topK), agent, agent_mode: mode,
      })
      setMessages((m) => [...m, { role: 'bot', data, askedText: text }])
    } catch (e) {
      setMessages((m) => [...m, { role: 'err', text: e.message }])
      setError(e.message)
    } finally { setBusy(false) }
  }

  const all = [...agents, ...hostedOnly]
  const current = all.find((a) => a.name === agent)

  // Where this agent CAN run decides which lanes are offered.
  const hostedKnown = foundry?.available
  const isHosted = current?.runs_on === 'both' || current?.runs_on === 'foundry'
  const localImpossible = current?.runs_on === 'foundry'      // no JSON file to run here
  const foundryBlocked = hostedKnown && !isHosted             // definitely not deployed

  // Keep the mode legal whenever the selected agent changes.
  useEffect(() => {
    if (localImpossible && mode !== 'foundry') setMode('foundry')
    else if (foundryBlocked && mode === 'foundry') setMode('local')
  }, [agent, localImpossible, foundryBlocked])   // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="chat-wrap">
      <div className="chat-bar">
        <select value={agent} onChange={(e) => setAgent(e.target.value)} title="Which persona answers">
          {agents.map((a) => <option key={a.name} value={a.name}>{a.display_name}</option>)}
          {hostedOnly.length > 0 && (
            <optgroup label="hosted in Foundry only">
              {hostedOnly.map((a) => <option key={a.name} value={a.name}>{a.display_name}</option>)}
            </optgroup>
          )}
        </select>
        {current && <RunsOnBadge runsOn={current.runs_on} reason={foundry?.reason} />}
        <label className="check" style={{ margin: 0 }}>
          <input type="checkbox" checked={useRag} onChange={(e) => setUseRag(e.target.checked)} />
          use RAG
        </label>
        <select value={mode} onChange={(e) => setMode(e.target.value)} style={{ minWidth: '9rem' }}
                title="Where the loop executes">
          <option value="local" disabled={localImpossible}
                  title={localImpossible ? 'This agent has no local JSON file' : ''}>
            local agent
          </option>
          <option value="foundry" disabled={foundryBlocked}
                  title={foundryBlocked ? 'Not deployed to Foundry — deploy it from the Agents view' : ''}>
            Foundry agent{foundryBlocked ? ' — not deployed' : ''}
          </option>
        </select>
        <select value={historyTurns} onChange={(e) => setHistoryTurns(Number(e.target.value))}
                title="How many previous exchanges to send with the question. The backend keeps no state — this is what makes a follow-up work.">
          {HISTORY_CHOICES.map((n) => (
            <option key={n} value={n}>{n === 0 ? 'no history' : `${n} turn${n > 1 ? 's' : ''} of history`}</option>
          ))}
        </select>
        <input type="number" min="1" max="10" value={topK} onChange={(e) => setTopK(e.target.value)}
               style={{ width: '4.5rem', flex: '0 0 auto' }} title="Passages to retrieve" />
        <button className="btn btn-outline btn-sm" onClick={() => setMessages([])}>clear</button>
      </div>

      <div className="msgs">
        {messages.length === 0 && (
          <div className="card" style={{ alignSelf: 'center', maxWidth: '46rem', textAlign: 'center' }}>
            <h3>Libra Assist</h3>
            <p className="muted" style={{ margin: 0 }}>
              Ask about deposits and savings. Switch the persona to change how it answers, turn RAG
              off to see the model ungrounded, and ask a follow-up — the previous turns are sent with
              your question, because the backend keeps no conversation of its own.
            </p>
          </div>
        )}

        {messages.map((m, i) => {
          if (m.role === 'user') {
            return (
              <div className="msg user" key={i}>
                {m.text}
                {m.withHistory && <span className="hist-tag" title="The previous turns were sent with this question">+ context</span>}
              </div>
            )
          }
          if (m.role === 'err') return <div className="msg err" key={i}><strong>Request failed:</strong> {m.text}</div>

          const d = m.data
          const r = d.retrieval
          const nothing = r?.nothing_relevant
          const docs = documentsUsed(d.retrieved || [])

          return (
            <div className={`msg bot${nothing ? ' bot-empty' : ''}`} key={i}>
              {nothing && (
                <div className="nothing">
                  <strong>Nothing relevant found.</strong>{' '}
                  {r.rejected_count > 0
                    ? <>The best passage scored <b>{r.best_rejected_score}</b>, below the{' '}
                        <b>{r.min_score}</b> floor, so it was not used. The answer below is a refusal,
                        not a result — no model call was made.</>
                    : <>No passage matched at all.</>}
                </div>
              )}

              {d.answer}

              <div className="msg-meta">
                <span className="badge">{d.agent?.display_name || 'agent'}</span>
                <span className={`badge ${d.augmented ? (nothing ? 'muted' : 'gold') : 'muted'}`}>
                  {!d.augmented ? 'no retrieval' : nothing ? 'refused — nothing retrieved' : `grounded in ${docs.length} document${docs.length > 1 ? 's' : ''}`}
                </span>
                <span className="badge muted">{d.agent?.mode}</span>
                <span className="badge muted">{d.model}</span>
                {d.usage && <span className="badge muted">{d.usage.prompt_tokens}↑ {d.usage.completion_tokens}↓ tokens</span>}
                {r && !nothing && r.rejected_count > 0 && (
                  <span className="badge muted" title={`Below the ${r.min_score} relevance floor`}>
                    {r.rejected_count} dropped
                  </span>
                )}
              </div>

              {docs.length > 0 && (
                <div className="docs">
                  {docs.map((doc) => (
                    <div className="doc" key={doc.source}>
                      <span className="doc-score" title="Best chunk score from this document">{doc.best.toFixed(3)}</span>
                      <span className="doc-title">{doc.title || doc.source}</span>
                      {doc.effective && <span className="badge muted">eff. {doc.effective}</span>}
                      {doc.status && doc.status !== 'current' && <span className="badge gold">{doc.status}</span>}
                      <span className="doc-src">{doc.source} · {doc.chunks} chunk{doc.chunks > 1 ? 's' : ''}</span>
                    </div>
                  ))}
                </div>
              )}

              {d.retrieved?.length > 0 && (
                <details className="sources">
                  <summary>the {d.retrieved.length} passage{d.retrieved.length > 1 ? 's' : ''} in full</summary>
                  {d.retrieved.map((h, j) => (
                    <div className="src" key={h.id}>
                      <span className="score">[{j + 1}] score {h.score.toFixed(4)} · {h.title || h.source}</span>
                      <div>{h.text}</div>
                    </div>
                  ))}
                </details>
              )}

              <details className="sources">
                <summary>the exact prompt that was sent</summary>
                <pre className="out" style={{ marginTop: '.4rem' }}>{`SYSTEM:\n${d.system_prompt}\n\nUSER:\n${d.prompt_sent}`}</pre>
              </details>
            </div>
          )
        })}
        {busy && <div className="msg bot"><span className="spin" /> thinking…</div>}
        <div ref={endRef} />
      </div>

      <Err error={error} />
      <div className="composer">
        <textarea value={question} placeholder="Ask Libra Assist…  (Enter to send, Shift+Enter for a new line)"
                  onChange={(e) => setQuestion(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send() } }} />
        <button className="btn btn-primary" onClick={send} disabled={busy || !question.trim()}>Send</button>
      </div>
    </div>
  )
}
