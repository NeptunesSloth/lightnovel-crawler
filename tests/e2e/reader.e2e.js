// Browser tests for the Reader (/reader). Run through run_reader_e2e.py, which
// seeds the library and starts the server; BASE, TOKEN and IDS come from it.
// Anything needing the internet is answered here with page.route().
const { chromium } = require("playwright");

const BASE = process.env.BASE;
const TOKEN = process.env.TOKEN;
const IDS = JSON.parse(process.env.IDS || "{}");
const READER = BASE + "/reader";

let failures = 0;
function check(name, ok, detail) {
  console.log((ok ? "  ok   " : "  FAIL ") + name + (ok ? "" : "  — " + JSON.stringify(detail)));
  if (!ok) failures++;
}

async function open(browser, storage) {
  // The Reader's service worker answers its fetches itself once it takes
  // control, and page.route() never sees those requests; how soon it takes
  // control is a race, so a mocked job poll could slip past to the server.
  const context = await browser.newContext({
    viewport: { width: 1280, height: 900 }, acceptDownloads: true, serviceWorkers: "block",
  });
  const page = await context.newPage();
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  await page.goto(READER);
  await page.evaluate(([t, s]) => {
    localStorage.setItem("lncrawl_token", t);
    // these checks read the full list: open on "Everything", not the home rows
    localStorage.setItem("lncrawl_reader_home", "all");
    (s || []).forEach(([k, v]) => localStorage.setItem(k, v));
  }, [TOKEN, storage]);
  await page.goto(READER);
  await page.waitForFunction(() => /title\(s\)/.test(document.getElementById("lib-status").textContent));
  await page.waitForTimeout(800);
  return page;
}

