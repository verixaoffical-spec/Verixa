/* The Connect page's options (T-065 Jira MCP, T-067 GitHub features) and the Team section on Profile (hardening item 4),
 * on the real app and its own SQLite file. Nothing here reaches GitHub or Atlassian: the MCP sign in is only checked up to
 * its link, and "connected" is put into the session answer.
 */
import { expect, test, type Page } from '@playwright/test';
import { closePages, signIn } from './helpers';

test.afterEach(closePages);

const OWNER = 'demo@verixa.dev', GUEST = 'noproject@verixa.dev';
const open = async (page: Page, view: string) => { await page.goto('about:blank'); await page.goto(`/verixa_prototype.html#${view}`); };
const comments = (page: Page) => page.getByRole('checkbox', { name: /Comment on pull requests/ });
const people = (page: Page) => page.getByRole('list', { name: 'People' });

test('Connect: the pull request comment switch is off at first, and what is chosen is kept', async ({ browser, baseURL }) => {
  const { page, problems } = await signIn(browser, OWNER, baseURL!);
  await open(page, 'connect');
  await expect(comments(page)).not.toBeChecked();
  for (const on of [true, false]) {
    await comments(page).click();
    await expect(page.getByText(on ? 'Verixa will comment on pull requests' : 'Pull request comments are off')).toBeVisible();
    await open(page, 'connect');
    await expect(comments(page)).toBeChecked({ checked: on });  // from the server, not from the page
  }
  // negative: a refused change is said and undone
  await page.route('**/api/github/pr-comments', route => route.fulfill({ status: 500, json: { detail: 'The database is resting' } }));
  await comments(page).click();
  await expect(page.getByText('The database is resting')).toBeVisible();
  await expect(comments(page)).not.toBeChecked();
  expect(problems).toEqual([]);
});

test('Connect: Jira MCP offers its sign in, says when it failed, and disconnects', async ({ browser, baseURL }) => {
  const { page, problems } = await signIn(browser, OWNER, baseURL!);
  await open(page, 'connect');
  await expect(page.getByRole('link', { name: 'Connect Jira MCP' })).toHaveAttribute('href', '/api/jira/mcp/connect');

  await page.goto('/verixa_prototype.html?mcp=failed#connect');
  await expect(page.getByText('Jira MCP sign in did not finish. Try again')).toBeVisible();
  expect(page.url()).not.toContain('mcp=failed');  // a reload does not say it again

  await page.route('**/api/session', async route => {
    const answer = await route.fetch(), session = await answer.json();
    session.atlassian.mcp = true;
    await route.fulfill({ response: answer, json: session });
  });
  await open(page, 'connect');
  await expect(page.getByText("Connected. Approved bugs are filed by Atlassian's MCP server.")).toBeVisible();
  await page.locator('.jira-mcp').getByRole('button', { name: 'Disconnect' }).click();  // the real route
  await expect(page.getByText('Jira MCP disconnected')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Connect Jira MCP' })).toBeVisible();
  expect(problems).toEqual([]);
});

test('Team: invite, join, see the project, change role, remove', async ({ browser, baseURL }) => {
  const owner = await signIn(browser, OWNER, baseURL!), guest = await signIn(browser, GUEST, baseURL!);
  const boss = owner.page, person = guest.page;

  await open(boss, 'profile');
  await boss.getByRole('button', { name: 'Send invitation' }).click();
  await expect(boss.locator('#inviteErr')).toHaveText('Enter an email address');
  await boss.getByLabel('Invite by email address').fill(GUEST);
  await boss.getByRole('combobox', { name: 'Role', exact: true }).selectOption('viewer');
  await boss.getByRole('button', { name: 'Send invitation' }).click();
  await expect(people(boss)).toContainText('Invited as Viewer, not joined yet');

  // the invited person has linked neither GitHub nor Jira, and still gets the workspace's project
  await open(person, 'profile');
  await person.getByRole('button', { name: 'Join' }).click();
  await expect(person.getByRole('button', { name: 'Leave workspace' })).toBeVisible();
  await open(person, 'risk');
  await expect(person.getByRole('heading', { name: 'Risk Analysis' })).toBeVisible();
  await expect(person.getByText('Refactor checkout session').first()).toBeVisible({ timeout: 15_000 });

  // a viewer looks: no invitations, no activity, no connecting, and the server says the same
  await open(person, 'connect');
  await expect(comments(person)).toBeDisabled();
  await expect(person.getByText("The workspace's owner or an admin connects GitHub and Jira.")).toBeVisible();
  await expect(person.getByRole('button', { name: 'Change repository' })).toHaveCount(0);
  await open(person, 'profile');
  await expect(people(person)).toBeVisible();
  await expect(person.getByRole('button', { name: 'Send invitation' })).toHaveCount(0);
  await expect(person.getByRole('button', { name: 'Show activity' })).toHaveCount(0);
  const headers = { Origin: baseURL! };
  expect((await person.request.post('/api/runs', { data: { pr_number: 1 }, headers })).status()).toBe(403);
  expect((await person.request.get('/api/team/audit')).status()).toBe(403);

  await open(boss, 'profile');
  await boss.getByLabel('Role of No Project').selectOption('member');
  await expect(boss.getByText('Role changed')).toBeVisible();
  await expect(boss.locator('#pre-load')).toBeHidden();
  await boss.screenshot({ path: test.info().outputPath('team-member.png'), fullPage: true });
  await boss.getByRole('button', { name: 'Show activity' }).click();
  await expect(boss.getByRole('list', { name: 'Activity' })).toContainText('Team role changed');

  // removing asks first, and ends the access at once
  await boss.getByRole('button', { name: 'Remove No Project' }).click();
  await boss.getByRole('button', { name: 'Keep' }).click();
  await expect(people(boss)).toContainText('No Project');
  await boss.getByRole('button', { name: 'Remove No Project' }).click();
  await expect(boss.getByRole('button', { name: 'Keep' })).toBeVisible();
  await boss.getByRole('button', { name: 'Remove No Project' }).click();
  await expect(people(boss)).not.toContainText('No Project');
  expect((await (await person.request.get('/api/session')).json()).project).toBeNull();

  expect(owner.problems).toEqual([]);
  expect(guest.problems).toEqual([]);
});

test('Team: on a phone nothing scrolls sideways', async ({ browser, baseURL }) => {
  const { page } = await signIn(browser, OWNER, baseURL!);
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, 'profile');
  await expect(people(page)).toBeVisible();
  expect(await page.evaluate(() => document.scrollingElement!.scrollWidth - innerWidth)).toBeLessThanOrEqual(1);
  await expect(page.locator('#pre-load')).toBeHidden();  // the logo intro has faded
  await page.screenshot({ path: test.info().outputPath('team-phone.png'), fullPage: true });
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.screenshot({ path: test.info().outputPath('team-desktop.png'), fullPage: true });
});
