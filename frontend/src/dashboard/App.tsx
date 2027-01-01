import { Component, lazy, Suspense, useEffect, useRef, useState, type ReactNode } from 'react';
import { api, signOut, whenSessionLost, type Account, type Session } from './api';
import ConnectView from './ConnectView';
import Guide from './Guide';
import LibraryView from './LibraryView';
import Rail, { type View } from './Rail';
import ProfileView from './ProfileView';
import SecurityView from './SecurityView';
import type { HookState, Link } from './connection';
import { useLibrary } from './useLibrary';
import { useToast } from './Toast';
import { loader } from '../shared/loader';
import { urlError } from '../shared/urlError';

// Set when this page leaves on purpose, so the "unsaved changes" prompt stays quiet
let leaving = false;
function leave(url: string) {
  leaving = true;
  location.replace(url);
}
const goLogin = (flag: string) => leave(`/login?${flag}&next=${encodeURIComponent(location.pathname)}${location.hash}`);

// T-057: the three heavy views (charts, graph, logs, tables) load their code on first open; once the page is idle they
// are fetched ahead, so switching to them stays instant. Risk Analysis mounts once a repository is linked (its live
// socket toasts anywhere) or on its first visit, and stays mounted, as before. Profile and Security are small: eager.
const later = {
  risk: () => import('./RiskView'),
  tests: () => import('./TestsView'),
  agents: () => import('./AgentsView'),
  jira: () => import('./JiraView'),
  memory: () => import('./MemoryView'),
};
const RiskView = lazy(later.risk);
const TestsView = lazy(later.tests);
const AgentsView = lazy(later.agents);
const JiraView = lazy(later.jira);
const MemoryView = lazy(later.memory);
const prefetch = () => Object.values(later).forEach(load => load().catch(() => {}));  // a failed fetch retries on open

// A lazy view whose code cannot be downloaded (flaky network, or a new release replaced the files under an open tab)
// would otherwise unmount the whole app: show a message with Reload in its place instead.
class ViewError extends Component<{ children: ReactNode; hidden?: boolean }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    if (this.state.failed && this.props.hidden) return null;
    return this.state.failed
      ? <section className="workspace" role="alert"><p>This page could not load. Check your connection and reload.</p>
          <button type="button" className="btn" onClick={() => location.reload()}>Reload</button></section>
      : this.props.children;
  }
}

const wait = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));
const VIEWS: View[] = ['connect', 'library', 'security', 'risk', 'tests', 'agents', 'jira', 'memory', 'profile'];
const viewFromHash = (): View => {
  const wanted = location.hash.slice(1) as View;
  return VIEWS.includes(wanted) ? wanted : 'connect';
};

