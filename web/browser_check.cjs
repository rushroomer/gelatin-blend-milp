/* Test the self-contained delivery in Edge with the network disabled; capture the two user-facing images. */
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
async function check(html, pictures) {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    const ctx = await browser.newContext({
      offline: true,
      acceptDownloads: true,
      viewport: { width: 1320, height: 850 },
      deviceScaleFactor: 1.35,
    });
    const page = await ctx.newPage(),
      errors = [],
      requests = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("request", (q) => {
      if (/^https?:/.test(q.url())) requests.push(q.url());
    });
    await page.goto(pathToFileURL(path.resolve(html)).href);
    const text = (id) => page.locator("#" + id).innerText();
    assert.equal(await page.locator("#kg").inputValue(),"10000");
    assert.equal(await page.locator("#choice option").count(),4);
    assert.match(await text("total"),/10,000/);
    assert.doesNotMatch(await page.locator("body").innerText(), /糖果|胶囊|产品方/);
    if (pictures) {
      fs.mkdirSync(pictures, { recursive: true });
      await page.screenshot({ path: path.join(pictures, "02 配方单示例.png"), fullPage: true });
      const graph = page.locator("#graph-panel");
      await graph.evaluate((e) => {
        e.style.width = "900px";
        e.querySelector("svg").style.maxHeight = "none";
        e.querySelector("svg").style.margin = "16px 0";
      });
      await graph.screenshot({ path: path.join(pictures, "03 入选批次与目标.png") });
      await page.reload();
    }
    await page.locator("#bloomMode").selectOption("pct");
    await page.locator("#bloomErr").fill("2");
    assert.equal(await page.locator("#bloom0").inputValue(),"225.4");
    await page.locator("#kg").fill("900");
    await page.locator("#style").selectOption("lean");
    await page.locator("#production summary").click();
    const form = page.frameLocator("#formPreview");
    await form.locator('[data-cell="D5"]').fill("TEST-101");
    await form.locator("#paper-save").click();
    await form.locator("#paper-history").selectOption({index:1});
    await page.frameLocator("#formPreview").getByText("TEST-101",{exact:true}).waitFor();
    await page.locator("#style").selectOption("precision");
    await page.locator("#bloomMode").selectOption("range");
    await page.locator("#stock").selectOption("A");
    await page.locator("#kg").fill("1200");
    await page.locator("#more summary").click();
    await page.locator("#overflow").fill("50");
    await page.locator("#minMode").selectOption("kg");
    await page.locator("#minKg").fill("500");
    await page.locator("#bloom0").fill("210");
    await page.locator("#bloom2").fill("245");
    const d = page.waitForEvent("download");
    await page.locator("#download").click();
    const downloaded = await d;
    const csv = fs.readFileSync(await downloaded.path(), "utf8");
    for (const v of ["B-101", "B-102", "43800", "3.05", "230"]) assert.ok(csv.includes(v), v);
    await page.locator("#choice").selectOption("1");
    assert.equal(await text("recipe-title"), "备选配方单");
    await page.locator("#stock").selectOption("B");
    assert.match(await text("empty"), /300 kg/);
    assert.equal(await page.locator("#download").isDisabled(), true);
    assert.equal(await text("items"), "");
    await page.locator("#minKg").fill("300");
    assert.equal(await page.locator("#download").isDisabled(), false);
    assert.equal(await page.locator("#items tr").count(), 4);
    await page.locator("#kg").fill("1300");
    assert.match(await text("empty"), /100 kg/);
    await page.locator("#kg").fill("1250");
    assert.match(await text("empty"), /50 kg/);
    await page.locator("#stock").selectOption("A");
    assert.match(await text("total"),/1,300/);
    await page.locator("#stock").selectOption("A");
    await page.locator("#kg").fill("800");
    await page.locator("#use-visc").uncheck();
    assert.doesNotMatch(await text("scores"), /粘度/);
    await page.locator("#bloom1").fill("");
    await page.locator("#bloom2").fill("");
    assert.equal(await page.locator("#download").isDisabled(), false);
    await page.locator("#use-bloom").uncheck();
    assert.equal(await page.locator("#graph-panel").isVisible(), false);
    await page.locator("#style").selectOption("lean");
    assert.equal(await page.locator("#items tr").count(), 1);
    await page.reload();
    await page.locator("#bloom0").fill("250");
    assert.match(await text("empty"), /从小到大/);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.equal(await page.locator("#download").isEnabled(), true);
    assert.deepEqual(errors, []);
    assert.deepEqual(requests, []);
    console.log(
      "Offline desktop and mobile, alternate plans, CSV, stock changes, one-sided limits, infeasibility and stale results passed.",
    );
  } finally {
    await browser.close();
  }
}
check(process.argv[2], process.argv[3]).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
