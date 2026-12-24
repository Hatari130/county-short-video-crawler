// 快手 TaskSpace 请求桥：监听 127.0.0.1:9335（与抖音 9333 完全隔离）
// 功能：
//   GET  /health      健康检查
//   GET  /state       登录态与空间存活检查
//   POST /ks-search   在快手搜索页滚动拦截 /rest/v/search/feed 全量响应
//   POST /ks-comments 通过页面内 XHR（自动走快手 SDK 签名）拉取单条视频一级评论
import http from "node:http";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
let cfg = {};
try {
  cfg = JSON.parse(await fs.readFile(path.join(__dirname, "ks_space.json"), "utf8"));
} catch {}

const SPACE = cfg.space || "kuaishou-crawler";
const PROFILE_ID = cfg.profileId || "Profile 1";
const PORT = Number(cfg.port || 9335);

let task;
try {
  task = await useTaskSpace(SPACE);
} catch (e1) {
  const m1 = String(e1?.message || e1);
  if (/claimTaskSpace|belongs to the user|ended|delegated/i.test(m1)) {
    try {
      task = await claimTaskSpace(SPACE);
    } catch {
      task = await takeOverTaskSpace(SPACE);
    }
  } else {
    try {
      task = PROFILE_ID
        ? await createTaskSpace(SPACE, { profileId: PROFILE_ID })
        : await createTaskSpace(SPACE);
    } catch (e2) {
      const m2 = String(e2?.message || e2);
      if (/NAME_IN_USE|claimTaskSpace|belongs to the user|delegated/i.test(m2)) {
        try { task = await claimTaskSpace(SPACE); } catch { task = await takeOverTaskSpace(SPACE); }
      } else {
        throw e2;
      }
    }
  }
}

const page = (await task.pages())[0];
const LANDING = "https://www.kuaishou.com/?isHome=1";
await page.goto(LANDING, { waitUntil: "domcontentloaded", timeout: 60000 });
await new Promise((r) => setTimeout(r, 2500));
const ua = await page.evaluate(() => navigator.userAgent);

const send = (res, code, obj) => {
  res.writeHead(code, { "Content-Type": "application/json; charset=utf-8" });
  res.end(JSON.stringify(obj));
};

const sleepRand = (minMs, maxMs) =>
  new Promise((ok) => setTimeout(ok, minMs + Math.floor(Math.random() * (maxMs - minMs))));

async function safeEval(fn, arg) {
  let last;
  for (let i = 0; i < 4; i++) {
    try {
      return await (arg === undefined ? page.evaluate(fn) : page.evaluate(fn, arg));
    } catch (e) {
      last = e;
      const msg = String(e?.message || e);
      if (!/did not answer Runtime\.evaluate|navigation had started|Execution context was destroyed|Cannot find context/i.test(msg)) {
        throw e;
      }
      await sleepRand(1000, 1800);
    }
  }
  throw last;
}

