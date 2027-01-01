/* T-100 QA Memory page: what Verixa remembered from people's decisions on bug tickets (real bug or not a bug), newest
 * first, or searched by meaning: the search ranks entries by how alike their words are, the same way new ticket drafts
 * find "Seen before". Secrets were removed before anything was saved.
 */
import { useEffect, useState } from 'react';
import { ApiError, api, type MemoryItem } from './api';
import { type Link } from './connection';
import { ago } from './riskParts';

export default function MemoryView({ link, onGoConnect }: { link: Link | null; onGoConnect: () => void }) {
  const [q, setQ] = useState('');
  const [kind, setKind] = useState<'' | MemoryItem['kind']>('');
  const [data, setData] = useState<{ items: MemoryItem[]; total: number } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!link) return;
    const t = setTimeout(() => {  // wait for typing to pause before searching
      api.memory(q.trim(), kind).then(d => { setData(d); setError(null); })
        .catch(e => setError(e instanceof ApiError ? e.message : 'Could not read QA Memory'));
    }, q ? 300 : 0);
    return () => clearTimeout(t);
  }, [link, q, kind]);

  if (!link) {
    return (
      <section className="workspace risk">
        <div className="empty"><b>No repository connected</b>QA Memory fills up as you decide on bug tickets.
          <button className="btn sm" onClick={onGoConnect}>Connect a repository</button></div>
      </section>
    );
  }
  return (
    <section className="workspace risk">
      <header className="rpage-head">
        <div>
          <h1>QA Memory</h1>
          <p className="lead">
            Every bug ticket you approve or reject on <b className="mono">{link.repo}</b> is remembered, secrets removed. New
            ticket drafts show the most alike ones as "Seen before", and the Analysis Agent counts confirmed bugs in a
            module's history.
          </p>
        </div>
      </header>
      <section className="rcard" aria-label="QA Memory entries">
        <div className="prs-head">
          <h2 className="rcard-title">{q.trim() ? 'Most alike' : 'Newest'} <span className="muted">· {data?.total ?? 0} remembered</span></h2>
          <div className="prs-tools">
            <input type="search" value={q} maxLength={300} onChange={e => setQ(e.target.value)} placeholder="Search by meaning, e.g. cart total wrong"
                   aria-label="Search QA Memory" />
            <select className="rg-select" value={kind} onChange={e => setKind(e.target.value as typeof kind)} aria-label="Kind of decision">
              <option value="">All decisions</option><option value="real_bug">Real bugs</option><option value="not_a_bug">Not a bug</option>
            </select>
          </div>
        </div>
        {error ? <div className="empty"><b>Could not read it</b>{error}</div>
        : !data ? <div className="empty"><b>Loading</b>Reading QA Memory.</div>
        : !data.items.length ? <div className="empty"><b>{q.trim() ? 'Nothing alike' : 'Nothing remembered yet'}</b>
            {q.trim() ? 'No decision is close enough to this text.' : 'Approve or reject a bug ticket under Test Runs and it appears here.'}</div>
        : (
          <ul className="memory-list">
            {data.items.map(m => (
              <li key={m.id}>
                <span className={'chip ' + (m.kind === 'real_bug' ? 'on' : '')}><i></i>{m.kind === 'real_bug' ? 'Real bug' : 'Not a bug'}</span>
                {' '}{m.pr_number ? `PR #${m.pr_number}` : 'no pull request'}{m.module ? ` · ${m.module}` : ''}
                {m.similarity !== undefined && <span className="muted"> · {Math.round(m.similarity * 100)}% alike</span>}
                {m.created_at && <span className="muted"> · {ago(m.created_at)}</span>}
                <p>{m.text}</p>
              </li>
            ))}
          </ul>
        )}
      </section>
    </section>
  );
}
