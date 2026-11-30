// Render a public Gemini share link in headless Chromium and print its turns as JSON.
//
// Gemini's share page is an empty shell; the conversation is loaded client-side by a
// batchexecute RPC, so a plain HTTP fetch sees nothing. Rendering it the way a visitor's
// browser does needs no login and bypasses nothing: the link is public.
//
// Usage: node gemini_render.mjs <share-url>
// Output (stdout): {"title": "...", "turns": [{"role": "user"|"assistant", "text": "..."}]}
// Playwright is resolved from PLAYWRIGHT_MODULE, else from the global npm root.
import { execFileSync } from "node:child_process";
import { pathToFileURL } from "node:url";
import { join } from "node:path";

const url = process.argv[2];
if (!url) {
  console.error("usage: node gemini_render.mjs <share-url>");
  process.exit(2);
}

const modulePath =
  process.env.PLAYWRIGHT_MODULE ||
  join(execFileSync("npm", ["root", "-g"], { encoding: "utf8" }).trim(), "playwright", "index.mjs");
const { chromium } = await import(pathToFileURL(modulePath).href);

const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  await page.goto(url, { waitUntil: "networkidle", timeout: 45000 });
  await page.waitForSelector("user-query, message-content", { timeout: 20000 }).catch(() => {});
  await page.waitForTimeout(1500);
  const out = await page.evaluate(() => {
    // Document order keeps turns in sequence: each user-query is followed by its response.
    const turns = [];
    document.querySelectorAll("user-query, message-content").forEach((el) => {
      let text;
      if (el.matches("user-query")) {
        // The bubble holds a screen-reader "You said" label and the text again; keep the lines only.
        const lines = [...el.querySelectorAll(".query-text-line")].map((l) => l.innerText.trim());
        text = lines.filter(Boolean).join("\n");
      } else {
        text = el.innerText.trim();
      }
      if (!text) return;
      turns.push({ role: el.matches("message-content") ? "assistant" : "user", text });
    });
    return { title: document.querySelector("h1, h2")?.innerText?.trim() || "", turns };
  });
  console.log(JSON.stringify(out));
} finally {
  await browser.close();
}
