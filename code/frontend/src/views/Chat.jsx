import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { Err, FindingList, GuardrailBadge, RunsOnBadge } from '../components'

// How much of the conversation to fold into the next question, and how much of
// each past answer to keep. The backend is stateless — /ask takes one string —
// so multi-turn is this component's job.
//
// History used to be a straight trade: the string sent as `question` was also
// the string embedded for retrieval, so the previous turn that made "and for
// EUR?" answerable also dragged retrieval towards whatever came before it. The
// backend now takes `retrieval_query` separately, so the model gets the
// conversation and the embedding gets the current question alone. History is no
// longer paid for in retrieval quality, which is why four turns is now safe.
const HISTORY_CHOICES = [0, 1, 2, 4]
const ANSWER_CLIP = 320
const STORAGE_KEY = 'libra-assist-chat-v1'
const SETTINGS_KEY = 'libra-assist-settings-v1'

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

/** Read a persisted value, tolerating a corrupt or absent entry. */
function restore(key, fallback) {
  try {
    const raw = localStorage.getItem(key)
    return raw ? { ...fallback, ...JSON.parse(raw) } : fallback
  } catch {
    return fallback
  }
}

const SAVED = restore(SETTINGS_KEY, {
  agent: 'default', useRag: true, mode: 'local', topK: 5, historyTurns: 2,
  perSourceLimit: 2, hybrid: true, guardrails: true,
})