const titles = (page) =>
  page.$$eval("#lib-list .libcard h3", (hs) =>
    hs.map((h) => [...h.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim()));
const status = (page) => page.textContent("#lib-status");
async function search(page, q) { await page.fill("#search", q); await page.waitForTimeout(300); }
async function showFilters(page) {
  if (await page.isHidden("#lib-filters")) await page.click("#lib-filters-btn");
}
async function clearFilters(page) {
  await page.evaluate(() => document.getElementById("lib-clear").click());
  await page.waitForTimeout(200);
}

(async () => {
  const browser = await chromium.launch();
  const older = Date.now() - 2.5 * 3600 * 1000;
  const A = await open(browser, [["lncrawl_reader_pos", JSON.stringify({
    [IDS["Reading Now"]]: { id: "x", serial: 3, ts: older, scroll: 0.2 },
  })]]);

  console.log("Library");
  check("cards are drawn in batches", (await A.$$eval("#lib-list .libcard", (c) => c.length)) === 60);
  await A.evaluate(() => window.scrollTo(0, document.body.scrollHeight)); await A.waitForTimeout(600);
  check("the rest appear on scrolling", (await A.$$eval("#lib-list .libcard", (c) => c.length)) === 76);
  await A.evaluate(() => window.scrollTo(0, 0));
  check("filters start folded away", await A.isHidden("#lib-filters"));
  check("the bar keeps only sort, filters, layout and More", await A.isHidden("#lib-kind") && await A.isHidden("#lib-auto-btn"));
  await A.fill("#search", "zzz nothing"); await A.waitForTimeout(250);
  await A.click(".home-kinds button[data-k=home]");
  check("the Home tab leaves a search behind", (await A.inputValue("#search")) === "" && await A.isVisible(".home-row"));
  await A.click(".home-kinds button[data-k=all]"); await A.waitForSelector(".libcard");
  check("covers can be reached with Tab", (await A.$$eval(".libcard", (c) => c.every((x) => x.tabIndex === 0))));
  await A.setViewportSize({ width: 360, height: 740 });
  check("a small phone shows covers side by side", (await A.$eval("#lib-list", (l) => getComputedStyle(l).gridTemplateColumns.split(" ").length)) >= 2);
  await A.setViewportSize({ width: 1280, height: 850 });
  check("the full list opens under its name", /Everything/.test(await A.textContent(".kind-top h2")) && /^76 titles/.test(await A.textContent(".kind-top .where")));
  await A.click("#lib-filters-btn");
  check("the Filters button opens them", await A.isVisible("#lib-filters"));

  console.log("Search");
  await search(A, "solo leveling ragnarok");
  check("punctuation is ignored", (await titles(A)).includes("Solo Leveling: Ragnarok"));
  await search(A, "sololeveling");
  check("an alternative title is searched", (await titles(A)).includes("Na Honjaman Level-Up"));
  await search(A, "chugong");
  check("authors are searched", JSON.stringify(await titles(A)) === '["Na Honjaman Level-Up"]');
  await search(A, "omnicsient reder");
  check("a typo still finds it", (await titles(A)).includes("Omniscient Reader") && /close to/.test(await status(A)));
  await search(A, "zzzz");
  check("a miss offers to search the sources", await A.isVisible("#lib-web-btn"));
  // the "sources in my library" search sends only those domains
  let sent = null, polls = 0;
  await A.route("**/api/job/create/search-sources", (r) => { sent = JSON.parse(r.request().postData()); r.fulfill({ json: { id: "job1", status: 0, extra: {} } }); });
  await A.route(/\/api\/job\/job1(\?.*)?$/, (r) => { polls++; r.fulfill({ json: { id: "job1", status: polls > 1 ? 2 : 1, done: 1, total: 1, extra: { search_results: [
    { title: "Zzzz Novel", url: "https://x.org/zzzz", info: "Ch 3" },
    { title: "Omniscient Reader", url: "https://c.com/n/4", info: "" }] } } }); });
  await A.click("#lib-web-btn");
  // the first poll can queue behind cover images, so wait for the result, not a clock
  await A.waitForFunction(() => document.querySelectorAll("#lib-web-list .web-row").length === 2, null, { timeout: 20000 }).catch(() => {});
  check("library sources only are searched", sent && sent.results_only && Array.isArray(sent.domains) && sent.domains.includes("a.com") && !sent.domain, sent);
  const rows = await A.$$eval("#lib-web-list .web-row", (r) => r.map((x) => x.innerText));
  check("results list, owned ones marked", rows.length === 2 && /In library/.test(rows[1]),
    { rows, polls, note: await A.textContent("#lib-web-status"), hidden: await A.isHidden("#lib-web") });
  await A.click("#lib-web-stop").catch(() => {});
  // a search whose job was deleted meanwhile ends, instead of being asked after for ever
  let gonePolls = 0;
  await A.unroute("**/api/job/create/search-sources");
  await A.route("**/api/job/create/search-sources", (r) => r.fulfill({ json: { id: "gone1", status: 0, extra: {} } }));
  await A.route(/\/api\/job\/gone1(\?.*)?$/, (r) => { gonePolls++; r.fulfill({ status: 404, json: { error: "No such job" } }); });
  await search(A, "zzzy");
  await A.click("#lib-web-btn");
  await A.waitForFunction(() => /no longer there/.test(document.getElementById("lib-web-status").textContent), null, { timeout: 15000 }).catch(() => {});
  await A.waitForTimeout(5000);
  check("a search whose job is gone says so and stops asking",
    /no longer there/.test(await A.textContent("#lib-web-status")) && gonePolls === 1,
    { gonePolls, note: await A.textContent("#lib-web-status") });
  await search(A, "");

  console.log("Filters, tags and views");
  const chips = await A.$$eval("#lib-cats .chip", (cs) => cs.map((c) => c.textContent));
  check("tags spelled differently are merged", chips.includes("Boys' Love") && !chips.includes("BL"), chips);
  await A.fill("#lib-tag", "science fiction"); await A.waitForTimeout(300);
  check("a merged tag finds both spellings", JSON.stringify((await titles(A)).sort()) === '["Omniscient Reader","Reading Now"]');
  check("the Filters button counts what is on", /\(1\)/.test(await A.textContent("#lib-filters-btn")));
  await clearFilters(A);
  await A.check("#lib-dupes");
  check("possible duplicates sit together", (await titles(A)).length === 2);
  await A.uncheck("#lib-dupes");
  await A.check("#lib-nobl");
  check("Hide BL hides both spellings", !(await titles(A)).some((t) => /Beginning/.test(t)));
  await A.uncheck("#lib-nobl");
  await A.selectOption("#lib-state", "completed"); await A.selectOption("#lib-sort", "title");
  A.once("dialog", (d) => d.accept("Done A-Z"));
  await A.click("#lib-view-save");
  await clearFilters(A); await A.selectOption("#lib-sort", "recent");
  await A.selectOption("#lib-views", "Done A-Z");
  check("a saved view comes back", JSON.stringify(await titles(A)) === '["Na Honjaman Level-Up","Omniscient Reader"]');
  await A.selectOption("#lib-views", ""); await clearFilters(A);

  console.log("Novels with only their details");
  await A.check("#lib-noch"); await A.waitForTimeout(300);
  check("No chapters yet leaves out a downloaded novel", /75 title/.test(await status(A)) && !(await titles(A)).includes("Reading Now"), await status(A));
  await A.uncheck("#lib-noch");
  await A.selectOption("#lib-dl", "started"); await A.waitForTimeout(300);
  check("Hide details-only leaves just the downloaded novel", JSON.stringify(await titles(A)) === '["Reading Now"]', await titles(A));
  await A.selectOption("#lib-dl", "complete"); await A.waitForTimeout(300);
  check("Fully downloaded shows a novel with every chapter", JSON.stringify(await titles(A)) === '["Reading Now"]', await titles(A));
  await A.selectOption("#lib-dl", "partial"); await A.waitForTimeout(300);
  check("Partly downloaded shows none here", /No matches/.test(await status(A)), await status(A));
  await A.selectOption("#lib-dl", "none"); await A.waitForTimeout(300);
  check("Details only leaves out the downloaded novel", /75 title/.test(await status(A)), await status(A));
  await A.selectOption("#lib-dl", "");
  check("the library starts as covers", await A.$eval("#lib-list", (l) => l.classList.contains("grid")));
  await A.click("#lib-layout");
  check("it can be a list instead", !(await A.$eval("#lib-list", (l) => l.classList.contains("grid"))));
  await A.click("#lib-layout");
  await search(A, "omniscient");
  check("a details-only novel is marked", /details only/.test(await A.$eval("#lib-list .libcard", (c) => c.innerText)));
  let fetchBody = null;
  await A.route("**/api/job/create/bulk-download", (r) => { fetchBody = JSON.parse(r.request().postData()); r.fulfill({ json: [{ id: "job2", status: 2, extra: {} }] }); });
  await A.route(/\/api\/job\/job2(\?.*)?$/, (r) => r.fulfill({ json: { id: "job2", status: 2, extra: {} } }));
  await A.click("#lib-more summary"); await A.click("#lib-select");
  await A.click("#lib-list .libcard >> nth=0");
  A.once("dialog", (d) => d.accept());
  await A.click("#lib-getsel"); await A.waitForTimeout(600);
  check("selected novels get their chapters", fetchBody && fetchBody.urls.length === 1 && /c\.com\/n\/4/.test(fetchBody.urls[0]), fetchBody);
  check("select mode ends after starting it", await A.isHidden("#lib-getsel"));
  fetchBody = null;
  await A.click("#lib-list .libcard >> nth=0"); await A.waitForSelector("#getch-btn:not(.hidden)");
  A.once("dialog", (d) => d.accept());
  await A.click("#getch-btn"); await A.waitForTimeout(600);
  check("the novel page downloads its chapters", fetchBody && fetchBody.urls.length === 1, fetchBody);
  await A.click("#nav-back");
  await A.waitForFunction(() => /title\(s\)/.test(document.getElementById("lib-status").textContent));
  await A.click("#lib-more summary");
  check("More offers every details-only novel", /75 details-only/.test(await A.textContent("#lib-getch")), await A.textContent("#lib-getch"));
  await A.click("#lib-more summary");
  await A.unroute("**/api/job/create/bulk-download");
  await search(A, "");

  console.log("New chapters, novel page and progress");
  await search(A, "reading now");
  check("new chapters since you read are flagged", (await A.$eval("#lib-list .libcard", (c) => c.innerText)).includes("new chapters"));
  await A.click("#lib-list .libcard >> nth=0"); await A.waitForSelector(".chap");
  const marks = await A.$$eval(".chap", (cs) => cs.map((c) => c.querySelector(".rd").textContent));
  check("chapters read are ticked and yours marked", JSON.stringify(marks) === '["✓","✓","▶","",""]', marks);
  await A.click("#rate-box span >> nth=3");
  check("a rating is kept", (await A.evaluate((id) => JSON.parse(localStorage.getItem("lncrawl_reader_ratings"))[id], IDS["Reading Now"])) === 4);
  await A.route(/\/api\/novel\/[^/]+\/fix$/, (r) => {
    const sent = JSON.parse(r.request().postData());
    r.fulfill({ json: { id: IDS["Reading Now"], title: sent.title } });
  });
  await A.click("#novel-more > summary");  // the lesser actions are under More
  await A.click("#fix-btn");
  check("Fix details starts from the title's name", (await A.inputValue("#fix-name")) === "Reading Now");
  // a title that is all text is a web novel unless it is said to be a book
  check("a novel can be moved to the Books shelf", (await A.inputValue("#fix-kind")) === "novel" && (await A.$$eval("#fix-kind option", (o) => o.map((x) => x.value).join())) === "novel,book");
  await A.fill("#fix-name", "Reading Later"); await A.fill("#fix-year", "2001");
  await A.click("#fix-save");
  await A.waitForFunction(() => document.getElementById("fix-msg").textContent === "Saved.");
  check("a fixed name and year show at once", (await A.textContent("#novel-title")) === "Reading Later (2001)");
  await A.fill("#fix-name", "Reading Now"); await A.fill("#fix-year", "");
  await A.click("#fix-save");
  await A.waitForFunction(() => document.getElementById("novel-title").textContent === "Reading Now");
  await A.click("#fix-close");
  await A.unroute(/\/api\/novel\/[^/]+\/fix$/);
  await A.click("#prog-done"); await A.waitForTimeout(1000);
  const pos = await A.evaluate((id) => JSON.parse(localStorage.getItem("lncrawl_reader_pos"))[id], IDS["Reading Now"]);
  check("Mark finished goes to the end", pos.serial === 5 && pos.scroll === 1, pos);
  await A.click("#shelf-btn");
  A.once("dialog", (d) => d.accept("Plan to read"));
  await A.click("#shelf-box .chip:has-text('New shelf')"); await A.waitForTimeout(1500);
  check("a shelf is made with the novel on it", /Plan to read/.test(await A.textContent("#shelf-btn")));
  A.once("dialog", (d) => d.accept("1"));
  await A.click("#prog-set"); await A.waitForSelector(".chap");
  A.once("dialog", (d) => d.accept("all"));
  await A.click("#offline-btn");
  await A.waitForFunction(() => /saved on this device/.test(document.getElementById("offline-msg").textContent), null, { timeout: 20000 });
  const cached = await A.evaluate(async () => (await (await caches.open("lncrawl-reader-v1")).keys()).filter((r) => /\/read\?auto_fetch=false/.test(r.url)).length);
  check("chapters are kept for offline", cached === 5, cached);
  await A.click(".chap >> nth=0"); await A.waitForTimeout(800);
  await A.click("#nav-back"); await A.click("#nav-back").catch(() => {});
  await A.waitForFunction(() => /title\(s\)/.test(document.getElementById("lib-status").textContent));
  await search(A, "");

  console.log("Shelves, stats, backup");
  await A.click("#lib-more summary"); await A.click("#lib-shelves-btn");
  check("shelves are listed to manage", /Plan to read \(1\)/.test(await A.textContent("#lib-shelves-list")));
  A.once("dialog", (d) => d.accept("Reading list"));
  await A.click("#lib-shelves-list button:has-text('Rename')"); await A.waitForTimeout(1200);
  check("a shelf can be renamed", /Reading list/.test(await A.textContent("#lib-shelves-list")));
  await A.click("#lib-more summary"); await A.click("#lib-stats-btn");
  check("stats count the chapter opened", /This week: 1 chapters/.test(await A.textContent("#lib-stats-body")));
  await A.click("#lib-more summary");
  const [download] = await Promise.all([A.waitForEvent("download"), A.click("#lib-backup")]);
  const backup = JSON.parse(require("fs").readFileSync(await download.path(), "utf8"));
  check("a backup holds state and shelves", backup.app === "lncrawl-reader" && backup.shelves[0].name === "Reading list" && backup.state.rateitems);

  console.log("Sync between devices");
  async function star(page, title) {
    await search(page, title);
    await page.click(`#lib-list .libcard:has-text("${title}") .fav-star`);
    await search(page, "");
  }
  await star(A, "Omniscient Reader");
  await A.waitForTimeout(3500);
  const B = await open(browser);
  await B.waitForTimeout(1500);
  const bFavs = await B.evaluate(() => JSON.parse(localStorage.getItem("lncrawl_reader_favs") || "[]"));
  check("a favorite reaches another device", bFavs.includes(IDS["Omniscient Reader"]), bFavs);
  // both change different favorites without seeing each other: neither is lost
  await star(B, "Filler 01");
  await star(A, "Filler 02");
  await A.waitForTimeout(3500); await B.waitForTimeout(500);
  await A.reload(); await A.waitForTimeout(2500);
  const aFavs = await A.evaluate(() => JSON.parse(localStorage.getItem("lncrawl_reader_favs") || "[]"));
  check("changes from both devices survive", [IDS["Filler 01"], IDS["Filler 02"], IDS["Omniscient Reader"]].every((id) => aFavs.includes(id)), aFavs);

  console.log("Tools: download a whole site");
  const T = await browser.newPage();
  T.errors = [];
  T.on("pageerror", (e) => T.errors.push(e.message));
  await T.goto(BASE + "/tools?authToken=" + encodeURIComponent(TOKEN));
  await T.waitForTimeout(800);
  let started = null;
  await T.route("**/api/job/create/export-source", (r) => { started = JSON.parse(r.request().postData()); r.fulfill({ json: { id: "job3", status: 0, extra: {} } }); });
  await T.route(/\/api\/job\/job3(\?.*)?$/, (r) => r.fulfill({ json: { id: "job3", status: 1, done: 0, total: 1, extra: { domain: "a.com", phase: "cooling-down", cool_reason: "stalled", resume_at: Date.now() + 300000 } } }));
  check("the e-book format stays out of the way", await T.isHidden("#exp-zip-opts"));
  check("advanced options are folded away", await T.isHidden("#exp-retries"));
  await T.fill("#exp-url", "https://a.com/");
  await T.click("#export-btn"); await T.waitForTimeout(1500);
  check("it starts as an until-done library download", started && started.library_only === true && started.until_done === true, started);
  check("a pause says why and until when", /Pausing — downloads stopped responding.* at /.test(await T.textContent("body")));
  await T.selectOption("#exp-make", "zip");
  check("choosing e-books shows the format", await T.isVisible("#exp-zip-opts"));
  check("no errors on the Tools page", T.errors.length === 0, T.errors);
  await T.close();

  console.log("Downloads page");
  const D = await browser.newPage({ viewport: { width: 390, height: 900 } });
  D.errors = [];
  D.on("pageerror", (e) => D.errors.push(e.message));
  const now = Date.now();
  let jobs = [
    { id: "r1", type: 53, status: "RUNNING", title: "Download 2 novel(s) → a.com", done: 3, total: 10, is_done: false,
      created_at: now - 7200e3, started_at: now - 7000e3, updated_at: now - 5e3,
      extra: { domain: "a.com", total_novels: 10, done_novels: 3, phase: "downloading", requests_per_sec: 1.5, chapters_per_min: 42,
        eta_seconds: 5400, active_novels: [{ title: "Omniscient Reader", done: 120, total: 551 }, { title: "Solo Leveling", done: 3, total: 270 }] } },
    { id: "w1", type: 53, status: "RUNNING", title: "Export all novels → b.com", done: 1, total: 4, is_done: false,
      created_at: now - 3600e3, updated_at: now - 30e3,
      extra: { domain: "b.com", total_novels: 4, done_novels: 1, phase: "retry-waiting", quiet_rounds: 2, resume_at: now + 3600e3 } },
    { id: "p1", type: 53, status: "PAUSED", title: "Download all novels → c.com", done: 0, total: 1, is_done: false,
      created_at: now - 600e3, updated_at: now - 60e3, extra: { domain: "c.com" } },
    { id: "f1", type: 53, status: "FAILED", title: "Export all novels → d.com", done: 0, total: 1, is_done: true,
      created_at: now - 90000e3, started_at: now - 90000e3, finished_at: now - 86000e3, updated_at: now - 86000e3,
      error: "Traceback...\nDiscovery found no novels on 'd.com'", extra: { domain: "d.com" } },
    { id: "s1", type: 53, status: "SUCCESS", title: "Download 40 novel(s) → e.com", done: 40, total: 40, is_done: true,
      created_at: now - 50000e3, started_at: now - 50000e3, finished_at: now - 40000e3, updated_at: now - 40000e3,
      extra: { domain: "e.com", library_only: true, complete: 38, incomplete: 2, total_novels: 40 } },
  ];
  const calls = [];
  await D.route("**/api/jobs/downloads", (r) => r.fulfill({ json: jobs }));
  await D.route(/\/api\/job\/\w+\/(pause|resume|cancel|replay)$/, (r) => {
    calls.push(r.request().url().split("/api/job/")[1]);
    if (/p1\/resume/.test(r.request().url())) jobs = jobs.map((j) => j.id === "p1" ? Object.assign({}, j, { status: "PENDING" }) : j);
    r.fulfill({ json: true });
  });
  await D.goto(BASE + "/reader"); await D.evaluate((t) => localStorage.setItem("lncrawl_token", t), TOKEN);
  await D.goto(BASE + "/downloads"); await D.waitForSelector(".card[data-id='r1']");
  const text = (id) => D.textContent(`.card[data-id='${id}']`);
  check("the summary counts what is going on", /1 downloading/.test(await D.textContent("#summary")) && /1 paused/.test(await D.textContent("#summary")), await D.textContent("#summary"));
  const r1 = await text("r1");
  check("a running download shows both novels, speed and time left", /Omniscient Reader — chapter 120 of 551/.test(r1) && /Solo Leveling/.test(r1) && /42 chapters\/min/.test(r1) && /1h 30m left/.test(r1) && /3 of 10 novels/.test(r1), r1);
  check("a resting one says why and when it carries on", /got nothing new.*carries on at/.test(await text("w1")));
  check("a failed one shows the reason, not the traceback", /Discovery found no novels/.test(await text("f1")) && !/Traceback/.test(await text("f1")));
  check("a finished library download offers Read and Retry for partials", /2 partial/.test(await text("s1")) && /Read/.test(await text("s1")) && /Retry/.test(await text("s1")));
  await D.click(".card[data-id='r1'] button:has-text('Pause')");
  await D.click(".card[data-id='p1'] button:has-text('Resume')"); await D.waitForTimeout(800);
  check("pause and resume reach the server", calls.includes("r1/pause") && calls.includes("p1/resume"), calls);
  check("a resumed one shows as queued", /Queued/.test(await text("p1")));
  D.once("dialog", (d) => d.accept());
  await D.click(".card[data-id='w1'] button:has-text('Stop')"); await D.waitForTimeout(500);
  check("stop asks first, then stops", calls.includes("w1/cancel"), calls);
  await D.uncheck("#show-done");
  check("finished ones can be hidden", await D.isHidden(".card[data-id='s1']"));
  const dOverflow = await D.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check("the Downloads page fits a phone", dOverflow <= 1, dOverflow);
  check("no errors on the Downloads page", D.errors.length === 0, D.errors);
  await D.close();

  console.log("Books on a drive");
  const N = await open(browser);
  await N.evaluate(() => document.getElementById("lib-select").click());
  check("Keep on this computer is there in Select mode without a drive", await N.isVisible("#lib-here"));
  let told = "";
  N.once("dialog", (d) => { told = d.message(); d.accept(); });
  await N.click("#lib-here"); await N.waitForTimeout(200);
  check("without a drive it says how to set one up", /Books on a drive/.test(told), told);
  await N.close();
  const K = await open(browser);
  let moved = null;
  await K.route("**/api/books", (r) => r.fulfill({ json: {
    configured: true, plugged: false, folder: "F:\\Novels", on_drive: [IDS["Omniscient Reader"]], moving: {} } }));
  await K.reload();
  await K.waitForFunction(() => /title\(s\)/.test(document.getElementById("lib-status").textContent));
  await K.waitForTimeout(600);
  await search(K, "omniscient");
  const away = await K.$eval("#lib-list .libcard", (c) => [c.classList.contains("away"), c.innerText]);
  check("a novel on an unplugged drive is marked", away[0] && /on the drive/.test(away[1]), away);
  await search(K, "reading now");
  check("one on this computer is not", !(await K.$eval("#lib-list .libcard", (c) => c.classList.contains("away"))));
  await K.unroute("**/api/books");
  await K.route("**/api/books", (r) => r.fulfill({ json: {
    configured: true, plugged: true, folder: "F:\\Novels", on_drive: [IDS["Omniscient Reader"]], moving: {} } }));
  await K.route("**/api/books/move", (r) => { moved = JSON.parse(r.request().postData());
    r.fulfill({ json: { configured: true, plugged: true, on_drive: [], moving: { running: false, total: 1 } } }); });
  await K.reload();
  await K.waitForFunction(() => /title\(s\)/.test(document.getElementById("lib-status").textContent));
  await K.waitForTimeout(600);
  await search(K, "omniscient");
  await K.evaluate(() => document.getElementById("lib-select").click());
  check("selecting offers to keep books on this computer", await K.isVisible("#lib-here"));
  await K.click("#lib-list .libcard");
  K.once("dialog", (d) => d.accept());
  await K.click("#lib-here"); await K.waitForTimeout(400);
  check("keeping one here asks for its books", moved && moved.to === "here" && moved.ids[0] === IDS["Omniscient Reader"], moved);
  check("no errors with books on a drive", K.errors.length === 0, K.errors);
  await K.close();

  console.log("An e-book for the phone");
  const E = await open(browser);
  let made = null;
  await E.route(/\/api\/novel\/[^/]+\/ebook$/, (r) => { made = r.request().method();
    r.fulfill({ json: { id: "a1", file_name: "Reading Now.epub", output_file: "novels/x/artifacts/Reading Now.epub" } }); });
  await E.route("**/static/**", (r) => r.fulfill({ body: "PK epub", contentType: "application/epub+zip" }));
  await search(E, "reading now");
  await E.click("#lib-list .libcard h3"); await E.waitForTimeout(600);
  const ebookDownload = E.waitForEvent("download", { timeout: 5000 }).catch(() => null);
  await E.click("#novel-more > summary");  // the lesser actions are under More
  await E.click("#ebook-btn");
  const file = await ebookDownload;
  check("Download e-book makes it and saves the file", made === "POST" && file && file.suggestedFilename() === "Reading Now.epub",
    [made, file && file.suggestedFilename()]);
  check("it says where it went", /Saved Reading Now\.epub/.test(await E.textContent("#offline-msg")), await E.textContent("#offline-msg"));
  check("a short chapter list has no Go to chapter", await E.isHidden("#chap-jump-wrap"));
  check("no errors downloading an e-book", E.errors.length === 0, E.errors);
  await E.close();

  console.log("Mark unread");
  {
    const M = await open(browser);
    await search(M, "reading now");
    await M.click("#lib-list .libcard h3"); await M.waitForSelector(".chap");
    M.once("dialog", (d) => d.accept("2"));
    await M.click("#novel-more > summary");  // the lesser actions are under More
    await M.click("#prog-set"); await M.waitForTimeout(3500);  // set, and sent to the server
    M.once("dialog", (d) => d.accept());
    await M.click("#prog-unread"); await M.waitForTimeout(3500);
    check("Mark unread forgets the place", await M.isHidden("#continue-btn"));
    await M.reload();
    await M.waitForFunction(() => /title\(s\)/.test(document.getElementById("lib-status").textContent));
    await M.waitForTimeout(1500);  // the sync with the server has run
    const place = await M.evaluate((id) => JSON.parse(localStorage.getItem("lncrawl_reader_pos") || "{}")[id], IDS["Reading Now"]);
    check("and the sync does not bring it back", place && place.gone === true && !place.id, place);
    check("it leaves Continue reading", !/Reading Now/.test(await M.textContent("#lib-continue")));
    check("no errors marking unread", M.errors.length === 0, M.errors);
    await M.close();
  }

  console.log("Chapters that cannot be had");
  {
    const W = await open(browser);
    let skipped = 0;
    const report = () => ({ novel_id: IDS["Reading Now"], total: 5, downloaded: 4, missing: 0,
      failed: skipped ? 0 : 1, empty: 0, skipped: skipped, complete: !!skipped, gaps: [] });
    await W.route(/\/api\/novel\/[^/]+\/completeness$/, (r) => r.fulfill({ json: report() }));
    await W.route(/\/api\/novel\/[^/]+\/skip-unavailable$/, (r) => { skipped = 1; r.fulfill({ json: report() }); });
    await W.route(/\/api\/novel\/[^/]+\/chapters\?limit=100&offset=0$/, (r) => r.fulfill({ json: { total: 2, offset: 0, limit: 100, items: [
      { id: "w1", serial: 1, title: "Chapter 1", is_available: true, extra: {} },
      { id: "w2", serial: 2, title: "Chapter 2", is_available: false,
        extra: { download_status: "failed", download_error: "Not readable", not_here: { upload: "u", at: "https://kmanga.kodansha.com/x" } } }] } }));
    await search(W, "reading now");
    await W.click("#lib-list .libcard h3"); await W.waitForTimeout(700);
    const why = await W.textContent("#chap-list .chap.unavail");
    check("a missing chapter says why", /only on kmanga\.kodansha\.com/.test(why), why);
    check("chapters that can't be had can be done without", await W.isVisible("#skip-btn"));
    await W.click("#skip-btn"); await W.waitForTimeout(600);
    const line = await W.textContent("#novel-completeness");
    check("then the novel counts as complete", /^Complete/.test(line) && /1 done without/.test(line), line);
    check("and it can be undone", await W.isVisible("#unskip-link"));
    check("no errors with chapters that cannot be had", W.errors.length === 0, W.errors);
    await W.close();
  }

  console.log("Going to a chapter in a long novel");
  const J = await open(browser);
  const asks = [];
  await J.route(/\/api\/novel\/[^/]+\/chapters\?limit=100&offset=\d+$/, (r) => {
    const offset = +new URL(r.request().url()).searchParams.get("offset");
    asks.push(offset);
    const items = [];
    for (let i = offset; i < Math.min(offset + 100, 11000); i++) {
      items.push({ id: "c" + (i + 1), serial: i + 1, title: "Chapter " + (i + 1), is_available: true });
    }
    r.fulfill({ json: { items: items, total: 11000, offset: offset, limit: 100 } });
  });
  await search(J, "reading now");
  await J.click("#lib-list .libcard h3"); await J.waitForTimeout(600);
  check("a long chapter list offers Go to chapter", await J.isVisible("#chap-jump-wrap"));
  await J.fill("#chap-jump", "9000"); await J.click("#chap-jump-go"); await J.waitForTimeout(500);
  const firstShown = await J.$eval("#chap-list .chap .n", (n) => n.textContent);
  check("Go to chapter lists from there", asks[asks.length - 1] === 8994 && firstShown === "#8995", { asks, firstShown });
  check("and offers the start again", await J.isVisible("#chap-jump-start"));
  await J.click("#chap-jump-start"); await J.waitForTimeout(500);
  check("From the start lists chapter 1 first", (await J.$eval("#chap-list .chap .n", (n) => n.textContent)) === "#1");
  check("no errors going to a chapter", J.errors.length === 0, J.errors);
  await J.close();

  console.log("Delete unfinished novels");
  const U = await open(browser);
  let asked = null, unfPolls = 0, recountsWhileRunning = 0;
  const found = { count: 5, details_only: 3, partial: 2, chapters: 40, kept: 1 };
  await U.route(/\/api\/novels\/unfinished(\?.*)?$/, (r) => {
    unfPolls++;
    const running = asked ? unfPolls < 4 : false;
    const removing = asked ? { running, kind: asked, done: Math.min(unfPolls - 1, 2), total: 2, failed: 0, current: "A Novel" } : { running: false };
    const progressOnly = new URL(r.request().url()).searchParams.get("progress_only") === "true";
    if (!progressOnly && running) recountsWhileRunning++;
    r.fulfill({ json: progressOnly ? { removing } : Object.assign({}, found, { removing }) });
  });
  await U.route(/\/api\/novels\/unfinished\/remove/, (r) => { asked = new URL(r.request().url()).searchParams.get("kind"); unfPolls = 1; r.fulfill({ json: {} }); });
  await U.evaluate(() => document.getElementById("lib-unfinished").click());
  await U.waitForTimeout(300);
  check("it offers details-only, partly downloaded or both, with counts",
    /3 title/.test(await U.textContent("#unf-details")) && /2 title.*40 chapter/.test(await U.textContent("#unf-partial")) && /5 title/.test(await U.textContent("#unf-all")));
  await U.check('input[name="unf-kind"][value="partial"]');
  check("the button counts the chosen kind", /Delete 2 title/.test(await U.textContent("#unf-go")));
  if (process.env.SHOTS) await U.locator("#lib-unf").screenshot({ path: process.env.SHOTS + "/unfinished-choice.png" });
  U.once("dialog", (d) => d.accept());
  await U.click("#unf-go");
  await U.waitForTimeout(300);
  check("only the chosen kind is asked for", asked === "partial", asked);
  if (process.env.SHOTS) await U.locator("#lib-unf").screenshot({ path: process.env.SHOTS + "/unfinished-progress.png" });
  check("a bar shows how far it has got", await U.isVisible("#unf-progress") && /Deleting/.test(await U.textContent("#unf-text")), await U.textContent("#unf-text"));
  await U.waitForTimeout(3500);
  check("it says when it is done", /Deleted 2 of 2/.test(await U.textContent("#unf-text")), await U.textContent("#unf-text"));
  check("while it runs only the progress is asked for, not a recount", recountsWhileRunning === 0, recountsWhileRunning);
  check("no errors deleting unfinished novels", U.errors.length === 0, U.errors);
  await U.close();

  console.log("Hide NSFW");
  {
    const N = await open(browser);
    if (process.env.SHOTS) await N.screenshot({ path: process.env.SHOTS + "/library-bar.png" });
    await N.click("#lib-filters-btn");
    await N.check("#lib-nonsfw"); await N.waitForTimeout(400);
    if (process.env.SHOTS) await N.screenshot({ path: process.env.SHOTS + "/library-filters.png" });
    const st = await N.textContent("#lib-status");
    check("Hide NSFW leaves out adult-tagged novels and says so", /1 NSFW hidden/.test(st), st);
    await search(N, "filler 00");
    check("they are not found by searching either", !/Filler 00/.test(await N.textContent("#lib-list")));
    await N.reload(); await N.waitForFunction(() => /title\(s\)/.test(document.getElementById("lib-status").textContent));
    check("it stays on after a reload", await N.$eval("#lib-nonsfw", (c) => c.checked));
    await N.click("#lib-filters-btn").catch(() => {});
    if (await N.isHidden("#lib-nonsfw")) await N.click("#lib-filters-btn");
    await N.click("#lib-clear").catch(() => {});
    check("Clear filters leaves it on", await N.$eval("#lib-nonsfw", (c) => c.checked));
    await N.uncheck("#lib-nonsfw");
    check("no errors hiding NSFW", N.errors.length === 0, N.errors);
    await N.close();
  }

  console.log("Adult PIN");
  {
    const P = await open(browser);
    const answers = [];
    P.on("dialog", (d) => (d.type() === "prompt" ? d.accept(answers.shift() || "") : d.accept()));
    const hidden = async (page) => /1 NSFW hidden/.test(await page.textContent("#lib-status"));
    const ticked = (page) => page.$eval("#lib-nonsfw", (c) => c.checked);
    await P.click("#lib-filters-btn");
    answers.push("1234");
    await P.click("#lib-nsfw-pin"); await P.waitForTimeout(800);
    check("setting a PIN hides adult titles", (await ticked(P)) && (await hidden(P)));
    answers.push("9999");
    await P.click("#lib-nonsfw"); await P.waitForTimeout(800);
    check("a wrong PIN keeps them hidden", (await ticked(P)) && (await hidden(P)));
    answers.push("1234");
    await P.click("#lib-nonsfw"); await P.waitForTimeout(800);
    check("the right PIN shows them", !(await ticked(P)) && !(await hidden(P)));
    const Q = await open(browser);
    check("another tab starts with them hidden", await hidden(Q));
    await Q.close();
    answers.push("1234", "");
    await P.click("#lib-nsfw-pin"); await P.waitForTimeout(800);
    let asked = 0;
    P.on("dialog", (d) => { if (d.type() === "prompt") asked++; });
    if (await ticked(P)) { await P.click("#lib-nonsfw"); await P.waitForTimeout(600); }
    check("with the PIN removed they show with no PIN asked", !(await ticked(P)) && !(await hidden(P)) && asked === 0, asked);
    check("no errors with the PIN", P.errors.length === 0, P.errors);
    await P.close();
  }

  console.log("Reading screen");
  {
    const S = await open(browser);
    await search(S, "reading now");
    await S.click("#lib-list .libcard >> nth=0"); await S.waitForSelector(".chap");
    await S.click(".chap >> nth=0");
    await S.waitForFunction(() => document.getElementById("reader-title").textContent === "Chapter 1");
    check("a progress line shows while reading", !(await S.$eval("#read-progress", (b) => b.classList.contains("hidden"))));
    // a long chapter, to scroll in
    await S.evaluate(() => { const c = document.getElementById("reader-content"); c.innerHTML += c.innerHTML.repeat(6); });
    await S.evaluate(() => window.scrollTo(0, 200)); await S.waitForTimeout(150);
    await S.evaluate(() => window.scrollTo(0, 900)); await S.waitForTimeout(300);
    check("scrolling down tucks the bars away", await S.evaluate(() => document.body.classList.contains("bars-off")));
    await S.evaluate(() => window.scrollTo(0, 500)); await S.waitForTimeout(300);
    check("scrolling up brings them back", !(await S.evaluate(() => document.body.classList.contains("bars-off"))));
    await S.click("#aa-btn");
    await S.click("#aa-spacing .chip >> text=Airy");
    check("line spacing is a reading setting", await S.$eval("#reader-content", (c) => c.classList.contains("sp-airy")));
    check("the settings stay open while one is picked", await S.isVisible("#aa-panel"));
    if (process.env.SHOTS) await S.screenshot({ path: process.env.SHOTS + "/reading-settings.png" });
    await S.click("#aa-tap .chip >> text=On");
    await S.keyboard.press("Escape");
    const before = await S.evaluate(() => window.scrollY);
    await S.mouse.click(Math.round(S.viewportSize().width * 0.9), 400); await S.waitForTimeout(700);
    check("with Tap to turn, a tap on the right edge scrolls a screen", (await S.evaluate(() => window.scrollY)) > before + 200,
      [before, await S.evaluate(() => window.scrollY)]);
    check("no errors on the reading screen", S.errors.length === 0, S.errors);
    await S.close();
  }

  console.log("Comics by the page");
  {
    const C = await open(browser);
    const id = IDS["Solo Leveling: Ragnarok"];
    const novel = await C.evaluate(async ([t, i]) => (await fetch("/api/novel/" + i, { headers: { Authorization: "Bearer " + t } })).json(), [TOKEN, id]);
    let tags = ["Manga"], shape = () => [600, 900];
    const pages = 8;
    await C.route(/\/api\/chapter\/m\d\/read/, (r) => {
      const n = +r.request().url().match(/chapter\/m(\d)/)[1];
      const content = [...Array(pages).keys()].map((p) => `<p><img src="images/${n}${p + 1}.jpg" alt="x"/></p>`).join("");
      r.fulfill({ json: { novel: { ...novel, manga: true, tags }, chapter: { id: "m" + n, serial: n, title: "M" + n },
        content, previous_id: n > 1 ? "m" + (n - 1) : null, next_id: n < 3 ? "m" + (n + 1) : null } });
    });
    await C.route(/\/api\/chapter\/image\//, (r) => {
      const p = r.request().url().match(/image\/(\d)(\d)/), [w, h] = shape(+p[2]);
      r.fulfill({ contentType: "image/svg+xml", body: `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}"><rect width="100%" height="100%" fill="#eee"/><text x="40%" y="55%" font-size="160">${p[2]}</text></svg>` });
    });
    await C.route(/\/api\/read-history\/add\/m/, (r) => r.fulfill({ json: true }));
    const pos = () => C.textContent("#reader-pos");
    const paged = () => C.evaluate(() => document.body.classList.contains("paged"));
    const left = () => C.$$eval("#reader-content img.shown", (l) => l.map((i) => [i.getBoundingClientRect().x, i.alt.split(" ")[1]])
      .sort((a, b) => a[0] - b[0]).map((x) => +x[1]));
    const read = async (chapter, scroll) => {  // from Continue reading, as a reader would
      await C.evaluate(([i, c, s]) => {
        const p = JSON.parse(localStorage.getItem("lncrawl_reader_pos") || "{}");
        p[i] = { id: c, serial: 1, ts: Date.now(), scroll: s };
        localStorage.setItem("lncrawl_reader_pos", JSON.stringify(p));
      }, [id, chapter, scroll || 0]);
      await C.reload();
      await C.waitForFunction(() => /title\(s\)/.test(document.getElementById("lib-status").textContent));
      await search(C, "ragnarok");
      await C.click("#lib-list .libcard >> nth=0"); await C.waitForSelector("#view-novel:not(.hidden)");
      await C.click("#continue-btn");
      await C.waitForFunction(() => /^M/.test(document.getElementById("reader-title").textContent));
      await C.waitForFunction(() => !document.querySelector("#reader-content img.pending"));
      await C.waitForTimeout(100);
    };
    await read("m1");
    check("a manga opens by the page, its cover alone", (await paged()) && (await pos()) === "#1 · 1 / 8", await pos());
    await C.keyboard.press("ArrowLeft");
    check("the left arrow goes on, two pages side by side, right to left",
      JSON.stringify(await left()) === "[3,2]", [await pos(), await left()]);
    if (process.env.SHOTS) { await C.waitForTimeout(400); await C.screenshot({ path: process.env.SHOTS + "/pages-two.png" }); }
    await C.mouse.click(100, 450);
    check("a click on the left edge goes on", (await pos()) === "#1 · 4–5 / 8", await pos());
    await C.mouse.click(1200, 450);
    check("a click on the right edge goes back", (await pos()) === "#1 · 2–3 / 8", await pos());
    await C.mouse.click(640, 450); await C.waitForTimeout(400);
    check("the middle brings the bars", !(await C.evaluate(() => document.body.classList.contains("bars-off"))));
    if (process.env.SHOTS) await C.screenshot({ path: process.env.SHOTS + "/pages-bars.png" });
    await C.click("#aa-btn");
    if (process.env.SHOTS) await C.screenshot({ path: process.env.SHOTS + "/pages-aa.png" });
    await C.click("#aa-spread .chip >> text=Shifted");
    check("shifted, the pairs start from the first page", (await pos()) === "#1 · 1–2 / 8", await pos());
    await C.click("#aa-spread .chip >> text=One page");
    await C.mouse.click(100, 450);
    check("a click that closes the settings turns no page", (await C.isHidden("#aa-panel")) && (await pos()) === "#1 · 2 / 8", await pos());
    await C.click("#aa-btn"); await C.click("#aa-spread .chip >> text=Two pages");
    await C.click("#aa-dir .chip >> text=Left to right"); await C.keyboard.press("Escape");
    check("left to right, for this title", JSON.stringify(await left()) === "[2,3]", await left());
    await C.keyboard.press("ArrowRight");
    check("the right arrow goes on then", (await pos()) === "#1 · 4–5 / 8", await pos());
    await C.keyboard.press("Escape"); await C.waitForTimeout(300); await C.click("#mode-btn"); await C.waitForTimeout(300);
    const mid = await C.evaluate(() => window.scrollY / (document.documentElement.scrollHeight - window.innerHeight));
    check("switched to scrolling, it is at the same place", !(await paged()) && Math.abs(mid - 3 / 7) < 0.05, mid);
    await C.keyboard.press("Escape"); await C.waitForTimeout(300); await C.click("#mode-btn");
    check("and back", (await paged()) && (await pos()) === "#1 · 4–5 / 8", await pos());
    await C.keyboard.press("End"); await C.keyboard.press("ArrowRight");
    await C.waitForFunction(() => /^#2 · 1 /.test(document.getElementById("reader-pos").textContent));
    await C.keyboard.press("ArrowLeft");
    await C.waitForFunction(() => /^#1 · /.test(document.getElementById("reader-pos").textContent));
    check("past the end is the next chapter, and back is the last page of this one", (await pos()) === "#1 · 8 / 8", await pos());
    await C.$eval("#page-range", (r) => { r.value = 5; r.dispatchEvent(new Event("input")); });
    check("the slider goes to a page", (await pos()) === "#1 · 4–5 / 8", await pos());
    await read("m1", 3 / 7);
    check("it opens again where it was left", (await pos()) === "#1 · 4–5 / 8", await pos());

    shape = (p) => (p === 4 ? [1200, 900] : [600, 900]);
    await read("m2", 3 / 7);
    check("a wide picture is shown alone", (await pos()) === "#2 · 4 / 8", await pos());

    await C.evaluate(() => localStorage.removeItem("lncrawl_reader_prefs"));
    await C.setViewportSize({ width: 390, height: 800 });
    shape = () => [600, 900];
    await read("m2");
    check("a phone shows one page", (await pos()) === "#2 · 1 / 8", await pos());
    const swipe = (dx) => C.$eval("#reader-content", (c, d) => {
      const at = (x) => [new Touch({ identifier: 1, target: c, clientX: x, clientY: 300 })];
      c.dispatchEvent(new TouchEvent("touchstart", { touches: at(200), changedTouches: at(200) }));
      c.dispatchEvent(new TouchEvent("touchend", { changedTouches: at(200 + d) }));
    }, dx);
    await swipe(120);
    check("a swipe to the right pulls in the next page of a manga", (await pos()) === "#2 · 2 / 8", await pos());
    await swipe(-120);
    check("and one to the left the page before", (await pos()) === "#2 · 1 / 8", await pos());
    await C.mouse.click(195, 400); await C.waitForTimeout(400);
    if (process.env.SHOTS) await C.screenshot({ path: process.env.SHOTS + "/pages-phone.png" });
    const wide = await C.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check("nothing runs off the side", wide <= 1, wide);
    const tops = await C.$$eval(".reader-nav button", (l) => new Set(l.map((b) => { const r = b.getBoundingClientRect(); return Math.round((r.y + r.height / 2) / 8); })).size);
    check("the chapter buttons stay on one row", tops === 1 && /Next ch/.test(await C.textContent("#next-btn")), tops);
    tags = ["Manhwa"]; await read("m2");
    check("a manhwa scrolls", !(await paged()) && (await C.isVisible("#mode-btn")) && (await pos()) === "#2", await pos());
    if (process.env.SHOTS) await C.screenshot({ path: process.env.SHOTS + "/scroll-phone.png" });
    tags = ["Manga"]; shape = () => [600, 3000]; await read("m2");
    check("so do long strips tagged as manga", !(await paged()));
    await C.keyboard.press("Escape"); await C.waitForTimeout(300); await C.click("#nav-back");
    check("leaving it leaves the pages", !(await paged()) && (await C.isHidden("#mode-btn")));
    check("no errors by the page", C.errors.length === 0, C.errors);
    await C.close();
  }

  console.log("Turning pages");
  {
    const R = await open(browser);
    const reads = [], marked = [];
    R.on("request", (r) => {
      if (/\/api\/chapter\/[^/]+\/read/.test(r.url())) reads.push(r.url());
      if (r.method() === "POST" && /\/api\/read-history\/add\//.test(r.url())) marked.push(r.url());
    });
    const chapters = await R.evaluate(async ([t, id]) => (await (await fetch(
      "/api/novel/" + id + "/chapters?limit=10", { headers: { Authorization: "Bearer " + t } })).json()).items, [TOKEN, IDS["Reading Now"]]);
    const second = chapters.find((c) => c.serial === 2).id;
    await search(R, "reading now");
    await R.click("#lib-list .libcard >> nth=0"); await R.waitForSelector(".chap");
    await R.click(".chap >> nth=0");
    await R.waitForFunction(() => document.getElementById("reader-title").textContent === "Chapter 1");
    await R.waitForTimeout(500);
    const ofSecond = () => reads.filter((u) => u.includes(second));
    check("the next chapter is fetched while this one is read, not as read",
      ofSecond().length === 1 && /preload=true/.test(ofSecond()[0]) && marked.length === 0, { reads, marked });
    await R.click("#next-btn");
    await R.waitForFunction(() => document.getElementById("reader-title").textContent === "Chapter 2", null, { timeout: 2000 });
    await R.waitForTimeout(500);
    check("Next shows it without asking for it again", ofSecond().length === 1, ofSecond());
    check("opened, it is counted as read", marked.length === 1 && marked[0].includes(second), marked);
    check("and the one after is fetched ahead in turn",
      reads.some((u) => u.includes(chapters.find((c) => c.serial === 3).id) && /preload=true/.test(u)), reads);
    check("no errors turning pages", R.errors.length === 0, R.errors);
    await R.close();
  }

  console.log("Offline copies");
  {
    // its own context: the others block the service worker (see open())
    const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const S = await context.newPage();
    S.errors = [];
    S.on("pageerror", (e) => S.errors.push(e.message));
    await S.goto(READER);
    await S.evaluate((t) => localStorage.setItem("lncrawl_token", t), TOKEN);
    await S.evaluate(() => navigator.serviceWorker.ready);
    await S.goto(READER); // now under the service worker's control
    await S.waitForFunction(() => /title\(s\)/.test(document.getElementById("lib-status").textContent));
    const kept = await S.evaluate(async ([t, novel]) => {
      const get = (u) => fetch(u, { headers: { Authorization: "Bearer " + t } });
      await get("/api/jobs?limit=5");
      await get("/api/novels/unfinished");
      await get("/api/novels?limit=5");
      const chapter = (await (await get("/api/novel/" + novel + "/chapters?limit=1")).json()).items[0].id;
      await get("/api/chapter/" + chapter + "/read?auto_fetch=false&preload=true");
      await new Promise((r) => setTimeout(r, 500));
      const urls = async (name) => (await (await caches.open(name)).keys()).map((r) => new URL(r.url).pathname);
      const auto = await (await caches.open("lncrawl-reader-auto-v1")).keys();
      const reads = auto.map((r) => new URL(r.url)).filter((u) => u.pathname.includes(chapter)).map((u) => u.search);
      return { auto: await urls("lncrawl-reader-auto-v1"), saved: await urls("lncrawl-reader-v1"), reads };
    }, [TOKEN, IDS["Reading Now"]]);
    check("a chapter fetched ahead is kept as itself, to open again offline",
      JSON.stringify(kept.reads) === '["?auto_fetch=false"]', kept.reads);
    check("what is read is kept for offline", kept.auto.includes("/api/novels"), kept.auto);
    check("job and unfinished polls are not kept",
      !kept.auto.concat(kept.saved).some((p) => p.startsWith("/api/job") || p.startsWith("/api/novels/unfinished")), kept);
    check("copies on the way past stay out of the saved-for-offline cache",
      !kept.saved.some((p) => p.startsWith("/api/")), kept.saved);
    check("no errors with the service worker", S.errors.length === 0, S.errors);
    await context.close();
  }

  console.log("Phone");
  await A.setViewportSize({ width: 390, height: 800 }); await A.waitForTimeout(300);
  const overflow = await A.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check("nothing runs off the side on a phone", overflow <= 1, overflow);

  check("no errors in the page", A.errors.length === 0 && B.errors.length === 0, A.errors.concat(B.errors));
  await browser.close();
  console.log(failures ? failures + " check(s) failed" : "all checks passed");
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
