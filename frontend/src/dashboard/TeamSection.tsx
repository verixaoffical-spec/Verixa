import { useEffect, useState, type FormEvent } from 'react';
import { ApiError, api, type AuditItem, type GivenRole, type Role, type Team } from './api';
import { Section } from './connection';
import { icons } from './icons';
import { useToast } from './Toast';

const CAN: Record<GivenRole, string> = {
  viewer: 'Looks at everything, changes nothing.',
  member: 'Runs tests, edits the Test Library, decides drafts and tickets.',
  admin: 'Does what a member does, connects GitHub and Jira, and manages people.',
};
const ROLE_NAME: Record<Role, string> = { viewer: 'Viewer', member: 'Member', admin: 'Admin', owner: 'Owner' };

// "team.role_changed" is shown as "Team role changed"
const actionText = (action: string) => {
  const words = action.replace(/[._]/g, ' ');
  return words[0].toUpperCase() + words.slice(1);
};

// The people in the workspace, the invitations, and what everybody did. The server decides who may do what;
// this page only leaves out the buttons it would refuse.
export default function TeamSection({ hidden }: { hidden: boolean }) {
  const toast = useToast();
  const [team, setTeam] = useState<Team | null>(null);
  const [failed, setFailed] = useState(false);
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<GivenRole>('member');
  const [error, setError] = useState('');               // about the invitation form
  const [asking, setAsking] = useState<number | 'leave' | null>(null);  // the person about to be removed, or leaving
  const [busy, setBusy] = useState(false);
  const [log, setLog] = useState<{ items: AuditItem[]; next: number | null } | null>(null);  // null: not opened

  async function load() {
    setFailed(false);
    try {
      setTeam(await api.team());
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) setFailed(true);  // 401: App.tsx sends the person to log in
    }
  }

  useEffect(() => {
    if (hidden) return;
    setError('');
    setAsking(null);
    setLog(null);
    load();
  }, [hidden]);

  // Runs a call and says true when it worked. The list is read again either way: a refusal often means it was out of date.
  async function run(call: () => Promise<unknown>, done: string, onError: (message: string) => void = toast): Promise<boolean> {
    if (busy) return false;
    setBusy(true);
    try {
      await call();
      toast(done);
      return true;
    } catch (err) {
      if (!(err instanceof ApiError)) onError('Cannot reach Verixa. Check your connection and try again');
      else if (err.status !== 401) onError(err.detail?.message ?? err.message);
      return false;
    } finally {
      setAsking(null);
      await load();
      setBusy(false);
    }
  }

  async function onInvite(e: FormEvent) {
    e.preventDefault();
    if (!email.trim()) return setError('Enter an email address');
    setError('');
    if (await run(() => api.invite(email.trim(), role), 'Invitation sent', setError)) setEmail('');
  }

  // Another workspace means another project everywhere in the app, so the page starts again
  async function moveTo(call: () => Promise<unknown>, done: string) {
    if (await run(call, done)) location.reload();
  }

  async function openLog(before?: number) {
    try {
      const page = await api.auditLog(before);
      setLog(old => ({ items: before && old ? [...old.items, ...page.items] : page.items, next: page.next }));
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) toast((err as Error).message);
    }
  }

  if (!team) {
    return (
      <Section icon={icons.user} title="Team" hint="People who share this workspace">
        {failed
          ? <><p className="hintline">Your team could not be loaded.</p>
              <div className="sec-actions"><button type="button" className="btn ghost" onClick={load}>Try again</button></div></>
          : <p className="hintline" role="status">Loading your team</p>}
      </Section>
    );
  }

  const owner = team.role === 'owner', manager = owner || team.role === 'admin';
  // Nobody manages a role as high as their own
  const mayManage = (r: Role) => r !== 'owner' && (owner || (team.role === 'admin' && r !== 'admin'));
  const givable: GivenRole[] = owner ? ['viewer', 'member', 'admin'] : ['viewer', 'member'];

  return (
    <>
      {team.received.length > 0 && (
        <Section icon={icons.user} title="Invitations for you" hint="Joining shows you that workspace's project">
          <ul className="people">
            {team.received.map(i => (
              <li key={i.id}>
                <span className="who"><b>{i.workspace}</b><small>Invites you as {ROLE_NAME[i.role]}</small></span>
                <span className="person-acts">
                  <button type="button" className="btn sm" disabled={busy}
                          onClick={() => moveTo(() => api.answerInvitation(i.id, 'accept'), 'You joined the workspace')}>Join</button>
                  <button type="button" className="btn sm ghost" disabled={busy}
                          onClick={() => run(() => api.answerInvitation(i.id, 'decline'), 'Invitation declined')}>Decline</button>
                </span>
              </li>
            ))}
          </ul>
        </Section>
      )}

      <Section icon={icons.user} title="Team" hint={owner ? 'People who share your workspace' : `The workspace of ${team.workspace.name}`}>
        <ul className="people" aria-label="People">
          {team.members.map(m => (
            <li key={m.id}>
              <span className="who"><b>{m.name}{m.you && ' (you)'}</b>{m.email && <small>{m.email}</small>}</span>
              <span className="person-acts">
                {asking === m.id ? (
                  <>
                    <button type="button" className="btn sm danger-solid" disabled={busy} autoFocus
                            onClick={() => run(() => api.removeMember(m.id), `${m.name} was removed`)}>Remove {m.name}</button>
                    <button type="button" className="btn sm ghost" onClick={() => setAsking(null)}>Keep</button>
                  </>
                ) : mayManage(m.role) ? (
                  <>
                    <select aria-label={`Role of ${m.name}`} value={m.role} disabled={busy}
                            onChange={e => run(() => api.changeRole(m.id, e.target.value as GivenRole), 'Role changed')}>
                      {givable.map(r => <option key={r} value={r}>{ROLE_NAME[r]}</option>)}
                    </select>
                    <button type="button" className="btn sm ghost danger" aria-label={`Remove ${m.name}`} disabled={busy}
                            onClick={() => setAsking(m.id)}>Remove</button>
                  </>
                ) : <span className="hintline">{ROLE_NAME[m.role]}</span>}
              </span>
            </li>
          ))}
          {team.invitations.map(i => (
            <li key={'i' + i.id}>
              <span className="who"><b>{i.email}</b>
                <small>{i.expired ? 'Invitation expired. Invite them again to renew it' : `Invited as ${ROLE_NAME[i.role]}, not joined yet`}</small></span>
              {mayManage(i.role) && (
                <span className="person-acts">
                  <button type="button" className="btn sm ghost danger" aria-label={`Withdraw the invitation of ${i.email}`} disabled={busy}
                          onClick={() => run(() => api.withdrawInvitation(i.id), 'Invitation withdrawn')}>Withdraw</button>
                </span>
              )}
            </li>
          ))}
        </ul>

        {manager && (
          <form className="sec-form invite" noValidate onSubmit={onInvite}>
            <label className="field">Invite by email address
              <input type="email" autoComplete="off" maxLength={254} value={email} placeholder="name@company.com"
                     aria-invalid={!!error} aria-describedby="inviteErr" onChange={e => { setEmail(e.target.value); setError(''); }} />
              {error && <p className="form-err" id="inviteErr" role="alert">{error}</p>}
            </label>
            <label className="field">Role
              <select value={role} aria-describedby="roleCan" onChange={e => setRole(e.target.value as GivenRole)}>
                {givable.map(r => <option key={r} value={r}>{ROLE_NAME[r]}</option>)}
              </select>
            </label>
            <p className="hintline" id="roleCan">{CAN[role]}</p>
            <div className="sec-actions"><button className="btn" disabled={busy}>Send invitation</button></div>
          </form>
        )}

        {!owner && (
          <div className="sec-actions">
            {asking === 'leave' ? (
              <>
                <button type="button" className="btn danger-solid" disabled={busy} autoFocus
                        onClick={() => moveTo(api.leaveTeam, 'You left the workspace')}>Leave this workspace</button>
                <button type="button" className="btn ghost" onClick={() => setAsking(null)}>Stay</button>
              </>
            ) : <button type="button" className="btn ghost danger" disabled={busy} onClick={() => setAsking('leave')}>Leave workspace</button>}
          </div>
        )}
      </Section>

      {manager && (
        <Section icon={icons.file} title="Activity" hint="Who did what in this workspace">
          {!log ? (
            <button type="button" className="btn ghost" onClick={() => openLog()}>Show activity</button>
          ) : !log.items.length ? (
            <p className="hintline">Nothing yet. Connecting a repository, running tests and inviting people are recorded here.</p>
          ) : (
            <>
              <ul className="people" aria-label="Activity">
                {log.items.map(i => (
                  <li key={i.id}>
                    <span className="who"><b>{actionText(i.action)}</b><small>{[i.who, i.target].filter(Boolean).join(', ')}</small></span>
                    {i.at && <time className="hintline" dateTime={i.at}>{new Date(i.at).toLocaleString()}</time>}
                  </li>
                ))}
              </ul>
              {log.next && <div className="sec-actions"><button type="button" className="btn ghost" onClick={() => openLog(log.next!)}>Show older</button></div>}
            </>
          )}
        </Section>
      )}
    </>
  );
}