export default function App() {
  const toast = useToast();
  const library = useLibrary();
  const [view, setView] = useState<View>(viewFromHash);
  const [account, setAccount] = useState<Account | null>(null);
  const [github, setGithub] = useState<Session['github']>(null);
  const [atlassian, setAtlassian] = useState<Session['atlassian']>(null);
  const [link, setLink] = useState<Link | null>(null);
  const [hook, setHook] = useState<HookState>('off');
  const [canConnect, setCanConnect] = useState(true);  // members and viewers do not choose the repository
  const [guidesSeen,setGuidesSeen] = useState<string[] | null>(null);  // null until the session is loaded
  const opened = useRef(new Set<View>());
  opened.current.add(view);
  // Shown only if the open view's code is still on its way (a slow network before the idle prefetch finished)
  const waiting = (v: View | View[]) => ([] as View[]).concat(v).includes(view)
    ? <section className="workspace" role="status" aria-label="Loading"><span className="spin" aria-hidden="true"></span></section> : null;

  // The view is kept in the address (#connect or #library), so a refresh or a shared link reopens it
  function show(next: View) {
    if (location.hash !== '#' + next) history.replaceState(null, '', '#' + next);
    setView(next);
    scrollTo(0, 0);
  }

  // ---- loading the session on start ----
  const booted = useRef(false);
  useEffect(() => {
    if (booted.current) return;
    booted.current = true;
    boot();
  }, []);

  async function boot() {
    const error = new URLSearchParams(location.search).get('error');  // from a failed GitHub or Atlassian sign in
    if (error) history.replaceState(null, '', location.pathname + location.hash);

    // Try three times, in case the server is restarting
    let s: Session | null = null;
    for (let attempt = 0; attempt < 3 && !s; attempt++) {
      try {
        s = await api.session();
      } catch {
        if (attempt < 2) await wait(800 * (attempt + 1));
      }
    }
    if (!s) {
      await loader.hide();
      toast('Cannot reach the Verixa server. Check your connection and reload', { label: 'Reload', run: () => location.reload() });
      return;
    }
    // The server already guards this page. This catches a session that ended between the page and this call.
    if (!s.account) return goLogin('expired');

    setAccount(s.account);
    setGithub(s.github);
    setAtlassian(s.atlassian);
    await loader.hide();
    setGuidesSeen(s.guides_seen);
    (window.requestIdleCallback ?? setTimeout)(prefetch);
    if (error) toast(urlError(error));

    // Security settings and the profile open whatever is linked. The address is read now: it may have changed while loading.
    const wanted = location.hash.slice(1);
    const open = (next: View) => show(location.hash === '#security' ? 'security' : location.hash === '#profile' ? 'profile' : next);
    const p = s.project;
    // In somebody else's workspace the project works with that workspace's links, so a person needs none of their own
    const guest = !!s.workspace && s.workspace.role !== 'owner';
    setCanConnect(!s.workspace || s.workspace.role === 'owner' || s.workspace.role === 'admin');
    if (!(guest && p) && (!s.github || !s.atlassian)) {
      // Asking for the Test Library or Risk Analysis before linking shows their "connect first" screen
      open(wanted === 'library' || wanted === 'risk' || wanted === 'tests' || wanted === 'agents' || wanted === 'jira' ? wanted : 'connect');
      return;
    }
    if (!p) return open('connect');
    setLink({ repo: p.repo, jiraKey: p.jira_key, project: `${p.jira_name} (${p.jira_key})`, prComments: p.pr_comments });
    setHook(p.webhook_verified ? 'ok' : 'wait');
    library.load(s);
    open(wanted === 'connect' ? 'connect' : wanted === 'risk' || wanted === 'tests' || wanted === 'agents' || wanted === 'jira' ? wanted : 'library');
  }

  // ---- the session ending while the page is open ----
  const unsaved = useRef(0);
  unsaved.current = library.changes;
  const lostShown = useRef(false);
  useEffect(() => {
    whenSessionLost(() => {
      // Unsaved library work is never thrown away without asking
      if (!unsaved.current) return goLogin('expired');
      if (lostShown.current) return;
      lostShown.current = true;
      toast('Your session ended. Log in again in a new tab, then confirm here. Your changes are kept', {
        label: 'Log in',
        run: () => { lostShown.current = false; window.open('/login', '_blank', 'noopener'); },
      });
    });
  }, []);

  // ---- browser events ----
  useEffect(() => {
    const onHashChange = () => setView(viewFromHash());
    // Back after signing out can restore a frozen copy of this page. Check with the server again.
    const onPageShow = (e: PageTransitionEvent) => { if (e.persisted) location.reload(); };
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (unsaved.current && !leaving) { e.preventDefault(); e.returnValue = ''; }
    };
    // A file dropped outside the drop zones must not open in the browser and lose the page
    const stopDrop = (e: DragEvent) => e.preventDefault();

    addEventListener('hashchange', onHashChange);
    addEventListener('pageshow', onPageShow);
    addEventListener('beforeunload', onBeforeUnload);
    addEventListener('dragover', stopDrop);
    addEventListener('drop', stopDrop);
    return () => {
      removeEventListener('hashchange', onHashChange);
      removeEventListener('pageshow', onPageShow);
      removeEventListener('beforeunload', onBeforeUnload);
      removeEventListener('dragover', stopDrop);
      removeEventListener('drop', stopDrop);
    };
  }, []);

  // Ctrl+Enter (Cmd+Enter on a Mac) confirms the import
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && view === 'library') {
        e.preventDefault();
        library.confirm();
      }
    };
    addEventListener('keydown', onKeyDown);
    return () => removeEventListener('keydown', onKeyDown);
  });

  function onSignedOut() {
    loader.show('Signing you out');
    leave('/login?signed_out');
  }

  return (
    <div className="app">
      <Rail view={view} onView={show} account={account} unsavedChanges={library.changes} onSignedOut={onSignedOut} />
      <main>
        <ConnectView hidden={view !== 'connect'} account={account} github={github} atlassian={atlassian} link={link} hook={hook} canConnect={canConnect}
                     onConnected={(newLink, newHook) => { setLink(newLink); setHook(newHook); }}
                     onChangeRepo={() => { setLink(null); setHook('off'); }}
                     onOpenLibrary={() => show('library')} />
        <LibraryView hidden={view !== 'library'} link={link} hook={hook} library={library} onGoConnect={() => show('connect')} />
        <ViewError hidden={view !== 'risk'}><Suspense fallback={waiting('risk')}>
          {/* mounted once linked even while hidden: its live socket says "PR analysed" wherever the person is */}
          {(link || opened.current.has('risk')) && <RiskView hidden={view !== 'risk'} link={link} hook={hook} onGoConnect={() => show('connect')} />}
        </Suspense></ViewError>
        {/* mounted only while open: it reloads on every show anyway, and one .rnav tab bar in the page at a time.
            One boundary each, so a failed download of one view does not block the other */}
        <ViewError hidden={view !== 'tests'}><Suspense fallback={waiting('tests')}>
          {view === 'tests' && <TestsView hidden={false} link={link} onGoConnect={() => show('connect')} />}
        </Suspense></ViewError>
        <ViewError hidden={view !== 'agents'}><Suspense fallback={waiting('agents')}>
          {view === 'agents' && <AgentsView hidden={false} link={link} onGoConnect={() => show('connect')} />}
        </Suspense></ViewError>
        <ViewError hidden={view !== 'jira'}><Suspense fallback={waiting('jira')}>
          {view === 'jira' && <JiraView link={link} onGoConnect={() => show('connect')} />}
        </Suspense></ViewError>
        <ViewError hidden={view !== 'memory'}><Suspense fallback={waiting('memory')}>
          {view === 'memory' && <MemoryView link={link} onGoConnect={() => show('connect')} />}
        </Suspense></ViewError>
        <ProfileView hidden={view !== 'profile'} account={account} onAccount={setAccount}
                     onDeleted={() => { loader.show('Signing you out'); leave('/login?deleted'); }}
                     onSignInAgain={() => signOut().then(() => goLogin('reauth'))} />
        <SecurityView hidden={view !== 'security'} onAccount={setAccount} onSignInAgain={() => signOut().then(() => goLogin('reauth'))} />
      </main>
      <Guide view={view} linked={!!link} seen={guidesSeen} onView={show}
             onSeen={v => setGuidesSeen(pages => [...(pages ?? []), v])} />
    </div>
  );
}
