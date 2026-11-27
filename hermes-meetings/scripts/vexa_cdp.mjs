// vexa_cdp.mjs — act in the meeting the bot is sitting in.
//
// The Vexa bot joins the call in a real Chromium inside the vexa-lite container. This driver
// attaches to THAT browser over CDP (the local patch opens a DevTools port) and acts on the page
// the meeting is running in — so the agent can write in the meeting chat, click through the UI, and
// read the shared screen, instead of only hearing it.
//
// It runs INSIDE the container (node + playwright live there) and talks to the bot's browser on
// 127.0.0.1:9222. The host pipes this file in with `docker exec -i ... node --input-type=module -`.
//
//   chat --text "..."   post a message to the meeting chat
//   join                walk the meeting's pre-join screen (guest sign-in, name, "ask to join")
//   discover            dump the chat-related elements (for when the selectors moved)
//   pages               list the pages the browser has
//
// Output: one JSON object on stdout.

const ENDPOINT = process.env.VEXA_CDP_ENDPOINT || "http://127.0.0.1:9222";
const PLATFORM_HINTS = /meet\.google\.com|zoom\.us|teams\.microsoft|jitsi|jitsi\.meet|bigbluebutton/i;

// The pre-join screens, in the order they usually appear. Meet (signed out) shows
// "Continue as guest" first, then a name box and "Ask to join"; Zoom asks for a name;
// Jitsi asks for a name and then "Join meeting".
const GUEST_ENTRY = [
  'button[aria-label="Continue as guest"]',
  'button:has-text("Continue as guest")',
  '[aria-label="Continue as guest"]',
];
const NAME_INPUT = [
  'input[aria-label="Your name"]',
  'input[aria-label="Enter your name"]',
  'input[placeholder="Enter your name"]',
  'input[aria-label*="your name" i]',
  'input[placeholder*="your name" i]',
];
const ASK_TO_JOIN = [
  'button[aria-label="Join now without microphone & camera"]',
  'button[aria-label="Ask to join"]',
  'button:has-text("Ask to join")',
  'button[aria-label="Join now"]',
  'button:has-text("Join now")',
  'div[aria-label="Join meeting"]',
  'button:has-text("Join meeting")',
  '[data-testid="prejoin.joinMeeting"]',
];

// Chat input candidates, best first. Meet's has been a textarea with
// aria-label "Send a message to everyone"; Zoom and Teams differ. When the platform ships a
// redesign the chain misses and `discover` shows what is there instead.
const INPUT_SELECTORS = [
  'textarea[aria-label*="send a message" i]',
  'input[aria-label*="send a message" i]',
  'textarea[placeholder*="send a message" i]',
  'input[placeholder*="send a message" i]',
  'textarea[aria-label*="chat" i]',
  'input[aria-label*="chat" i]',
  '[contenteditable="true"][aria-label*="message" i]',
  '[contenteditable="true"][aria-label*="chat" i]',
  'textarea[placeholder*="chat" i]',
  'input[placeholder*="chat" i]',
];

// Buttons that open the chat panel.
const OPEN_CHAT_SELECTORS = [
  'button[aria-label*="chat with everyone" i]',
  'button[aria-label*="open chat" i]',
  'button[aria-label*="chat" i]',
  '[role="button"][aria-label*="chat" i]',
];

