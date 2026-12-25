import { expect, test } from '@playwright/test';

// Every link in the landing page's navbar ends with its section just under the navbar, from the top of a fresh page
for (const id of ['product', 'video', 'steps', 'reviews', 'faq']) {
  test(`LP-01 the navbar link to #${id} lands on its section`, async ({ page }) => {
    await page.goto('/');
    await page.locator(`.nav-links a[href="/#${id}"]`).click();
    const top = () => page.locator(`#${id}`).evaluate(el => Math.round(el.getBoundingClientRect().top));
    await expect.poll(top, { timeout: 8000 }).toBeLessThan(200);
    await page.waitForTimeout(1000);  // the smooth scroll must also stop there, not only pass by
    expect(await top()).toBeGreaterThanOrEqual(0);
    expect(await top()).toBeLessThan(200);
  });
}
