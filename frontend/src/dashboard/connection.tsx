import type { ReactNode } from 'react';

// The repository and Jira project this account is connected to
export interface Link {
  repo: string;
  jiraKey: string;
  project: string;  // "Project name (KEY)"
  prComments?: boolean;  // T-067: Verixa comments its risk under each pull request
}

// off: no webhook. wait: created, no delivery from GitHub yet. ok: GitHub's test delivery arrived.
export type HookState = 'off' | 'wait' | 'ok';

export const hookLabel = (hook: HookState) =>
  hook === 'ok' ? 'Webhook verified' : hook === 'wait' ? 'Webhook waiting' : 'No webhook';

// One block of a settings page: its name on the left, its content on the right
export function Section({ icon, title, hint, children }: { icon: ReactNode; title: string; hint: string; children: ReactNode }) {
  return (
    <div className="sec is-active">
      <div className="lab"><span className="lic">{icon}</span><div><b>{title}</b><small>{hint}</small></div></div>
      <div>{children}</div>
    </div>
  );
}

// A small status pill with a green dot when on
export function Chip({ on, children }: { on: boolean; children: ReactNode }) {
  return <span className={'chip' + (on ? ' on' : '')}><i></i><span>{children}</span></span>;
}