function out(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

async function connect() {
  const { chromium } = await import("playwright");
  // JS spells it connectOverCDP (connect_over_cdp is the Python name).
  const browser = await chromium.connectOverCDP(ENDPOINT);
  const contexts = browser.contexts();
  if (!contexts.length) throw new Error("no browser context over CDP");
  const ctx = contexts[0];
  const pages = ctx.pages();
  if (!pages.length) throw new Error("no pages open in the meeting browser");
  const page =
    pages.find((p) => PLATFORM_HINTS.test(p.url())) ||
    pages[pages.length - 1];
  return { browser, ctx, pages, page };
}

async function findChatInput(page) {
  for (const sel of INPUT_SELECTORS) {
    const loc = page.locator(sel);
    const n = await loc.count().catch(() => 0);
    for (let i = 0; i < n; i++) {
      const el = loc.nth(i);
      if (await el.isVisible().catch(() => false)) return { sel, el };
    }
  }
  return null;
}

async function openChatPanel(page) {
  for (const sel of OPEN_CHAT_SELECTORS) {
    const loc = page.locator(sel);
    const n = await loc.count().catch(() => 0);
    for (let i = 0; i < n; i++) {
      const el = loc.nth(i);
      if (!(await el.isVisible().catch(() => false))) continue;
      // Only a button that is NOT the message box opens the panel.
      const tag = await el.evaluate((e) => e.tagName.toLowerCase()).catch(() => "");
      if (tag === "textarea" || tag === "input") continue;
      await el.click({ timeout: 3000 }).catch(() => {});
      await page.waitForTimeout(1200);
      return { opened: true, via: sel };
    }
  }
  return { opened: false };
}

async function discover(page) {
  return page.evaluate(() => {
    const out = [];
    const els = document.querySelectorAll(
      'textarea, input, [contenteditable="true"], button, [role="button"], [role="textbox"]'
    );
    for (const el of els) {
      const r = el.getBoundingClientRect();
      const visible = !!(r.width && r.height);
      const aria = el.getAttribute("aria-label") || "";
      const ph = el.getAttribute("placeholder") || "";
      const cls = (el.getAttribute("class") || "").slice(0, 60);
      if (!aria && !ph && !/chat|message|send/i.test(cls)) continue;
      out.push({
        tag: el.tagName.toLowerCase(),
        role: el.getAttribute("role") || "",
        aria,
        placeholder: ph,
        cls,
        contenteditable: el.getAttribute("contenteditable") || "",
        visible,
        value: "value" in el ? String(el.value || "").slice(0, 40) : "",
      });
    }
    return out.slice(0, 60);
  });
}

async function cmdChat(page, args) {
  const text = args.text || "";
  if (!text) throw new Error("--text is required");

  let found = await findChatInput(page);
  let opened = null;
  if (!found) {
    opened = await openChatPanel(page);
    if (opened.opened) found = await findChatInput(page);
  }
  if (!found) {
    const d = await discover(page);
    out({ ok: false, error: "chat input not found", opened, candidates: d });
    return 3;
  }

  await found.el.click({ timeout: 5000 }).catch(() => {});
  // Playwright's fill() uses the native value setter and fires input/change, which is what
  // React-controlled inputs need — a plain evaluate("el.value = ..") would not update state.
  await found.el.fill(text, { timeout: 5000 });
  const filled = await found.el.inputValue().catch(() => "");
  await found.el.press("Enter", { timeout: 5000 }).catch(() => {});
  await page.waitForTimeout(700);
  const after = await found.el.inputValue().catch(() => "");

  // Verified by the input being cleared (the message left) — Meet clears the box on send.
  const sent = after.length === 0 && filled.length > 0;
  out({
    ok: sent,
    selector: found.sel,
    opened,
    filled: filled.slice(0, 80),
    after: after.slice(0, 40),
    sent,
    url: page.url(),
  });
  return sent ? 0 : 4;
}

async function cmdDiscover(page) {
  out({ ok: true, url: page.url(), candidates: await discover(page) });
  return 0;
}

async function cmdPages(ctx) {
  const pages = ctx.pages().map((p) => ({ url: p.url(), title: "" }));
  out({ ok: true, pages });
  return 0;
}

// Google Meet IGNORES synthetic input: Playwright/CDP clicks arrive with
// isTrusted=false and no pointer movement, and Meet's lobby simply does not
// react. Vexa already solved this — its join brick routes Meet through a
// "humanized" interactor that moves the real X pointer (xdotool/XTEST) along a
// recorded trajectory. We reuse that exact interactor here, so the driver's
// clicks are trusted the same way the brick's are.
const HUMANIZED_PATH = "/app/core/meetings/modules/join/dist/googlemeet/humanized";

async function makeHumanizer(page) {
  try {
    const mod = await import(`file://${HUMANIZED_PATH}/index.js`);
    const { HumanizedInteractor, MOCAP_LIBRARY } = mod.default || mod;
    const humanizer = new HumanizedInteractor(MOCAP_LIBRARY, { display: ":99" });
    if (!(await humanizer.available())) return null;
    await humanizer.calibrate(page);
    return humanizer;
  } catch {
    return null;
  }
}

async function cmdJoin(page, args) {
  // Walk the pre-join screen. Meet (signed out) shows "Continue as guest" FIRST and
  // only then the name box; the bot's own join brick knows neither, so it sat on that
  // screen forever. Each step is optional: a platform may skip it.
  const steps = [];
  const problems = [];

  // Meet only accepts real pointer input, so the humanized interactor is the
  // primary path; the synthetic clicks are the fallback for other platforms.
  const humanizer = await makeHumanizer(page);
  if (!humanizer) steps.push("no humanized input available (xdotool/display missing)");

  // Click an element by aria-label, the way Meet's UI offers it:
  //   - pick the match that actually HAS a size (Meet keeps hidden duplicates behind overlays)
  //   - scroll it into the viewport first (the guest button sits below the fold)
  //   - click with the REAL pointer (Meet ignores synthetic clicks)
  const clickByLabel = async (label) => {
    const handles = await page.locator(`[aria-label="${label}"]`).elementHandles({ timeout: 2500 }).catch(() => []);
    if (!handles.length) return "not found";
    for (const h of handles) {
      const box = await h.boundingBox().catch(() => null);
      if (!box || box.width < 5 || box.height < 5) continue;
      await h.scrollIntoViewIfNeeded({ timeout: 4000 }).catch(() => {});
      await page.waitForTimeout(300);
      const box2 = await h.boundingBox().catch(() => null);
      if (!box2 || box2.width < 5 || box2.height < 5) continue;
      if (humanizer) {
        await humanizer.calibrate(page, true).catch(() => {});
        try {
          await humanizer.navigateAndClick(page, h);
          return "clicked";
        } catch (e) {
          problems.push(`${label}: humanized: ${String(e.message || e).slice(0, 90)}`);
        }
      }
      try {
        await h.click({ timeout: 3000 });
        return "clicked (synthetic)";
      } catch {
        const dom = await h.evaluate((e) => { e.click(); return true; }).catch(() => false);
        if (dom) return "clicked (dom)";
      }
    }
    return "all matches were hidden";
  };

  // Is there a join affordance on the page right now (any of the shapes Meet uses)?
  const hasJoinAffordance = async () => {
    const labels = await page
      .evaluate(() => [...document.querySelectorAll("[aria-label]")].map((e) => e.getAttribute("aria-label") || ""))
      .catch(() => []);
    return labels.some(
      (l) => /continue as guest|join now|ask to join|enter your name/i.test(l)
    );
  };

  // Meet's FIRST visit with a fresh profile lands on the Google Workspace marketing
  // page instead of the meeting, with Meet's real lobby rendered UNDERNEATH it. So the
  // wall is detected by its own URL/text, not by "is a lobby button present" — the
  // lobby is always present underneath. A second navigation to the same URL gets
  // through (the first visit leaves the cookie Meet needs).
  const onWall = async () => {
    if (/workspace\.google\.com\/products\/meet/i.test(page.url())) return true;
    const t = await page.evaluate(() => document.body.innerText || "").catch(() => "");
    // Three walls, one detector:
    //   - the marketing page (first visit with a fresh profile)
    //   - "You can't join this video call" (Meet's answer for a signed-out guest here)
    //   - the sign-in sheet
    return /Try Meet for work|Sign up for productivity|can't join this video call|Sign in error/i.test(t);
  };
  // Navigate with a QUERY string and NO fragment. Meet serves the sign-in screen for
  // the query form, but the hash form (which the Vexa join brick uses: #config.startWith-
  // AudioMuted=...) lands on the "You can't join this video call" wall instead.
  const cleanUrl = (() => {
    try {
      const u = new URL(args.url || page.url());
      u.hash = "";
      if (!u.searchParams.get("hl")) u.searchParams.set("hl", "en");
      return u.toString();
    } catch {
      return args.url || page.url();
    }
  })();

  // The bot's own join brick navigates with the hash form and lands on the wall, so the
  // driver re-navigates with the query form AFTER the brick, then acts quickly: Meet
  // bounces the query form to the wall after a few seconds.
  const waitFor = async (label, timeout) =>
    page
      .locator(`[aria-label="${label}"]`)
      .first()
      .waitFor({ state: "visible", timeout })
      .then(() => true)
      .catch(() => false);

  for (let attempt = 0; attempt < 3; attempt++) {
    if (attempt > 0 && !(await onWall()) && !(await hasJoinAffordance())) break;
    steps.push(`navigated to the query form (attempt ${attempt + 1})`);
    await page.goto(cleanUrl, { waitUntil: "domcontentloaded", timeout: 45000 }).catch(() => {});
    // The sign-in sheet takes several seconds to render; wait for the button, not a timer.
    if (await waitFor("Continue as guest", 25000)) break;
    if (!(await waitFor("Join now without microphone & camera", 6000))) {
      steps.push("no guest button yet — reloading");
      await page.reload({ waitUntil: "domcontentloaded", timeout: 45000 }).catch(() => {});
      await page.waitForTimeout(1500);
    }
  }

  // 1. The sign-in sheet sits over the lobby. "Continue as guest" is the way in when it
  //    is there; otherwise "Other ways to join" dismisses the sheet and reveals the lobby.
  const guest = await clickByLabel("Continue as guest");
  if (guest === "clicked") {
    steps.push("continued as guest");
  } else {
    const other = await clickByLabel("Other ways to join");
    if (other === "clicked") {
      steps.push("dismissed the sign-in sheet via Other ways to join");
      await page.waitForTimeout(2000);
    } else {
      problems.push(`Continue as guest: ${guest} / Other ways to join: ${other}`);
    }
  }

  // 2. Meet has no camera in this container, so the pre-join screen shows a "Camera not
  //    found" error OVER the join button (which is then zero-size and unclickable).
  //    Turning the camera off dismisses it.
  await waitFor("Turn off camera", 12000);
  const cameraError = await page
    .evaluate(() => /camera not found/i.test(document.body.innerText))
    .catch(() => false);
  if (cameraError) {
    const cam = await clickByLabel("Turn off camera");
    if (cam === "clicked") {
      steps.push("turned the camera off");
    } else {
      problems.push(`Turn off camera: ${cam}`);
    }
  }

  // 3. The name box (fill it if the brick did not).
  for (const sel of NAME_INPUT) {
    const loc = page.locator(sel);
    const n = await loc.count().catch(() => 0);
    for (let i = 0; i < n; i++) {
      const el = loc.nth(i);
      if (!(await el.isVisible().catch(() => false))) continue;
      const value = await el.inputValue().catch(() => "");
      if (!value) {
        await el.fill(args.name || "Hermes (transcribing)", { timeout: 5000 }).catch(() => {});
        steps.push(`named ${sel}`);
      }
      break;
    }
    if (steps.some((s) => s.startsWith("named"))) break;
  }

  // 4. The join button — Meet disables it until the name is set, so the name comes first.
  await waitFor("Join now without microphone & camera", 15000);
  const joined = await clickByLabel("Join now without microphone & camera");
  if (joined === "clicked") {
    steps.push("clicked Join now without microphone & camera");
  } else {
    problems.push(`Join now: ${joined}`);
  }
  await page.waitForTimeout(6000);

  const inCall = await page
    .evaluate(() => {
      const labels = [...document.querySelectorAll("[aria-label]")].map((e) => e.getAttribute("aria-label") || "");
      return {
        chat: labels.some((l) => /chat with everyone/i.test(l)),
        leave: labels.some((l) => /leave call|leave meeting/i.test(l)),
        stillPrejoin: !!document.querySelector('[data-testid="prejoin.joinMeeting"]'),
      };
    })
    .catch(() => ({ chat: false, leave: false, stillPrejoin: false, pageGone: true }));
  out({ ok: inCall.chat || inCall.leave, steps, problems, inCall, url: page.url() });
  return inCall.chat || inCall.leave ? 0 : 5;
}

async function cmdMic(page, args) {
  // Meet joins the bot MUTED, and Vexa's own toggle does not read the current state — it
  // just clicks whatever it finds. So the state has to be read from the button's own label:
  // "Turn on microphone" means the mic is MUTED, "Turn off microphone" means it is live.
  const want = (args.state || "on").toLowerCase() === "on";
  const labels = await page
    .evaluate(() => [...document.querySelectorAll("[aria-label]")].map((e) => e.getAttribute("aria-label") || ""))
    .catch(() => []);
  const label = labels.find((l) => /^(turn on|turn off) microphone$|^toggle mute audio$/i.test(l.trim()));
  if (!label) {
    out({ ok: false, error: "no microphone button found", labels: labels.slice(0, 12) });
    return 6;
  }
  const muted = /^turn on microphone$/i.test(label.trim());
  if (muted === !want) {
    out({ ok: true, changed: false, muted, label });   // already in the wanted state
    return 0;
  }
  const handles = await page.locator(`[aria-label="${label}"]`).elementHandles({ timeout: 2500 }).catch(() => []);
  for (const h of handles) {
    const box = await h.boundingBox().catch(() => null);
    if (!box || box.width < 5 || box.height < 5) continue;
    await h.scrollIntoViewIfNeeded({ timeout: 3000 }).catch(() => {});
    const humanizer = await makeHumanizer(page);
    let ok = false;
    if (humanizer) ok = await humanizer.navigateAndClick(page, h).then(() => true).catch(() => false);
    if (!ok) ok = await h.evaluate((e) => { e.click(); return true; }).catch(() => false);
    if (ok) {
      await page.waitForTimeout(900);
      const now = await page
        .evaluate(() => [...document.querySelectorAll("[aria-label]")].map((e) => e.getAttribute("aria-label") || ""))
        .catch(() => []);
      const nowLabel = now.find((l) => /^(turn on|turn off) microphone$/i.test(l.trim()));
      const nowMuted = /^turn on microphone$/i.test((nowLabel || "").trim());
      out({ ok: nowMuted === !want, changed: true, muted: nowMuted, label: nowLabel || label });
      return 0;
    }
  }
  out({ ok: false, error: "the microphone button was not clickable", label });
  return 6;
}

async function main() {
  const argv = process.argv.slice(2);
  const cmd = argv[0] || "pages";
  const args = {};
  for (let i = 1; i < argv.length; i += 2) {
    args[argv[i].replace(/^--/, "")] = argv[i + 1];
  }
  const { browser, ctx, page } = await connect();
  try {
    if (cmd === "chat") return await cmdChat(page, args);
    if (cmd === "join") return await cmdJoin(page, args);
    if (cmd === "mic") return await cmdMic(page, args);
    if (cmd === "discover") return await cmdDiscover(page);
    return await cmdPages(ctx);
  } finally {
    await browser.close().catch(() => {});
  }
}

main()
  .then((code) => process.exit(code || 0))
  .catch((e) => {
    out({ ok: false, error: String(e && e.message ? e.message : e) });
    process.exit(1);
  });
