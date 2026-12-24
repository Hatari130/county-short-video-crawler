// TaskSpace 请求桥：在 ego 的 agent space 里代发带 a_bogus 签名的抖音请求。
// 由 tools/ts_bridge.py 启动，监听 127.0.0.1:9333，Python 侧用 HTTP POST 调用。
//
// 为什么需要它：ego 禁止读 cookie（Network.getAllCookies → "Reading cookies is not allowed"），
// 所以请求必须从页面内发（page.fetch 自动带 cookie），签名也必须在页面里算。
// 好处：采集跑在 agent space 里，用户自己的标签页不受影响。
import http from "node:http";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
let spaceCfg = {};
try {
  spaceCfg = JSON.parse(await fs.readFile(path.join(__dirname, "ts_space.json"), "utf8"));
} catch {}

const SIGN_JS = process.env.TS_SIGN_JS ||
  "D:/Tools/MediaCrawler/libs/douyin.js";
const POOL = Array.isArray(spaceCfg.pool) && spaceCfg.pool.length > 0 ? spaceCfg.pool : null;
const ACTIVE_IDX = POOL ? (Number(spaceCfg.activeIndex || 0) % POOL.length) : 0;
const ACTIVE_ACC = POOL ? POOL[ACTIVE_IDX] : null;
const ACCOUNT_NAME = (ACTIVE_ACC && ACTIVE_ACC.name) || spaceCfg.name || "";
const SPACE = (ACTIVE_ACC && ACTIVE_ACC.space !== undefined)
  ? ACTIVE_ACC.space
  : (spaceCfg.space !== undefined ? spaceCfg.space : (process.env.TS_SPACE || "douyin-crawler"));
const PROFILE_ID = (ACTIVE_ACC && ACTIVE_ACC.profileId) || spaceCfg.profileId || process.env.TS_PROFILE_ID || "";
const PORT = Number(spaceCfg.port || process.env.TS_PORT || 9333);

const signSrc = await fs.readFile(SIGN_JS, "utf8");
let task;
async function openOrClaim(sp) {
  try {
    return await useTaskSpace(sp);
  } catch (e1) {
    const m1 = String(e1 && e1.message ? e1.message : e1);
    if (/takeOverTaskSpace|delegated/i.test(m1)) {
      return await takeOverTaskSpace(sp);
    }
    if (/claimTaskSpace|belongs to the user|ended/i.test(m1)) {
      try {
        return await claimTaskSpace(sp);
      } catch (e1b) {
        if (/takeOverTaskSpace|delegated/i.test(String(e1b && e1b.message ? e1b.message : e1b))) {
          return await takeOverTaskSpace(sp);
        }
        throw e1b;
      }
    }
    try {
      return PROFILE_ID
        ? await createTaskSpace(sp, { profileId: PROFILE_ID })
        : await createTaskSpace(sp);
    } catch (e2) {
      const m2 = String(e2 && e2.message ? e2.message : e2);
      if (/takeOverTaskSpace|delegated/i.test(m2)) {
        return await takeOverTaskSpace(sp);
      }
      if (/NAME_IN_USE|claimTaskSpace|belongs to the user/i.test(m2)) {
        return await claimTaskSpace(sp);
      }
      throw e2;
    }
  }
}
task = await openOrClaim(SPACE);
const page = (await task.pages())[0];
// 落脚页必须是不跑抖音 SPA 的地址：首页会自动跳到 /jingxuan，跳转未完成时
// Runtime.evaluate 一律超时（EGO_PAGE_UNEVALUABLE）。同源的接口地址不跳转，cookie 照样带。
const LANDING = "https://www.douyin.com/aweme/v1/web/im/user/info/?device_platform=webapp";
await page.goto(LANDING, { waitUntil: "domcontentloaded", timeout: 60000 });
const ua = await page.evaluate(() => navigator.userAgent);

const send = (res, code, obj) => {
  res.writeHead(code, { "Content-Type": "application/json; charset=utf-8" });
  res.end(JSON.stringify(obj));
};