const server = http.createServer(async (req, res) => {
  if (req.url === "/health") {
    return send(res, 200, { ok: true, space: task.spaceId, page: page.label, ua });
  }

  if (req.url === "/state") {
    try {
      const st = await safeEval(() => {
        const names = document.cookie.split(";").map((s) => s.trim().split("=")[0]).filter(Boolean);
        return {
          url: location.href,
          ua: navigator.userAgent,
          loggedIn: names.includes("userId") || names.includes("kuaishou.server.webday7_ph") || names.includes("kuaishou.server.web_st"),
          cookieCount: names.length,
        };
      });
      return send(res, 200, st);
    } catch (e) {
      return send(res, 500, { error: String(e) });
    }
  }

  if (req.url === "/ks-search") {
    let raw = "";
    for await (const c of req) raw += c;
    let job = {};
    try { job = JSON.parse(raw); } catch {}
    const kw = String(job.keyword || "").trim();
    const maxItems = Math.max(15, Number(job.max || 100));
    const maxRounds = Math.max(2, Number(job.rounds || 10));
    if (!kw) return send(res, 400, { error: "missing keyword" });

    try {
      await page.cdp("Network.enable", {});
      // 清空旧事件缓冲
      await page.events();

      const reqIds = [];
      const seenReq = new Set();
      const collect = async () => {
        const evs = await page.events();
        let added = 0;
        for (const e of evs) {
          if (e.method === "Network.requestWillBeSent") {
            const u = e.params?.request?.url || "";
            if (u.includes("/rest/v/search/feed")) {
              const rid = e.params.requestId;
              if (!seenReq.has(rid)) {
                seenReq.add(rid);
                reqIds.push(rid);
                added++;
              }
            }
          }
        }
        return added;
      };

      const targetUrl = `https://www.kuaishou.com/search/${encodeURIComponent(kw)}`;
      let navFailed = false;
      try {
        await page.goto(targetUrl, { waitUntil: "domcontentloaded", timeout: 45000 });
      } catch {
        navFailed = true;
      }
      await sleepRand(3200, 4500);
      await collect();

      // 把鼠标放到搜索列表区域，滚轮 + 内部滚动容器双保险翻页
      try {
        const vp = await safeEval(() => ({ w: window.innerWidth || 1200, h: window.innerHeight || 800 }));
        await page.mouse.move(Math.round(vp.w * 0.52), Math.round(vp.h * 0.55));
      } catch {}

      const targetReqs = Math.ceil(maxItems / 16) + 1;
      let stagnant = 0;
      for (let i = 0; i < maxRounds; i++) {
        if (reqIds.length >= targetReqs) break;
        const dy = 1400 + Math.floor(Math.random() * 500);
        try { await page.mouse.wheel(0, dy); } catch {}
        try {
          await safeEval((delta) => {
            window.scrollBy(0, delta);
            const box = document.querySelector(".wb-content");
            if (box) box.scrollTop += delta;
          }, dy);
        } catch {}
        await sleepRand(2200, 3400);
        const added = await collect();
        if (added === 0) {
          stagnant++;
          if (stagnant >= 3) break;
        } else {
          stagnant = 0;
        }
      }

      const feeds = [];
      const seenPhoto = new Set();
      let verifyHits = 0;
      let noMore = false;
      const diag = [];

      for (const rid of reqIds) {
        try {
          const bodyRes = await page.cdp("Network.getResponseBody", { requestId: rid });
          const txt = bodyRes.base64Encoded
            ? Buffer.from(bodyRes.body, "base64").toString("utf8")
            : String(bodyRes.body || "");
          const j = JSON.parse(txt);
          if (j.result !== 1) {
            verifyHits++;
            diag.push({ result: j.result, msg: j.error_msg || "" });
            continue;
          }
          if (j.pcursor === "no_more" || j.pcursor === null) noMore = true;
          for (const f of (j.feeds || [])) {
            const pid = String(f?.photo?.id || "");
            if (!pid || seenPhoto.has(pid)) continue;
            seenPhoto.add(pid);
            feeds.push(f);
            if (feeds.length >= maxItems) break;
          }
        } catch (e) {
          diag.push({ err: String(e?.message || e).slice(0, 120) });
        }
        if (feeds.length >= maxItems) break;
      }

      return send(res, 200, {
        keyword: kw,
        requests: reqIds.length,
        count: feeds.length,
        noMore,
        verifyHits,
        navFailed,
        diag: diag.slice(0, 5),
        feeds,
      });
    } catch (e) {
      return send(res, 500, { error: String(e) });
    }
  }

  if (req.url === "/ks-comments") {
    let raw = "";
    for await (const c of req) raw += c;
    let job = {};
    try { job = JSON.parse(raw); } catch {}
    const photoId = String(job.photoId || "").trim();
    const maxCount = Math.max(1, Number(job.max || 100));
    if (!photoId) return send(res, 400, { error: "missing photoId" });

    try {
      // 确保页面在 www.kuaishou.com 域下且 kws XHR 签名拦截器已就绪
      const curUrl = await page.url();
      if (!String(curUrl).startsWith("https://www.kuaishou.com/")) {
        await page.goto(LANDING, { waitUntil: "domcontentloaded", timeout: 45000 });
        await sleepRand(2000, 3000);
      }

      const all = [];
      const seen = new Set();
      let pcursor = "";
      let totalDeclared = 0;
      let pages = 0;
      let verifyHit = false;

      for (let p = 0; p < 12; p++) {
        const resp = await safeEval(({ pid, cur }) => {
          return new Promise((resolve) => {
            const xhr = new XMLHttpRequest();
            xhr.open("POST", "/rest/v/photo/comment/list", true);
            xhr.setRequestHeader("Content-Type", "application/json");
            xhr.withCredentials = true;
            xhr.onreadystatechange = () => {
              if (xhr.readyState === 4) {
                resolve({ status: xhr.status, text: xhr.responseText || "" });
              }
            };
            xhr.onerror = () => resolve({ status: 0, text: "" });
            xhr.send(JSON.stringify({ photoId: pid, pcursor: cur }));
          });
        }, { pid: photoId, cur: pcursor });

        pages++;
        let j = null;
        try { j = JSON.parse(resp.text); } catch {}
        if (!j || j.result !== 1) {
          if (j && j.result !== 1) verifyHit = true;
          break;
        }
        if (j.commentCountV2) totalDeclared = Number(j.commentCountV2) || totalDeclared;
        const rows = j.rootCommentsV2 || [];
        let added = 0;
        for (const r of rows) {
          const cid = String(r.comment_id || "");
          if (!cid || seen.has(cid)) continue;
          seen.add(cid);
          all.push(r);
          added++;
          if (all.length >= maxCount) break;
        }
        const nextCur = j.pcursorV2;
        if (!nextCur || nextCur === "no_more" || added === 0 || all.length >= maxCount) break;
        pcursor = String(nextCur);
        await sleepRand(1100, 1900);
      }

      return send(res, 200, {
        photoId,
        declared: totalDeclared,
        count: all.length,
        pages,
        verifyHit,
        comments: all,
      });
    } catch (e) {
      return send(res, 500, { error: String(e) });
    }
  }

  send(res, 404, { error: "not found" });
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`ks_bridge listening on 127.0.0.1:${PORT} (space=${SPACE}, profile=${PROFILE_ID})`);
});
// 保持进程常驻
await new Promise(() => {});
