import fs from 'node:fs';
import path from 'node:path';
import { chromium } from 'playwright-core';

function parseArgs(argv) {
  const out = { url: 'http://127.0.0.1:4173/BenchCraft/', basePath: '/BenchCraft/' };
  for (let i = 2; i < argv.length; i += 1) {
    if (argv[i] === '--url' && argv[i + 1]) {
      out.url = argv[++i];
    } else if (argv[i] === '--base-path' && argv[i + 1]) {
      out.basePath = argv[++i];
    }
  }
  return out;
}

function findChromiumExecutable() {
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH && fs.existsSync(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH)) {
    return process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
  }
  const candidates = [];
  if (process.env.LOCALAPPDATA) {
    candidates.push(path.join(process.env.LOCALAPPDATA, 'ms-playwright'));
  }
  if (process.env.HOME) {
    candidates.push(path.join(process.env.HOME, '.cache', 'ms-playwright'));
  }
  for (const root of candidates) {
    if (!fs.existsSync(root)) continue;
    const dirs = fs.readdirSync(root).filter((d) => d.startsWith('chromium-')).sort().reverse();
    for (const d of dirs) {
      const winExe = path.join(root, d, 'chrome-win', 'chrome.exe');
      const linuxExe = path.join(root, d, 'chrome-linux', 'chrome');
      if (fs.existsSync(winExe)) return winExe;
      if (fs.existsSync(linuxExe)) return linuxExe;
    }
  }
  return undefined;
}

function assert(cond, msg) {
  if (!cond) {
    throw new Error(`E2E Assertion Failed: ${msg}`);
  }
}

