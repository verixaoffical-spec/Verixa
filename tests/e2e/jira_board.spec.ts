/* T-068 Jira Board on the real app. Only Jira's own answers are scripted (script_jira in server.py): project QA with three
 * tasks. Filing and moving after a run are covered by tests/test_jira_board.py.
 */
import { expect, test, type Page } from '@playwright/test';
import { closePages, signIn } from './helpers';

test.afterEach(closePages);

const open = async (page: Page) => {
  await page.goto('about:blank');
  await page.goto('/verixa_prototype.html#jira');
  await expect(page.getByRole('heading', { name: 'Jira Board' })).toBeVisible();
  await expect(page.locator('#pre-load')).toBeHidden();
};
const column = (page: Page, name: string) => page.getByRole('region', { name, exact: true });
const autoFile = (page: Page) => page.getByRole('checkbox', { name: /File bugs in Jira automatically/ });

test('Jira Board: bugs wait for approval unless a person says otherwise, and tasks show in their columns', async ({ browser, baseURL }) => {
  const { page, problems } = await signIn(browser, 'board@verixa.dev', baseURL!);
  await open(page);
  await expect(autoFile(page)).not.toBeChecked();  // gate 3: nothing is filed without a yes
  await page.getByRole('button', { name: 'Connect QA Board' }).click();

  await expect(page.getByText('Every bug waits for approval')).toBeVisible();
  await expect(column(page, 'To Do')).toContainText('Discount module');
  await expect(column(page, 'In Progress')).toContainText('Login page');
  await expect(column(page, 'Done')).toContainText('Old footer');

  await page.getByRole('searchbox', { name: 'Search tasks' }).fill('login');
  await expect(column(page, 'To Do')).toContainText('No tasks');
  await page.getByRole('searchbox', { name: 'Search tasks' }).fill('');

  // the words that match a task to tests are kept, and a useless word is refused
  await column(page, 'To Do').getByText('Discount module').click();
  const words = page.getByRole('textbox', { name: 'Words that match QA-1 to tests' });
  await words.fill('abc');
  await column(page, 'To Do').getByRole('button', { name: 'Save' }).click();
  await expect(page.getByText('Use at least one word of four letters or more')).toBeVisible();
  await words.fill('coupon');
  await column(page, 'To Do').getByRole('button', { name: 'Save' }).click();
  await expect(column(page, 'To Do').locator('code', { hasText: 'coupon' })).toBeVisible();

  // switching it on is a person's choice, and it is kept
  await page.getByRole('button', { name: 'Settings' }).click();
  await autoFile(page).check();
  await page.getByRole('button', { name: 'Save settings' }).click();
  await expect(page.getByText('Bugs are filed automatically')).toBeVisible();
  await open(page);
  await expect(page.getByText('Bugs are filed automatically')).toBeVisible();
  await page.screenshot({ path: test.info().outputPath('jira-board.png'), fullPage: true });

  // a viewer of the same workspace sees the board and changes nothing
  const viewer = await signIn(browser, 'board-viewer@verixa.dev', baseURL!);
  await open(viewer.page);
  await expect(column(viewer.page, 'To Do')).toContainText('Discount module');
  await expect(viewer.page.getByRole('button', { name: 'Settings' })).toHaveCount(0);
  const refused = await viewer.page.request.post('/api/jira/settings', {
    data: { methodology: 'kanban', auto_file: true, auto_done: true }, headers: { Origin: baseURL! } });
  expect(refused.status()).toBe(403);

  expect(problems).toEqual([]);
  expect(viewer.problems).toEqual([]);
});
