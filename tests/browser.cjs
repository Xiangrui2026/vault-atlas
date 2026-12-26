const { chromium } = require('playwright');
const base = 'http://127.0.0.1:17861/';
require('fs').mkdirSync(__dirname + '/screenshots', { recursive: true });
const { resolve } = require('path');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const problems = [];
    page.on('pageerror', (e) => {
      console.error(e);
      problems.push(e.message);
    });
    page.on('request', (r) => {
      if (!r.url().startsWith(base)) problems.push('network access');
    });
    page.setDefaultTimeout(12000);
    const start = Date.now();
    await page.goto(base);
    await page.waitForFunction(() =>
      document.querySelector('#counter').textContent.includes('当前'),
    );
    console.log({
      load: Date.now() - start,
      counter: await page.locator('#counter').textContent(),
    });
    const shot = async (name) =>
      page.screenshot({ path: resolve(__dirname, 'screenshots/' + name + '.png') });
    await shot('overview');
    console.log(
      'startup',
      await page.evaluate(() => ({
        heap: performance.memory.usedJSHeapSize,
        resources: performance
          .getEntriesByType('resource')
          .map((x) => [x.name.split('/').pop(), x.encodedBodySize]),
      })),
    );
    const ready = () =>
      page.waitForFunction(() => document.querySelector('#counter').textContent.includes('节点'));

    for (const [query, title, pageNo, printed] of [
      ['第7章 覆叠空间', '基础拓扑学及应用', 181, 159],
      ['第10章 解析延拓', '基础复分析', 189, 171],
      ['第二十一章 含参变元的积分', '数学分析新讲', 1080, 379],
      ['10.3 常见晶体结构', '结构化学101-合并', 394, 381],
    ]) {
      await page.locator('#query').fill(query);
      await page.locator('#results .row').filter({ hasText: title }).first().click();
      await page.locator('#detail:visible').waitFor();
      const url = await page.locator('#detail a[href^="/pdf?"]').first().getAttribute('href');
      const raw = await page.request.get(new URL(url, base).href, {
        headers: { Range: 'bytes=0-4' },
      });
      assert.equal(raw.status(), 206);
      assert.equal((await raw.body()).toString(), '%PDF-');
      assert.ok(url.endsWith('#page=' + pageNo), url);
      assert.ok((await page.locator('#detail').textContent()).includes('印刷页 ' + printed));
      await page.keyboard.press('Escape');
    }
    await page.locator('#query').fill('3.7.2 电离势');
    await page.locator('#results .row').filter({ hasText: '现代量子化学' }).first().click();
    await page.locator('#detail button').filter({ hasText: '切换到英文原版' }).first().click();
    await page.locator('#detail button').filter({ hasText: '切换到中译本' }).first().waitFor();
    assert.ok((await page.locator('#detail').textContent()).includes('PDF 209'));
    await page.keyboard.press('Escape');
    await page.locator('[data-view=overview]').click();
    await ready();
    assert.ok(
      (await page.locator('#counter').textContent()).includes(
        await page.locator('#numN').textContent(),
      ),
    );
    await shot('panorama');
    await page.locator('#plus').click();
    await page.locator('#fit').click();
    await page.locator('#stubs').click();
    await ready();
    assert.ok(
      !(await page.locator('#counter').textContent()).includes(
        await page.locator('#numN').textContent(),
      ),
    );
    await page.locator('#stubs').click();
    await page.getByRole('button', { name: '引文', exact: true }).click();
    await ready();
    await shot('citations');
    await page.locator('#query').fill('10.1021/ja903726m');
    await page.locator('#results .row').first().click();
    await page.locator('#detail h2').waitFor();
    assert.match(await page.locator('#detail').textContent(), /Titanium/);
    assert.equal(
      await page.locator('#detail a[href^="zotero:"]').getAttribute('href'),
      'zotero://select/library/items/PWHWXWHU',
    );
    assert.equal(
      await page.locator('#detail a[href^="https://openalex.org/"]').getAttribute('href'),
      'https://openalex.org/W2001283055',
    );
    assert.match(await page.locator('#detail .line').last().textContent(), /参考文献/);
    await page.waitForTimeout(150);
    await shot('focus');
    if (process.env.ATLAS_TEST_OPENALEX === '1') {
      await page.locator('.paperActions button').first().click();
      for (const [i, k] of ['related', 'refs', 'citing'].entries()) {
        if (i) await page.locator('#discoverTabs button').nth(i).click();
        await page.locator('#discoverBody .paperCard').first().waitFor({ timeout: 30000 });
        console.log(k, await page.locator('#discoverTabs').textContent());
        await shot(k);
        if (i) {
          const old = await page.locator('.paperTitle').first().textContent();
          await page.locator('#discoverFoot button').last().click();
          await page.locator('#discoverBody .paperCard').first().waitFor({ timeout: 30000 });
          assert.notEqual(old, await page.locator('.paperTitle').first().textContent());
        }
      }
      await page.locator('#closeDiscover').click();
    }
    await page.getByText('2 跳', { exact: true }).click();
    await page.locator('#detail .close').click();
    await page.locator('#query').fill('2.11 Chemical thermodynamics');
    await page.locator('#results .row').first().click();
    assert.match(await page.locator('#detail a[href^="/pdf?"]').getAttribute('href'), /#page=70$/);
    await page.locator('#detail h2').waitFor();
    assert.match(await page.locator('#detail').textContent(), /印刷页 56/);
    await page.keyboard.press('Escape');
    await page.locator('#query').fill('复杂个人知识库系统');
    await page.locator('#results .row').first().click();
    assert.match(
      await page.locator('#detail a').first().getAttribute('href'),
      /^obsidian:\/\/open/,
    );
    await page.locator('#query').fill('分析');
    await page.locator('#results .action').click();
    await page.locator('#catalog .row').first().waitFor();
    assert.ok((await page.locator('#catalog .row').count()) > 30);
    await page.locator('#catalog .action').click();
    await page.locator('#listTab').click();
    await page.locator('select').selectOption('manual');
    await shot('list');
    await page.locator('#gapTab').click();
    await page.locator('#analysis .total').waitFor();
    await shot('gaps');
    await page.locator('#analysis .total button').nth(1).click();
    await page.locator('#analysis .row').filter({ hasText: 'p.241' }).first().click();
    await page.locator('#detail h2').waitFor();
    assert.match(await page.locator('#detail').textContent(), /已核验/);
    assert.match(await page.locator('#detail a').first().getAttribute('href'), /#page=241$/);
    await page.keyboard.press('Escape');
    await page.locator('#mapTab').click();
    await page.locator('#info').click();
    await page.locator('#closeHelp').click();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('[data-view=trunk]').click();
    await ready();
    await shot('mobile');
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(problems, []);
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