async function main() {
  const { url, basePath } = parseArgs(process.argv);
  const executablePath = findChromiumExecutable();
  const browser = await chromium.launch({
    headless: true,
    ...(executablePath ? { executablePath } : {}),
  });

  const consoleErrors = [];
  const pageErrors = [];
  const httpErrors = [];

  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
    const page = await context.newPage();

    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        consoleErrors.push(msg.text());
      }
    });
    page.on('pageerror', (err) => {
      pageErrors.push(err.message || String(err));
    });
    page.on('response', (res) => {
      if (res.status() >= 400) {
        httpErrors.push(`${res.status()} ${res.url()}`);
      }
    });
    page.on('requestfailed', (req) => {
      httpErrors.push(`FAILED ${req.url()} (${req.failure()?.errorText || 'unknown'})`);
    });

    await page.goto(url, { waitUntil: 'networkidle' });
    await page.waitForSelector('h1:has-text("BenchCraft")');

    // 1. Model Leaderboard + Demo Banner + Self-host & Pareto check + PNG Export
    const demoBannerCount = await page.locator('[data-testid="demo-seed-banner"]').count();
    assert(demoBannerCount === 1, 'Expected Synthetic Seed Data banner when is_demo_dataset=true');
    await page.locator('text=Llama 4 Maverick').first().waitFor();
    await page.locator('text=Self-host ($0 API)').first().waitFor();
    await page.locator('text=Pareto').first().waitFor();

    // Check SVG attributes contain no NaN
    const nanSvgCount = await page.evaluate(() => {
      let bad = 0;
      document.querySelectorAll('svg *').forEach((el) => {
        for (const attr of el.getAttributeNames()) {
          const val = el.getAttribute(attr) || '';
          if (val.includes('NaN')) bad += 1;
        }
      });
      return bad;
    });
    assert(nanSvgCount === 0, `Found ${nanSvgCount} SVG attribute(s) containing NaN`);

    // Expand first model row and trigger PNG share card export
    await page.locator('tbody tr').first().click();
    const downloadPromise = page.waitForEvent('download');
    await page.getByRole('button', { name: '导出评测卡 (PNG)' }).click();
    const dl = await downloadPromise;
    assert(dl.suggestedFilename().endsWith('.png'), `Expected PNG download, got ${dl.suggestedFilename()}`);

    // 2. Theme toggle + URL Query bidirectional persistence across reload
    await page.getByRole('button', { name: '切换主题' }).click();
    const isDarkAfterToggle = await page.evaluate(() => document.documentElement.classList.contains('dark'));
    assert(isDarkAfterToggle, 'Expected dark class on <html> after theme toggle');
    assert(page.url().includes('theme=dark'), `Expected theme=dark in URL: ${page.url()}`);

    await page.getByRole('button', { name: 'Multi-turn 多轮' }).click();
    assert(page.url().includes('track=multi-turn'), `Expected track=multi-turn in URL: ${page.url()}`);

    await page.reload({ waitUntil: 'networkidle' });
    const isDarkAfterReload = await page.evaluate(() => document.documentElement.classList.contains('dark'));
    assert(isDarkAfterReload, 'Dark theme did not persist across reload');
    assert(page.url().includes('track=multi-turn'), 'Track URL query did not persist across reload');

    // Toggle back to light and 1-shot for remaining checks
    await page.getByRole('button', { name: '切换主题' }).click();
    await page.getByRole('button', { name: '1-shot 单轮直出' }).click();

    // 3. Head-to-Head Arena + HTML iframe sandbox isolation + Code/Diff HTTP 200
    await page.getByRole('button', { name: '正面 PK & 产物馆' }).click();
    await page.locator('text=Head-to-Head PK').waitFor();

    const taskSelect = page.getByRole('combobox', { name: '选择 Arena 考题' });
    await taskSelect.selectOption('t002-html-2d-rigid-physics');
    await page.waitForSelector('iframe');
    await page.waitForLoadState('networkidle');

    const iframeMeta = await page.evaluate(() =>
      Array.from(document.querySelectorAll('iframe')).map((f) => ({
        src: f.getAttribute('src') || '',
        sandbox: f.getAttribute('sandbox') || '',
      }))
    );
    assert(iframeMeta.length === 2, `Expected 2 sandboxed iframes for t002, got ${iframeMeta.length}`);
    for (const frame of iframeMeta) {
      assert(frame.sandbox === 'allow-scripts', `Unsafe iframe sandbox: ${frame.sandbox}`);
      assert(frame.src.startsWith(`${basePath}artifacts/`), `Iframe src missing subpath prefix ${basePath}: ${frame.src}`);
      const status = await page.evaluate(async (u) => (await fetch(u)).status, frame.src);
      assert(status === 200, `Iframe asset returned HTTP ${status}: ${frame.src}`);
    }

    // Switch to code task + Diff view
    await taskSelect.selectOption('t001-mini-markdown-zero-dep');
    await page.getByRole('button', { name: /并排 Diff/ }).click();
    await page.locator('text=CI 沙箱单测用例逐条通过状态对比').waitFor();
    await page.waitForLoadState('networkidle');

    // 4. Task Workbench + 4 Tier filters + Drawer + Starter ZIP
    await page.getByRole('button', { name: '神题工作台' }).click();
    for (const tierPrefix of ['Core 镇站题', 'Verified 认证题', 'Sandbox 沙盒池', 'Saturated 已退役']) {
      const btn = page.locator(`button:has-text("${tierPrefix}")`);
      const text = await btn.innerText();
      const match = text.match(/\((\d+)\)/);
      const count = match ? Number(match[1]) : 0;
      assert(count >= 1, `Expected tier "${tierPrefix}" count >= 1, got "${text}"`);
      await btn.click();
      const rowsCount = await page.locator('tbody tr').count();
      assert(rowsCount >= 1, `Expected >= 1 row in table for tier "${tierPrefix}"`);
    }
    await page.locator('button:has-text("全部")').click();
    await page.getByRole('button', { name: '打开工作台' }).first().click();
    await page.locator('text=标准提示词 (prompt.md)').waitFor();
    const starterHref = await page.locator('a:has-text("下载 Starter 模板")').getAttribute('href');
    assert(starterHref && starterHref.startsWith(`${basePath}starters/`), `Invalid starter link: ${starterHref}`);
    const zipStatus = await page.evaluate(async (u) => (await fetch(u)).status, starterHref);
    assert(zipStatus === 200, `Starter ZIP returned HTTP ${zipStatus}: ${starterHref}`);
    await page.getByRole('button', { name: '关闭工作台' }).click();

    // 5. Contributors Hall & Submit Wizard
    await page.getByRole('button', { name: '贡献者荣誉榜' }).click();
    await page.locator('text=贡献者与出题人荣誉榜').waitFor();
    await page.getByRole('button', { name: '实测贡献榜' }).click();
    assert((await page.locator('tbody tr').count()) >= 1, 'Expected contributors rows');

    await page.getByRole('button', { name: '交卷 / 出题向导' }).click();
    await page.locator('text=Zero-Touch GitHub Actions').waitFor();
    await page.getByRole('button', { name: '提交实测成绩 (submission.yaml)' }).waitFor();

    assert(consoleErrors.length === 0, `Console errors detected:\n${consoleErrors.join('\n')}`);
    assert(pageErrors.length === 0, `Uncaught page errors detected:\n${pageErrors.join('\n')}`);
    assert(httpErrors.length === 0, `HTTP >=400 / failed requests detected:\n${httpErrors.join('\n')}`);

    console.log(
      JSON.stringify({
        ok: true,
        url,
        console_errors: consoleErrors.length,
        page_errors: pageErrors.length,
        http_errors: httpErrors.length,
        svg_nan_attrs: nanSvgCount,
        iframes_verified: iframeMeta.length,
        starter_zip_verified: starterHref,
      })
    );
  } catch (err) {
    console.error('E2E Diagnostics:', JSON.stringify({ consoleErrors, pageErrors, httpErrors }, null, 2));
    throw err;
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