// 抖音页面会自己跳转（www.douyin.com → /jingxuan），跳转未完成时 Runtime.evaluate 会超时。
// 这种错误是暂时的，等一下重试就行；连续失败才重新 goto 一次兜底。
async function evaluate(fn, arg) {
  let last;
  for (let i = 0; i < 4; i++) {
    try {
      // ego 的 page.evaluate 第二参必须是可 JSON 序列化的值，undefined 会直接报错
      return await (arg === undefined ? page.evaluate(fn) : page.evaluate(fn, arg));
    } catch (e) {
      last = e;
      const msg = String(e && e.message ? e.message : e);
      if (!/did not answer Runtime\.evaluate|navigation had started|Execution context was destroyed|Cannot find context/i.test(msg)) throw e;
      await new Promise((r) => setTimeout(r, 1200 + 800 * i));
      if (i === 3) {
        try { await page.goto(LANDING, { waitUntil: "domcontentloaded", timeout: 60000 }); } catch {}
      }
    }
  }
  throw last;
}

// 页面可见的 cookie（非 HttpOnly 部分）。detail 接口的 Argus 校验要 uifid / s_v_web_id，
// ego 又禁止走 CDP 读 cookie，只能从页面里取。
async function readCookie() {
  const raw = await evaluate(() => document.cookie);
  const out = {};
  for (const part of String(raw || "").split(";")) {
    const i = part.indexOf("=");
    if (i > 0) out[part.slice(0, i).trim()] = part.slice(i + 1).trim();
  }
  return out;
}

