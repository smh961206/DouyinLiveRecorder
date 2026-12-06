// Read the post response produced by Douyin's own page code. Input (including
// cookies) arrives on stdin, never in a command line or browser log.
import puppeteer from "puppeteer";

const input = JSON.parse(await new Promise((resolve, reject) => {
  let chunks = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", chunk => {
    chunks += chunk;
    if (chunks.length > 100_000) reject(new Error("input too large"));
  });
  process.stdin.on("end", () => resolve(chunks));
  process.stdin.on("error", reject);
}));

const { sec_uid: secUid, cookie } = input;
if (typeof secUid !== "string" || !/^[A-Za-z0-9_-]+$/.test(secUid)) {
  throw new Error("invalid creator");
}

const chrome = process.env.DOUYIN_CHROME_PATH || (
  process.platform === "darwin"
    ? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    : undefined
);
let proxy;
if (input.proxy) {
  proxy = new URL(input.proxy.includes("://") ? input.proxy : `http://${input.proxy}`);
  if (!["http:", "https:", "socks5:"].includes(proxy.protocol)) {
    throw new Error("unsupported proxy");
  }
}
let browser;
try {
  browser = await puppeteer.launch({
    headless: true,
    ...(chrome ? { executablePath: chrome } : {}),
    args: ["--no-sandbox", "--disable-setuid-sandbox",
      ...(proxy ? [`--proxy-server=${proxy.protocol}//${proxy.hostname}:${proxy.port}`] : [])],
  });
  const page = await browser.newPage();
  if (proxy?.username || proxy?.password) {
    await page.authenticate({ username: decodeURIComponent(proxy.username),
      password: decodeURIComponent(proxy.password) });
  }
  if (cookie) {
    const cookies = cookie.split(";").map(part => {
      const equal = part.indexOf("=");
      if (equal < 1) return null;
      const name = part.slice(0, equal).trim();
      if (!/^[A-Za-z0-9_-]+$/.test(name)) return null;
      return { name, value: part.slice(equal + 1).trim(), domain: ".douyin.com", path: "/", secure: true };
    }).filter(Boolean);
    if (cookies.length) await page.setCookie(...cookies);
  }

  let found = null;
  let wake;
  const ready = new Promise(resolve => { wake = resolve; });
  page.on("response", async response => {
    try {
      const url = new URL(response.url());
      if (url.hostname !== "www.douyin.com" ||
          !url.pathname.endsWith("/aweme/v1/web/aweme/post/") ||
          url.searchParams.get("sec_user_id") !== secUid || response.status() !== 200) return;
      const body = await response.json();
      if (body.status_code === 0 && Array.isArray(body.aweme_list) && body.aweme_list.length) {
        found = body.aweme_list.slice(0, 100);
        wake();
      }
    } catch { /* Other page resources are not post data. */ }
  });
  await page.goto(`https://www.douyin.com/user/${secUid}`, {
    waitUntil: "domcontentloaded", timeout: 30_000,
  });
  await Promise.race([ready, new Promise(resolve => setTimeout(resolve, 20_000))]);
  if (!found) throw new Error("no browser post response");
  process.stdout.write(JSON.stringify(found));
} catch {
  // Chrome and Douyin errors can contain the URL or cookie. Do not forward them.
  process.stderr.write("browser post retrieval unavailable\n");
  process.exitCode = 1;
} finally {
  if (browser) await browser.close();
}