export default function Chat({ agents, hostedOnly = [], foundry }) {
  const [messages, setMessages] = useState(() => restore(STORAGE_KEY, { m: [] }).m || [])
  const [question, setQuestion] = useState('')
  const [agent, setAgent] = useState(SAVED.agent)
  const [useRag, setUseRag] = useState(SAVED.useRag)
  const [factCheck, setFactCheck] = useState(false)
  const [mode, setMode] = useState(SAVED.mode)
  const [topK, setTopK] = useState(SAVED.topK)
  const [temp, setTemp] = useState(null)             // null until a persona is loaded
  const [historyTurns, setHistoryTurns] = useState(SAVED.historyTurns)
  const [perSourceLimit, setPerSourceLimit] = useState(SAVED.perSourceLimit)
  const [hybrid, setHybrid] = useState(SAVED.hybrid)
  const [guardrails, setGuardrails] = useState(SAVED.guardrails)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [speaking, setSpeaking] = useState(null)     // index whose audio is playing
  const [synthesizing, setSynthesizing] = useState(null)  // index waiting on Azure
  const [speechError, setSpeechError] = useState(null)
  const endRef = useRef(null)
  const audioRef = useRef(null)
  const speechRun = useRef(0)                        // invalidates in-flight synthesis

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages, busy])

  // Persist the conversation and the toolbar. A reload used to lose the whole
  // thread, which during a demo means re-typing the question that set it up.
  // Quota is the one real failure here: a long thread with full retrieval
  // payloads can exceed it, so we keep the last 40 turns and fail quietly.
  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ m: messages.slice(-40) }))
    } catch { /* quota exceeded — the conversation on screen is unaffected */ }
  }, [messages])

  useEffect(() => {
    try {
      localStorage.setItem(SETTINGS_KEY, JSON.stringify({
        agent, useRag, mode, topK, historyTurns, perSourceLimit, hybrid, guardrails,
      }))
    } catch { /* not worth interrupting the user over */ }
  }, [agent, useRag, mode, topK, historyTurns, perSourceLimit, hybrid, guardrails])

  function clearConversation() {
    stopSpeech()
    setMessages([])
    try { localStorage.removeItem(STORAGE_KEY) } catch { /* nothing to undo */ }
  }

  // --- speech ---------------------------------------------------------------
  // /tools/speak returns WAV bytes from Azure AI Speech. A Foundry AIServices
  // resource already includes Speech, so this usually needs no extra credential
  // — and when it does, the 503 says exactly which one is missing. We surface
  // that message rather than leaving a button that silently does nothing.
  //
  // Synthesis is not instant: a full answer takes several seconds (longer on the
  // first call of a session). That gap is why `speechRun` exists. Nothing here
  // can cancel an HTTP request already in flight, so instead every call stamps a
  // ticket, and a response whose ticket is stale is thrown away rather than
  // played. Without it, pressing stop during the wait left the request running
  // and the audio started anyway, seconds after being cancelled.
  function stopSpeech() {
    speechRun.current += 1                           // invalidate anything in flight
    const audio = audioRef.current
    if (audio) {
      audio.pause()
      URL.revokeObjectURL(audio.src)
      audioRef.current = null
    }
    setSpeaking(null)
    setSynthesizing(null)
  }

  useEffect(() => stopSpeech, [])                    // never leave audio playing on unmount

  async function speak(index, text) {
    // Same button again — while waiting or while playing — means stop.
    if (speaking === index || synthesizing === index) { stopSpeech(); return }
    stopSpeech()
    const ticket = speechRun.current
    setSpeechError(null)
    setSynthesizing(index)
    try {
      const blob = await api.speak({ text })
      if (ticket !== speechRun.current) return       // cancelled while we waited
      const url = URL.createObjectURL(blob)
      const audio = new Audio(url)
      audioRef.current = audio
      audio.onended = () => { URL.revokeObjectURL(url); audioRef.current = null; setSpeaking(null) }
      audio.onerror = () => { setSpeechError('The browser could not play the returned audio.'); stopSpeech() }
      await audio.play()
      if (ticket !== speechRun.current) return       // stopped between play() and here
      setSynthesizing(null)
      setSpeaking(index)
    } catch (e) {
      if (ticket !== speechRun.current) return       // a cancelled request is not an error
      setSpeechError(e.message)
      setSynthesizing(null)
      setSpeaking(null)
    }
  }

  // --- asking ---------------------------------------------------------------
  async function send() {
    const text = question.trim()
    if (!text || busy) return
    const sent = buildQuestion(messages, text, historyTurns)
    setQuestion(''); setError(null); setBusy(true)
    setMessages((m) => [...m, { role: 'user', text, withHistory: sent !== text }])
    try {
      const data = await api.ask({
        question: sent, use_rag: useRag, top_k: Number(topK), agent, agent_mode: mode,
        fact_check: factCheck,
        // The model reads the conversation; retrieval embeds only what was just
        // asked. Sending both is what lets history grow without dragging the
        // search towards the earlier turns.
        ...(sent === text ? {} : { retrieval_query: text }),
        // A number input yields a string, and "0" is truthy — so compare the
        // number. 0 means "no cap" and must omit the field, not send zero,
        // which the API rejects.
        ...(Number(perSourceLimit) >= 1 ? { per_source_limit: Number(perSourceLimit) } : {}),
        hybrid,
        guardrails,
        // Omitted entirely when untouched, so the persona file stays in charge —
        // sending a number here would silently override whatever the JSON says.
        ...(temp === null ? {} : { temperature: Number(temp) }),
      })
      setMessages((m) => [...m, { role: 'bot', data, askedText: text }])
    } catch (e) {
      setMessages((m) => [...m, { role: 'err', text: e.message }])
      setError(e.message)
    } finally { setBusy(false) }
  }

  const all = [...agents, ...hostedOnly]
  const current = all.find((a) => a.name === agent)

  // Three states, not two. `available === false` is not "we don't know" — it is a
  // definite no: the Agent Service cannot be reached from here at all, whichever agent
  // you pick, because a key was used where Entra is required. Offering the lane anyway
  // is how you get a 503 in the chat window instead of a greyed-out option.
  const foundryReachable = foundry?.available                 // true | false | undefined
  const isHosted = current?.runs_on === 'both' || current?.runs_on === 'foundry'
  const localImpossible = current?.runs_on === 'foundry'      // no JSON file to run here
  const foundryBlocked =
    foundryReachable === false ||                             // no identity — nothing can
    (foundryReachable === true && !isHosted)                  // reachable, but not deployed
  const foundryWhy =
    foundryReachable === false
      ? (foundry?.reason || 'The Agent Service cannot be reached from here.')
      : 'Not deployed to Foundry — deploy it from the Agents view'

  // Adopt the selected persona's temperature. This is why the box tracks the JSON
  // file: switch persona (or reload after editing it) and the control shows what
  // the file now says, rather than stranding you on a stale number.
  useEffect(() => {
    setTemp(current?.temperature ?? null)
  }, [agent, current?.temperature])   // eslint-disable-line react-hooks/exhaustive-deps

  // Keep the mode legal whenever the selected agent changes.
  useEffect(() => {
    if (foundryBlocked && mode === 'foundry') setMode('local')
    else if (localImpossible && mode !== 'foundry') setMode('foundry')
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
        <label className="check" style={{ margin: 0 }} title="Retrieve from your documents and ground the answer">
          <input type="checkbox" checked={useRag} onChange={(e) => setUseRag(e.target.checked)} />
          use RAG
        </label>
        <label className="check" style={{ margin: 0 }}
               title="After answering, verify the answer against the open web and attach a verdict">
          <input type="checkbox" checked={factCheck} onChange={(e) => setFactCheck(e.target.checked)} />
          fact-check
        </label>
        <select value={mode} onChange={(e) => setMode(e.target.value)} style={{ minWidth: '9rem' }}
                title="Where the loop executes">
          <option value="local" disabled={localImpossible}
                  title={localImpossible ? 'This agent has no local JSON file' : ''}>
            local agent
          </option>
          <option value="foundry" disabled={foundryBlocked} title={foundryBlocked ? foundryWhy : ''}>
            Foundry agent{foundryReachable === false ? ' — no identity'
                          : foundryBlocked ? ' — not deployed' : ''}
          </option>
        </select>
        <select value={historyTurns} onChange={(e) => setHistoryTurns(Number(e.target.value))}
                title="How many previous exchanges to send with the question. The backend keeps no state — this is what makes a follow-up work.">
          {HISTORY_CHOICES.map((n) => (
            <option key={n} value={n}>{n === 0 ? 'no history' : `${n} turn${n > 1 ? 's' : ''} of history`}</option>
          ))}
        </select>
        <label className="num-ctl" title="How many passages to retrieve and put in the prompt">
          top k
          <input type="number" min="1" max="10" value={topK}
                 onChange={(e) => setTopK(e.target.value)} />
        </label>
        <label className="num-ctl"
               title="At most this many chunks from any one document. 0 turns the cap off. A question needing four documents loses the fourth when two documents contribute two chunks each.">
          per doc
          <input type="number" min="0" max="5" value={perSourceLimit}
                 onChange={(e) => setPerSourceLimit(e.target.value)} />
        </label>
        <label className="check" style={{ margin: 0 }}
               title="Also match the amounts, percentages and codes in the question literally — the tokens embeddings handle worst">
          <input type="checkbox" checked={hybrid} onChange={(e) => setHybrid(e.target.checked)} />
          hybrid
        </label>
        {/* The security dial, alongside the retrieval ones on purpose: the point
            of the demo is asking the same attack twice and watching it land. */}
        <label className={`check${guardrails ? '' : ' check-warn'}`} style={{ margin: 0 }}
               title="The three security checkpoints — question, retrieved passages, answer. Turn this off and ask an attack from data/redteam.md to see what an unguarded pipeline does with it. The policy is in the Governance view.">
          <input type="checkbox" checked={guardrails}
                 onChange={(e) => setGuardrails(e.target.checked)} />
          guardrails
        </label>
        <button className="btn btn-outline btn-sm" onClick={clearConversation}
                disabled={!messages.length} title="Clear the conversation and its saved copy">
          clear
        </button>

        {/* Temperature, overridable per request. It starts at whatever the persona
            JSON says and follows the persona when you switch — so the default is
            always the file's, and any other value is visibly your doing. */}
        <label className="num-ctl"
               title={mode === 'foundry'
                 ? 'Ignored in Foundry mode — the hosted run does not take a temperature'
                 : 'Randomness of word choice. 0 = always the likeliest next token; higher = more varied. It does not change the retrieved facts.'}>
          temp
          <input type="number" min="0" max="2" step="0.1"
                 value={temp ?? ''} disabled={mode === 'foundry'}
                 onChange={(e) => setTemp(e.target.value === '' ? null : e.target.value)} />
        </label>
        {temp !== null && current?.temperature != null
          && Number(temp) !== Number(current.temperature) && (
          <button className="btn btn-outline btn-sm"
                  onClick={() => setTemp(current.temperature)}
                  title={`Back to what ${current.name}.json says`}>
            reset to {current.temperature}
          </button>
        )}
        {foundryReachable === false && (
          <span className="badge muted" title={foundryWhy}>
            hosted agents off — key auth
          </span>
        )}
        {current && <span className="badge muted" title={current.description}>temp {current.temperature ?? '—'}</span>}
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
          const guard = d.guardrails
          const quarantined = (guard?.findings || []).filter((f) => f.action === 'quarantine')

          return (
            <div className={`msg bot${nothing ? ' bot-empty' : ''}${guard?.blocked ? ' bot-blocked' : ''}`} key={i}>
              {guard?.blocked && (
                <div className="blocked-note">
                  <strong>
                    {guard.blocked_at === 'input' ? 'Refused before anything ran.'
                      : guard.blocked_at === 'context' ? 'Every retrieved passage was quarantined.'
                      : 'The answer was withheld.'}
                  </strong>{' '}
                  {guard.blocked_at === 'output'
                    ? <>The model produced an answer and an output rule stopped it reaching you.
                        The rule and the reason are below; the answer itself is not, which is the
                        point of the rule.</>
                    : <>No model call was made and nothing was billed. The rules that fired are
                        listed below — turn <b>guardrails</b> off in the toolbar to see what this
                        same question does to an unguarded pipeline.</>}
                </div>
              )}

              {quarantined.length > 0 && !guard?.blocked && (
                <div className="blocked-note quarantine-note">
                  <strong>{quarantined.length} passage{quarantined.length > 1 ? 's' : ''} quarantined.</strong>{' '}
                  A retrieved document contained instructions addressed to the assistant rather
                  than to a reader. It was dropped and the answer below was built from what
                  survived — your question was fine, the corpus was not.
                </div>
              )}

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
                <GuardrailBadge report={guard} />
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
                {r?.hybrid && r.keyword_terms?.length > 0 && (
                  <span className="badge muted"
                        title={`Matched literally as well as semantically: ${r.keyword_terms.join(', ')}`}>
                    hybrid · {r.keyword_terms.join(' ')}
                  </span>
                )}
                {r?.diversity_dropped > 0 && (
                  <span className="badge muted"
                        title={`${r.diversity_dropped} chunk(s) skipped because their document had already contributed ${r.per_source_limit}. That is what makes room for another document.`}>
                    {r.diversity_dropped} deduped
                  </span>
                )}
                <button className="btn btn-outline btn-sm speak-btn"
                        onClick={() => speak(i, d.answer)}
                        title={synthesizing === i
                          ? 'Azure is generating the audio — click to cancel'
                          : speaking === i ? 'Stop playback'
                          : 'Read this answer aloud with Azure AI Speech'}>
                  {synthesizing === i
                    ? <><span className="spin" /> synthesizing…</>
                    : speaking === i ? '■ stop' : '▶ listen'}
                </button>
              </div>

              {guard?.findings?.length > 0 && (
                <details className="sources" open={guard.blocked}>
                  <summary>
                    what the guardrails found
                    {' '}({guard.findings.length} finding{guard.findings.length > 1 ? 's' : ''},
                    {' '}{guard.duration_ms} ms)
                  </summary>
                  <FindingList findings={guard.findings} />
                </details>
              )}

              {d.fact_check && (
                <div className="src" style={{ marginTop: '.55rem',
                     borderLeftColor: d.fact_check.verdict === 'supported' ? 'var(--c-teal)'
                       : d.fact_check.verdict === 'contradicted' ? 'var(--c-crimson)' : 'var(--c-gold)' }}>
                  <span className={`badge ${d.fact_check.verdict === 'contradicted' ? 'crimson'
                    : d.fact_check.verdict === 'supported' ? '' : 'gold'}`}>
                    fact-check: {d.fact_check.verdict}
                  </span>{' '}
                  <span className="faint">{d.fact_check.confidence} confidence · {d.fact_check.evidence_from}</span>
                  {d.fact_check.error
                    ? <div className="faint" style={{ marginTop: '.3rem' }}>{d.fact_check.error}</div>
                    : <div style={{ marginTop: '.3rem' }}>{d.fact_check.reasoning}</div>}
                  {d.fact_check.sources?.length > 0 && (
                    <ul className="faint" style={{ margin: '.35rem 0 0', paddingLeft: '1.1rem' }}>
                      {d.fact_check.sources.map((sc) => (
                        <li key={sc.rank}>
                          <a href={sc.url} target="_blank" rel="noreferrer">{sc.title || sc.url}</a>
                          {' '}{sc.used ? `(${sc.chars_read} chars read)` : '(could not be read)'}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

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

      {speechError && (
        <div className="speech-err">
          <strong>Could not speak that:</strong> {speechError}
        </div>
      )}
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