const server = http.createServer(async (req, res) => {
  if (req.url === "/health") return send(res, 200, { ok: true, space: task.spaceId, profileId: PROFILE_ID, account: ACCOUNT_NAME, page: page.label, ua });
  if (req.url === "/state") {
    try {
      const st = await evaluate(() => ({
        ua: navigator.userAgent,
        msToken: localStorage.getItem("xmst") || "",
        hasUserLogin: localStorage.getItem("HasUserLogin") || "",
      }));
      return send(res, 200, { ...st, space: task.spaceId, profileId: PROFILE_ID, account: ACCOUNT_NAME });
    } catch (e) {
      return send(res, 500, { error: String(e) });
    }
  }
  if (req.url === "/cookie") {
    try {
      const c = await readCookie();
      // 只回名字和少量需要的值，不整包外泄
      return send(res, 200, {
        names: Object.keys(c),
        uifid: c.UIFID || c.UIFID_TEMP || "",
        s_v_web_id: c.s_v_web_id || "",
        HasUserLogin: c.HasUserLogin || "",
      });
    } catch (e) {
      return send(res, 500, { error: String(e) });
    }
  }
  // 搜索专用：2026-12-06 起抖音搜索接口的 a_bogus 算法更新，本地 reimplementation 签名
  // 一律被判 verify_check。改为让页面自己发请求（前端 SDK 签名必然正确），
  // 我们从 CDP 抓 Network 响应体。滚轮事件负责触发无限滚动分页。
  if (req.url === "/spa-search") {
    let raw = "";
    for await (const c of req) raw += c;
    let job = {};
    try { job = JSON.parse(raw); } catch {}
    const kw = String(job.keyword || "").trim();
    const rounds = Math.max(1, Number(job.rounds || 12));
    const maxItems = Math.max(10, Number(job.max || 50));
    const sortMode = String(job.sort || "general"); // general | latest | both
    const latestMax = Math.max(0, Number(job.latestMax || (sortMode === "both" ? 80 : maxItems)));
    const latestRounds = Math.max(1, Number(job.latestRounds || 16));
    if (!kw) return send(res, 400, { error: "missing keyword" });
    try {
      await page.cdp("Network.enable", {});

      const reqOrder = [];
      const reqMeta = new Map(); // requestId -> sortTag
      const collect = async (tag) => {
        const evs = await page.events();
        let added = 0;
        for (const e of evs) {
          if (e.method === "Network.requestWillBeSent" &&
              /\/aweme\/v1\/web\/general\/search\//.test(e.params?.request?.url || "")) {
            const rid = e.params.requestId;
            if (!reqMeta.has(rid)) {
              reqMeta.set(rid, tag);
              reqOrder.push(rid);
              added++;
            }
          }
        }
        return added;
      };

      const sleepRand = (minMs, maxMs) =>
        new Promise((ok) => setTimeout(ok, minMs + Math.floor(Math.random() * (maxMs - minMs))));

      const scrollLoop = async (tag, targetMax, maxRounds) => {
        try {
          const vp = await evaluate(() => ({ w: window.innerWidth || 1200, h: window.innerHeight || 800 }));
          await page.mouse.move(Math.round(vp.w * 0.45), Math.round(vp.h * 0.55));
        } catch {}
        let stagnant = 0;
        let tagReqs = [...reqMeta.values()].filter((v) => v === tag).length;
        const targetReqs = Math.ceil(targetMax / 8) + 2;
        for (let i = 0; i < maxRounds; i++) {
          const delta = 1800 + Math.floor(Math.random() * 600);
          try { await page.mouse.wheel(0, delta); } catch {}
          await sleepRand(3000, 4600);
          const added = await collect(tag);
          tagReqs += added;
          if (tagReqs >= targetReqs) break;
          if (added === 0) {
            stagnant++;
            // 窄窗或内部滚动容器场景下，用 DOM scrollBy 兜底触发懒加载
            try {
              await evaluate((dy) => {
                window.scrollBy(0, dy);
                for (const el of document.querySelectorAll("div, main, section")) {
                  if (el.scrollHeight > el.clientHeight + 200) el.scrollTop += dy;
                }
              }, delta);
            } catch {}
            await sleepRand(2600, 3600);
            const extra = await collect(tag);
            tagReqs += extra;
            if (extra > 0) {
              stagnant = 0;
            } else if (stagnant >= 4 && i >= 3) {
              break;
            }
          } else {
            stagnant = 0;
          }
        }
        return tagReqs;
      };

      const switchToLatest = async () => {
        // 1) 把页面和内部可滚动容器全部滚回顶部
        try {
          await evaluate(() => {
            window.scrollTo(0, 0);
            for (const el of document.querySelectorAll("div, main, section")) {
              if (el.scrollTop > 0) el.scrollTop = 0;
            }
          });
        } catch {}
        await sleepRand(1800, 2800);

        const findEl = async (targets) => {
          return await evaluate((arr) => {
            const nodes = [...document.querySelectorAll("span, div, button, li, a, p")];
            for (const t of arr) {
              const cands = nodes.filter((el) => {
                const r = el.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0 || r.top < 0 || r.top > window.innerHeight) return false;
                const txt = (el.innerText || el.textContent || "").replace(/\s+/g, "").trim();
                return txt === t && el.children.length <= 3;
              });
              // 选最内层（面积最小）的匹配元素
              if (cands.length) {
                cands.sort((a, b) => {
                  const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
                  return (ra.width * ra.height) - (rb.width * rb.height);
                });
                const r = cands[0].getBoundingClientRect();
                return { found: true, text: t, x: r.left + r.width / 2, y: r.top + r.height / 2 };
              }
            }
            // 调试信息：返回顶部区域 (y < 260) 的短按钮文本
            const topTexts = [];
            for (const el of nodes) {
              const r = el.getBoundingClientRect();
              if (r.width > 0 && r.height > 0 && r.top >= 0 && r.top < 260 && el.children.length <= 1) {
                const txt = (el.innerText || el.textContent || "").replace(/\s+/g, "").trim();
                if (txt && txt.length <= 12 && !topTexts.includes(txt)) topTexts.push(txt);
              }
            }
            return { found: false, topTexts: topTexts.slice(0, 30) };
          }, targets);
        };

        const clickAt = async (pos) => {
          await page.mouse.move(pos.x, pos.y);
          await sleepRand(250, 450);
          await page.mouse.click(pos.x, pos.y);
        };

        // 如果顶部有“视频”Tab 且“筛选”不在当前视图，可先尝试找“筛选”或“最新发布”
        let target = await findEl(["最新发布"]);
        let debug = { step: "direct", info: target };
        if (!target.found) {
          const flt = await findEl(["筛选"]);
          debug = { step: "filter", info: flt };
          if (flt.found) {
            // 抖音“筛选”支持 hover 展开也支持点击展开：先 move 悬浮，等出现“最新发布”再点
            await page.mouse.move(flt.x, flt.y);
            await sleepRand(900, 1400);
            target = await findEl(["最新发布"]);
            if (!target.found) {
              await page.mouse.click(flt.x, flt.y);
              await sleepRand(900, 1400);
              target = await findEl(["最新发布"]);
            }
            debug = { step: "after_filter", flt, target };
          }
        }
        if (target && target.found) {
          await clickAt(target);
          await sleepRand(3500, 5000);
          return { ok: true, debug };
        }
        return { ok: false, debug };
      };

      // 走首页搜索框做客户端跳转，不要直接 goto /search/<kw>：
      // 该路由的 SSR 在 2026-12-06 起稳定返回 502（kngx/1.10.2），
      // 而客户端跳转进 /jingxuan/search/... 不经过 SSR，搜索接口照常可用。
      // 实测约有 1/3 概率输入没被接收（弹窗抢焦点、首页还没渲染完），必须校验后重试。
      const SEL = 'input[data-e2e="searchbar-input"]';
      for (let attempt = 1; attempt <= 3 && reqOrder.length === 0; attempt++) {
        await page.goto("https://www.douyin.com/", { waitUntil: "domcontentloaded", timeout: 60000 });
        await new Promise((ok) => setTimeout(ok, 4500));
        await page.events(); // 清掉首页自己的请求
        try { await page.keyboard.press("Escape"); } catch {}
        try {
          await page.click(SEL, { label: "点搜索框" });
          await page.keyboard.press("Control+a");
          await page.keyboard.type(kw, { delay: 145 });
          await page.keyboard.press("Enter");
        } catch (e) { /* 输入框还没出来就下一轮 */ }
        await new Promise((ok) => setTimeout(ok, 7000));
        await collect("general");
        if (reqOrder.length === 0) { // 有些情况下回车被吞，再补一次
          try { await page.keyboard.press("Enter"); } catch {}
          await new Promise((ok) => setTimeout(ok, 5000));
          await collect("general");
        }
      }
      if (reqOrder.length === 0) {
        try { await page.goto(LANDING, { waitUntil: "domcontentloaded", timeout: 45000 }); } catch {}
        return send(res, 200, { items: [], requests: 0, verifyHits: 0, navFailed: true, keyword: kw });
      }

      let generalReqs = reqOrder.length;
      let latestReqs = 0;
      let latestClicked = false;
      let latestDebug = null;

      if (sortMode === "general" || sortMode === "both") {
        generalReqs = await scrollLoop("general", maxItems, rounds);
      }
      if (sortMode === "latest" || sortMode === "both") {
        const sw = await switchToLatest();
        latestClicked = !!(sw && sw.ok);
        latestDebug = sw ? sw.debug : null;
        const initLatest = await collect("latest");
        if (latestClicked || initLatest > 0) {
          latestReqs = await scrollLoop("latest", latestMax, latestRounds);
        }
      }

      const parseChunks = (txt) => {
        const out = [];
        try {
          out.push(JSON.parse(txt));
          return out;
        } catch {}
        // 抖音 /general/search/stream/ 响应带十六进制长度前缀的分块多段 JSON，如 "a49d\r\n{...}\r\n"
        const lines = txt.split(/\r?\n/);
        for (const ln of lines) {
          const s = ln.trim();
          if (s.startsWith("{") && s.endsWith("}")) {
            try { out.push(JSON.parse(s)); } catch {}
          }
        }
        return out;
      };

      const seen = new Set();
      const items = [];
      let verifyHits = 0;
      let generalCount = 0;
      let latestCount = 0;
      let rateLimitHits = 0;
      const diag = [];
      for (const id of reqOrder) {
        const tag = reqMeta.get(id) || "general";
        if (sortMode === "latest" && tag !== "latest") continue;
        try {
          const b = await page.cdp("Network.getResponseBody", { requestId: id });
          const txt = b.body || "";
          if (txt.includes('"verify_check"')) { verifyHits++; continue; }
          const objs = parseChunks(txt);
          if (!objs.length && diag.length < 2) {
            diag.push({ tag, err: "unparsed:" + txt.slice(0, 60) });
          }
          let reqRows = 0;
          for (const j of objs) {
            const msg = String(j.status_msg || "");
            if (j.status_code === 2484 || msg.includes("搜得太多") || msg.includes("频繁")) {
              rateLimitHits++;
            }
            const rows = j.data || [];
            reqRows += rows.length;
            for (const d of rows) {
              const a = d && d.aweme_info;
              if (!a || !a.aweme_id || seen.has(a.aweme_id)) continue;
              if (tag === "general" && generalCount >= maxItems) continue;
              if (tag === "latest" && latestCount >= latestMax) continue;
              seen.add(a.aweme_id);
              a._sort_mode = tag;
              items.push(a);
              if (tag === "general") generalCount++;
              else latestCount++;
            }
          }
          if (reqRows === 0 && objs.length && diag.length < 2) {
            const j0 = objs[0];
            diag.push({ tag, status: j0.status_code, nil: j0.search_nil_info?.search_nil_type || j0.search_nil_type || "", msg: (j0.status_msg || "").slice(0, 60) });
          }
        } catch (err) {
          if (diag.length < 2) diag.push({ tag, err: String(err).slice(0, 80) });
        }
      }
      try {
        await page.goto(LANDING, { waitUntil: "domcontentloaded", timeout: 45000 });
      } catch {}
      return send(res, 200, {
        items,
        requests: reqOrder.length,
        generalReqs,
        latestReqs,
        generalCount,
        latestCount,
        latestClicked,
        latestDebug,
        verifyHits,
        rateLimitHits,
        diag,
        keyword: kw,
      });
    } catch (e) {
      return send(res, 500, { error: String(e && e.message ? e.message : e) });
    }
  }
  if (req.method !== "POST") return send(res, 405, { error: "POST only" });

  let raw = "";
  for await (const c of req) raw += c;
  let job;
  try { job = JSON.parse(raw); } catch { return send(res, 400, { error: "bad json" }); }

  const { url, method = "GET", body, referer, headers: extraHeaders } = job;
  if (!url) return send(res, 400, { error: "missing url" });

  try {
    const u = new URL(url);
    // a_bogus 用不含 a_bogus 的原始查询串计算
    const qs = u.searchParams.toString();
    const aBogus = await evaluate(
      ([code, p, uaStr]) => {
        const fn = new Function(code + "; return sign_datail;")();
        return fn(p, uaStr);
      },
      [signSrc, qs, ua],
    );
    u.searchParams.set("a_bogus", aBogus);

    // 浏览器 fetch 的头值只接受 ISO-8859-1，中文 Referer（如 /search/南陵县）会让整个请求抛
    // "String contains non ISO-8859-1 code point"。百分号编码后语义不变，但全是 ASCII。
    const ascii = (v) => (typeof v === "string" ? encodeURI(v) : v);
    const fwd = {};
    if (extraHeaders && typeof extraHeaders === "object") {
      for (const [k, v] of Object.entries(extraHeaders)) fwd[k] = ascii(v);
    }
    const opts = {
      method,
      credentials: "include",
      headers: {
        Referer: ascii(referer || "https://www.douyin.com/"),
        // detail 接口的 Argus 网关要 x-tt-argus / uifid，MediaCrawler 侧原本靠 httpx 头带过去
        ...fwd,
      },
    };
    // ego 要求 body 必须是字符串；GET 不传 body，POST 才带
    if (typeof body === "string") {
      opts.body = body;
      opts.headers["Content-Type"] = "application/x-www-form-urlencoded";
    }
    // page.fetch 偶发返回空 body（status 200、content-length 0），是服务端限流的表现，
    // 退避后重试；每次重试签名要按新 query 重算（a_bogus 里含时间戳）。
    let r, text;
    for (let attempt = 0; attempt < 4; attempt++) {
      if (attempt) {
        await new Promise((ok) => setTimeout(ok, 900 * attempt));
        const qs2 = u.searchParams.toString();
        const ab2 = await evaluate(
          ([code, p, uaStr]) => {
            const fn = new Function(code + "; return sign_datail;")();
            return fn(p, uaStr);
          },
          [signSrc, qs2, ua],
        );
        u.searchParams.set("a_bogus", ab2);
      }
      r = await page.fetch(u.toString(), opts);
      text = typeof r.body === "string" ? r.body : JSON.stringify(r.body ?? "");
      // 搜索接口被风控时返回 status_code:0 / data:[] / search_nil_type:"verify_check"，
      // 长度约 3.9KB 且 HTTP 200，看起来像成功。实测：让页面真去访问一次搜索页，
      // 抖音前端自己会把验证走完，之后接口就恢复正常。只对 verify_check 做这一步。
      if (text.includes('"verify_check"')) {
        const kw = u.searchParams.get("keyword");
        if (kw) {
          try {
            await page.goto(`https://www.douyin.com/search/${encodeURIComponent(kw)}`,
              { waitUntil: "domcontentloaded", timeout: 45000 });
            await new Promise((ok) => setTimeout(ok, 6000));
            await page.goto(LANDING, { waitUntil: "domcontentloaded", timeout: 45000 });
          } catch (e) { /* 页面跳转失败就按原样返回，下一轮再试 */ }
        }
        continue;
      }
      if (text) break;
    }
    send(res, 200, {
      status: r.status,
      url: r.url,
      empty: !text,
      headers: r.headers || {},
      body: text,
    });
  } catch (e) {
    send(res, 500, { error: String(e && e.message ? e.message : e) });
  }
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`BRIDGE_READY port=${PORT} space=${task.spaceId} page=${page.label}`);
});
