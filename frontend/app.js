// 问号岛前端使用原生 JavaScript。

const app = document.getElementById("app");
const state = { me: null, children: [], childId: null, curriculum: null, quota: null, quotaError: false };

let view = 0;

// ---------- 工具 ----------

const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function toast(message, isError = false) {
  const box = document.getElementById("toast");
  box.textContent = message;
  box.className = isError ? "show error" : "show";
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (box.className = ""), isError ? 5000 : 2500);
}

function detailOf(data) {
  if (!data) return "";
  if (typeof data.detail === "string") return data.detail;
  if (Array.isArray(data.detail)) return data.detail.map((d) => d.msg).join("；");
  return "";
}

const isChild = () => state.me.user.role === "child";
const isManager = () => ["parent", "institution"].includes(state.me.user.role);
const canIssue = () => isManager() && state.me.user.can_issue === true;
const studentWord = () => state.me.user.role === "institution" ? "学员" : "孩子";
const parentTitle = () => state.me.user.role === "institution" ? "学员报告" : "家长中心";
const roleName = () => ({ parent: "家长", institution: "机构", child: "孩子" })[state.me.user.role];

const retryKeys = new Map();

function resetSession(notify, keepRoute = false) {
  retryKeys.clear();
  ++view;
  ++quotaRequest;
  state.me = state.quota = state.curriculum = state.childId = null;
  state.children = [];
  app.replaceChildren();
  document.getElementById("toast").textContent = "";
  if (notify) {
    try {
      localStorage.setItem("wenhaodao.session", requestKey());
    } catch { /* 浏览器限制本地存储时仍须退出 */ }
  }
  if (!keepRoute) history.replaceState(null, "", "/");
  location.reload();
}

function requestKey() {
  return crypto.randomUUID?.() || Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, "0")).join("");
}

async function api(path, { method = "GET", body, form } = {}) {
  const page = view;
  const sessionChange = ["/auth/register", "/auth/login", "/auth/logout"].includes(path);
  const learningAction = ["POST", "PUT"].includes(method) && /^\/(children|exercises|ask|mistakes)\//.test(path);
  const options = { method, credentials: "same-origin", headers: {} };
  if (state.me) options.headers["X-Account-Id"] = String(state.me.user.id);
  let signature;
  if (learningAction && !path.endsWith("/login")) {
    const fields = form ? Array.from(form, ([key, value]) =>
      [key, value instanceof File ? [value.name, value.size, value.lastModified] : value]) : body;
    signature = JSON.stringify([method, path, fields]);
    if (!retryKeys.has(signature)) retryKeys.set(signature, requestKey());
    options.headers["Idempotency-Key"] = retryKeys.get(signature);
  }
  if (form) options.body = form;
  else if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(`/api${path}`, options);
  } catch {
    throw new Error("连不上服务器，请检查网络");
  }
  const data = await response.json().catch(() => null);
  const pending = response.status === 409 && response.headers.has("Retry-After");
  if (signature && data && response.status < 500 && !pending) retryKeys.delete(signature);
  if (signature && !data) throw new Error("未收到完整结果，请重试或查看学习记录。");
  if (sessionChange && response.ok) {
    resetSession(true);
    return;
  }
  if (response.status === 401 && (!sessionChange || state.me)) {
    if (state.me) resetSession(false);
    if (path === "/auth/me") return null;
    throw new Error("请重新登录");
  }
  if (learningAction || (path === "/quota/redeem" && view !== page)) refreshQuota();
  if (page !== view && path !== "/quota") throw new DOMException("页面已切换", "AbortError");
  if (!response.ok) {
    if (response.status === 402) throw new Error("学习次数已用完，点击「兑换邀请码」补充次数。历史记录仍可查看。");
    throw new Error(detailOf(data) || `请求失败（${response.status}）`);
  }
  return data;
}

// 发码和新题的结果只在本次操作后展示，避免在等待时误切页面。
let generatingAt = null;
function warnOnLeave(event) {
  event.preventDefault();
  event.returnValue = true;
}

async function generateResult(path, body) {
  if (generatingAt !== null) throw new Error("请等待本次生成完成。");
  generatingAt = location.hash;
  app.inert = true;
  window.addEventListener("beforeunload", warnOnLeave);
  try {
    return await api(path, { method: "POST", body });
  } finally {
    window.removeEventListener("beforeunload", warnOnLeave);
    generatingAt = null;
    app.inert = false;
  }
}

async function busy(button, task, label = "处理中……") {
  if (button?.disabled) return;
  const old = button ? button.textContent : "";
  if (button) {
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    button.textContent = label;
  }
  try {
    return await task();
  } catch (error) {
    if (error.name !== "AbortError") toast(error.message, true);
    return undefined;
  } finally {
    if (button && button.isConnected) {
      button.disabled = false;
      button.textContent = old;
      button.removeAttribute("aria-busy");
      if (state.me) updateQuota();
    }
  }
}

const child = () => state.children.find((c) => c.id === state.childId) || null;
const subjectName = (id) => state.curriculum?.subjects.find((s) => s.id === id)?.name || id;
const gradeName = (g) => state.curriculum?.grades.find((x) => x.grade === g)?.name || `${g}年级`;
const pct = (v) => `${Math.round((v || 0) * 100)}%`;

function subjectsFor(grade) {
  const all = state.curriculum?.subjects || [];
  return all.filter((s) => s.grades.includes(grade));
}

function on(selector, event, handler, root = app) {
  root.querySelectorAll(selector).forEach((el) => el.addEventListener(event, (e) => handler(e, el)));
}

function stepsHtml(steps) {
  return steps?.length ? `<ol>${steps.map((s) => `<li>${esc(s)}</li>`).join("")}</ol>` : "";
}

// ---------- 顶栏与项目切换 ----------

const iconPaths = {
  arrow:"M4 12h16m-7-7 7 7-7 7",
  back:"M20 12H4m7-7-7 7 7 7",
  down:"m6 9 6 6 6-6",
  home:"M3 10 12 3l9 7v10H3zM10 20v-7h4v7",
  play:"m8 5 11 7-11 7z",
  settings:"M3 7h6m4 0h8M3 17h10m4 0h4M9 7a2 2 0 1 1 4 0 2 2 0 1 1-4 0zm4 10a2 2 0 1 1 4 0 2 2 0 1 1-4 0z",
  chat:"M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-9l-6 4v-4H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2zm3 5h10m-10 4h5",
  draw:"M4 16 16 4q2-2 4 0t0 4L8 20l-5 1 1-5ZM14 6l4 4M4 16l4 4",
  book:"M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14",
  sparkle:"M9 5q0 7 7 8-6 1-7 8-1-7-7-8 6-1 7-8ZM18 2v7m-3-3h6M19 15v5m-2.5-2.5h5",
  user:"M8 8a4 4 0 1 0 8 0 4 4 0 1 0-8 0ZM4 21a8 7 0 0 1 16 0",
  map:"M3 5l6-2 6 3 6-2v15l-6 2-6-3-6 2zM9 3v15M15 6v15",
  quiz:"M5 3h14v18H5zM9 8h6m-6 4h3m-3 4h5",
  gift:"M3 8h18v4H3zM5 12v9h14v-9M12 8v13M12 8C3 8 5 0 9 3c2 1 3 5 3 5Zm0 0c9 0 7-8 3-5-2 1-3 5-3 5Z",
};
const icon = key => `<svg class="wi" aria-hidden="true" viewBox="0 0 24 24"><path d="${iconPaths[key]}"/></svg>`;
const mark = `<svg aria-hidden="true" class="brandicon" viewBox="0 0 50 51"><path d="M5 29C1 12 12 3 25 3c14 0 24 10 21 24-2 12-11 16-20 16l-10 5 1-7Q8 38 5 29" fill="currentColor"/><path d="M17 19c1-9 17-10 17 0 0 6-8 5-8 10" fill="none" stroke="var(--cut)" stroke-width="5.7" stroke-linecap="round"/><circle cx="26" cy="35.5" r="2.9" fill="var(--cut)"/></svg>`;
const avatar = `<svg class="face" aria-hidden="true" viewBox="0 0 42 42"><circle cx="21" cy="21" r="21" fill="#ffce68"/><path d="M6 27q-3-15 6-14 2-10 8-6 10-5 11 5 7-2 6 15z" fill="#44342e"/><path d="M11 23Q16 22 20 15q7 6 12 6 7 16-11 16Q6 37 11 23Z" fill="#fff0d0"/><path d="M16 24v2m10-2v2m-7 4q2 2 4 0" fill="none" stroke="#412a24" stroke-width="2.4" stroke-linecap="round"/><path d="M13 28h1m14 0h1" stroke="#ff997f" stroke-width="3" stroke-linecap="round"/></svg>`;
const logo = `<span class="brand">${mark}问号岛</span>`;

function balanceLabel() {
  const q = state.quota;
  return q ? `${q.daily_remaining + q.balance} 次` : state.quotaError ? "查看次数" : "查询中…";
}

function accountMenu() {
  const name = esc(state.me.user.name);
  return `<details class="account">
    <summary aria-label="${roleName()} · ${name}，账号菜单">${avatar}<span>${name}<small>${roleName()}</small></span>${icon("down")}</summary>
    <div class="account-menu">
      <strong>${roleName()} · ${name}</strong>
      <a href="#/">切换项目</a>
      <a href="#/quota">学习次数与邀请码</a>
      ${isManager() ? '<a href="#/settings">档案与设置</a>' : ""}
      ${canIssue() ? '<a href="#/codes">发码管理</a>' : ""}
      <button type="button" id="logout">退出登录</button>
    </div>
  </details>`;
}

function meter() {
  return `<a class="meter" href="#/quota" aria-label="学习次数与邀请码，${balanceLabel()}">
    ${icon("sparkle")}<span>AI 辅导</span><b>${balanceLabel()}</b></a>`;
}

function header() {
  const page = location.hash.split("/")[1];
  return `<header class="topbar">
    <a href="#/" aria-label="问号岛首页">${logo}</a>
    ${page ? '<a class="switch" href="#/">切换项目</a>' : ""}
    <div class="account-tools">
      ${page === "codes" || page === "quota" ? "" : meter()}${accountMenu()}
    </div>
  </header>`;
}

function deskNav() {
  const nav = [
    ["today", "我的书桌", "home"], ["map", "知识地图", "map"], ["ask", "问老师", "chat"], ["mistakes", "错题本", "quiz"],
    ...(isManager() ? [["parent", parentTitle(), "user"], ["settings", "设置", "settings"]] : []),
  ];
  const page = !child() ? "settings" : location.hash.split("/")[1];
  return `<aside class="rail">
    <a class="rail-brand" href="#/" aria-label="问号岛首页">${logo}</a>
    <nav class="links" aria-label="AI 学习辅导">${nav.map(([key, title, pic]) =>
      `<a href="#/${key}" ${page === key ? 'class="active" aria-current="page"' : ""}>${icon(pic)}${title}</a>`).join("")}</nav>
    <div class="rail-extra">
      <a href="#/creation">${icon("draw")}AI 创作课</a>
      <a href="#/quota">${icon("gift")}兑换邀请码</a>
      ${canIssue() ? `<a href="#/codes">${icon("book")}发码管理</a>` : ""}
    </div>
    <a href="#/" class="rail-back">${icon("back")}切换项目</a>
  </aside>`;
}

function deskHeader() {
  const options = state.children.map((c) =>
    `<option value="${esc(c.id)}" ${c.id === state.childId ? "selected" : ""}>${esc(c.name)} · ${esc(c.grade_name)}</option>`).join("");
  const picker = options && isManager() ? `<label class="child-picker">${studentWord()}<select id="child-select">${options}</select></label>` : "";
  return `<header class="desk-header">
    <a class="mobile-brand" href="#/" aria-label="切换项目">${logo}</a>
    <span class="desk-label">${icon("book")} AI 学习辅导</span>
    ${picker}
    <div class="account-tools">${meter()}${accountMenu()}</div>
  </header>`;
}

document.addEventListener("click", (event) => {
  const menu = app.querySelector(".account[open]");
  if (menu && (!menu.contains(event.target) || event.target.closest("a"))) menu.open = false;
});
document.addEventListener("keydown", (event) => {
  const menu = app.querySelector(".account[open]");
  if (menu && event.key === "Escape") {
    menu.open = false;
    menu.querySelector("summary").focus();
  }
});

function bindHeader() {
  on("#logout", "click", (_event, button) => busy(button, () => api("/auth/logout", { method: "POST" })));
  on("#child-select", "change", (_event, select) => {
    chooseChild(Number(select.value));
    if (/^#\/(ask|practice)\//.test(location.hash)) location.hash = "#/today";
    else render();
  });
}

function deskWelcome(name) {
  return `<div class="desk-welcome"><div><p>你好，${esc(name)}</p>
    <h1>把问题想明白，<br>把想法<em>做出来</em>。</h1></div>
    <img src="/reading.svg" alt="" width="380" height="230">
  </div>`;
}

function shell(content) {
  const offline = state.me.model_mode === "mock";
  app.innerHTML = `<div class="desk-layout">
    ${deskHeader()}${deskNav()}
    <main class="desk-body">
      ${!child() ? deskWelcome(state.me.user.name) : ""}
      <div class="desk-notice">
        <span>${offline ? `离线体验仅支持简单算式。${isManager() ? '<a href="#/settings">配置大模型</a>' : ""}` : ""}</span>
        <a href="#/quota">${billingNote}</a>
      </div>
      <p class="empty-quota" id="empty-quota" hidden>学习次数已用完，仍可查看历史记录。<a href="#/quota">兑换邀请码</a></p>
      ${content}
    </main>
  </div>`;
  bindHeader();
  updateQuota();
}

function chooseChild(id) {
  state.childId = id;
  mapState.subject = mapState.grade = null;
  mistakeTab = "active";
  if (isManager()) {
    try {
      sessionStorage.setItem(`wenhaodao.child.${state.me.user.id}`, String(id));
    } catch { /* 受限浏览器只在当前页面记住选择 */ }
  }
}

async function loadLearning() {
  if (state.curriculum) return;
  const [curriculum, children] = await Promise.all([api("/curriculum"), api("/children")]);
  state.curriculum = curriculum;
  state.children = children;
  let saved = null;
  if (isManager()) {
    try {
      saved = Number(sessionStorage.getItem(`wenhaodao.child.${state.me.user.id}`));
    } catch { /* 使用首个可用档案 */ }
  }
  chooseChild(children.some((c) => c.id === saved) ? saved : children[0]?.id ?? null);
}

// ---------- 统一登录 ----------

function authPage(signup) {
  app.innerHTML = `<main class="auth">
    <section class="welcome">
      ${logo}
      <h1>带着好奇心，<br>来岛上探索。</h1>
      <p>在 AI 创作课做出自己的作品，<br>用 AI 学习辅导把问题弄明白。</p>
      <img src="/isles.svg" class="auth-art" width="1100" height="385" alt="">
    </section>
    <div class="signin">
      <h2>${signup ? "注册家长账号" : "登录问号岛"}</h2>
      <p class="muted">${signup ? "登录后，在学习辅导的设置中为孩子开通账号。" : "家长、孩子和机构都可以在这里登录。"}</p>
      <form id="auth-form">
        <label class="field"><span>账号</span><input type="text" name="account" required minlength="${signup ? 3 : 1}" maxlength="80" autocomplete="username" placeholder="${signup ? "至少 3 个字符" : "请输入账号"}" /></label>
        ${signup ? `<label class="field"><span>称呼（选填）</span><input type="text" name="name" maxlength="40" /></label>` : ""}
        <label class="field"><span>密码</span><input type="password" name="password" required minlength="${signup ? 8 : 1}" maxlength="128" autocomplete="${signup ? "new-password" : "current-password"}" placeholder="${signup ? "至少 8 位" : "请输入密码"}" /></label>
        <button class="primary" type="submit">${signup ? "注册并登录" : "登录"}</button>
      </form>
      <p class="signup">${signup ? `已有账号？<a href="#/login">去登录</a>` : `还没有账号？<a href="#/register">注册家长账号</a>`}</p>
      <p class="muted small">${signup ? "每个新账号可体验 10 次 AI 学习辅导。" : "孩子账号由家长或机构开通。"}</p>
    </div></main>`;
  on("#auth-form", "submit", (event, form) => {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(form));
    busy(form.querySelector("button"), () => api(signup ? "/auth/register" : "/auth/login", { method: "POST", body }));
  });
}

function portalPage(creation) {
  const name = esc(state.me.user.name);
  const home = `<main class="portal">
    <div class="sunlight" aria-hidden="true"><i></i><i></i><i></i><i></i></div>
    <div class="greeting"><p>嗨，${name}！</p><h1>今天想去哪座岛？</h1></div>
    <div class="islands">
      <img class="isles" src="/isles.svg" alt="" width="1100" height="385">
      <a class="destination" href="#/creation">
        <span class="buoy"><span><b>AI 创作课</b><small>项目一 · 做游戏、编动画</small></span><i>${icon("arrow")}</i></span>
      </a>
      <a class="destination" href="#/today">
        <span class="buoy"><span><b>AI 学习辅导</b><small>项目二 · 问老师、练习题</small></span><i>${icon("arrow")}</i></span>
      </a>
    </div>
  </main>`;
  const courses = `<main class="night">
    <div class="intro">
      <p><span class="pixel-heart" aria-hidden="true"></span> 项目一 · AI 创作课</p>
      <h1>灵感<em>开机</em><span>!</span></h1>
      <p>选好课程后，按老师的指引入班。</p>
    </div>
    <img src="/arcade.svg" alt="" width="480" height="290">
    <div class="paths">
      <a class="destination" href="/creation/rhythm/">${icon("play")}<small>01</small>节奏游戏体验课${icon("arrow")}</a>
      <a class="destination" href="/creation/studio/">${icon("play")}<small>02</small>AI 创作正式课${icon("arrow")}</a>
    </div>
  </main><div class="checker" aria-hidden="true"></div>`;
  app.innerHTML = header() + (creation ? courses : home);
  bindHeader();
}

// ---------- AI 学习辅导次数 ----------

const kinds = { count: "按次", week: "周卡", month: "月卡", quarter: "季卡", year: "年卡" };
const describe = ({ kind, amount }) => kind === "count" ? `账号增加 ${esc(amount)} 次` : `${esc(kinds[kind])} · 每天 ${esc(amount)} 次`;
const formatDate = (value) => new Date(value).toLocaleString("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
});
const billingNote = "每条成功的 AI 回复扣 1 次，提示和追问也计次。失败不扣。";
const claimHelp = () => isChild() ? "请家长协助，向老师或机构线下领取邀请码。" : "向老师或机构线下领取邀请码，在需要补充次数的账号内兑换。";
let quotaRequest = 0;
let quotaTimer;

function quotaSummary() {
  const q = state.quota;
  const inQuotaPage = location.hash === "#/quota";
  const action = inQuotaPage ? "" : `<a href="#/quota">兑换邀请码 →</a>`;
  if (!q) return `<div class="row between"><span>学习次数${state.quotaError ? "读取失败" : "查询中…"}</span>${action}</div>`;
  const subscription = q.subscription ? `${esc(kinds[q.subscription.kind])} · 今日剩余 ${esc(q.daily_remaining)} / ${esc(q.daily_limit)} 次` : "暂无订阅";
  const next = q.next_source === "daily" ? "下次扣今日订阅" : q.next_source === "balance" ? "下次扣账号次数" : "次数已用完";
  return `<div class="row between">
    <div class="row totals"><b>AI 学习辅导</b><span>${subscription}</span><span>账号剩余 <b>${esc(q.balance)}</b> 次</span>
      <span class="tag ${q.next_source ? "ok" : "warn"}">${next}</span></div>${action}
    </div>
    <p class="small muted">${q.next_reset_at ? `${formatDate(q.next_reset_at)}（北京时间）刷新。` : ""}${billingNote}</p>
    ${q.next_source ? "" : `<p class="empty-quota">可以继续查看历史记录。${claimHelp()}</p>`}`;
}

function updateQuota() {
  const meterLink = app.querySelector(".meter");
  if (meterLink) {
    meterLink.querySelector("b").textContent = balanceLabel();
    meterLink.setAttribute("aria-label", "学习次数与邀请码，" + balanceLabel());
  }
  const warning = document.getElementById("empty-quota");
  if (warning) warning.hidden = state.quota?.next_source !== null;
  const panel = document.getElementById("quota");
  if (panel) panel.innerHTML = quotaSummary();
  const list = document.getElementById("subscriptions");
  if (list) list.innerHTML = (state.quota?.subscriptions || []).map((sub) =>
    `<div class="list-item"><b>${esc(kinds[sub.kind])} · 每天 ${esc(sub.daily_limit)} 次</b>
      <div class="small muted">${formatDate(sub.starts_at)} 至 ${formatDate(sub.ends_at)}（北京时间）</div></div>`).join("");
  const empty = state.quota?.next_source === null;
  app.querySelectorAll("[data-practice], [data-review], [data-hint], [data-again], #new-card, #send").forEach((el) => {
    if (!el.hasAttribute("aria-busy")) el.disabled = empty;
    el.title = empty ? "次数已用完，可兑换邀请码" : "";
  });
}

async function refreshQuota() {
  const request = ++quotaRequest;
  try {
    const quota = await api("/quota");
    if (request !== quotaRequest) return;
    state.quota = quota;
    state.quotaError = false;
    clearTimeout(quotaTimer);
    const times = [quota.next_reset_at, quota.subscription?.ends_at].filter(Boolean).map(Date.parse);
    const next = Math.min(...times.filter((date) => date > Date.now()));
    if (Number.isFinite(next)) quotaTimer = setTimeout(refreshQuota, Math.min(next - Date.now() + 1000, 86400000));
  } catch {
    if (request !== quotaRequest) return;
    state.quota = null;
    state.quotaError = true;
  }
  updateQuota();
}

function quotaPage() {
  app.innerHTML = `${header()}<main class="account-page">
    <div class="row between"><h1>学习次数</h1><a href="#/today">进入学习 →</a></div>
    <aside id="quota" aria-label="学习次数">${quotaSummary()}</aside>
    <section class="card">
      <h2>兑换邀请码</h2>
      <p class="muted">${claimHelp()}</p>
      <form id="redeem-form">
        <label class="field"><span>邀请码</span><input type="text" name="code" autocomplete="off" spellcheck="false" required maxlength="100" /></label>
        <button class="primary" type="submit">查看可兑换内容</button>
      </form>
      <div id="preview" aria-live="polite"></div>
    </section>
    <section class="card">
      <h2>次数怎么用？</h2>
      <p>新账号可用 10 次。先用当天的订阅次数，用完后再扣账号次数。订阅次数按天刷新。</p>
      <p>AI 出题、图片识别、提示、追问、AI 批改和生成提问卡都会计次。规则判题、固定回复、查看已有解答和历史记录免费。</p>
      <div id="subscriptions"></div>
    </section></main>`;
  bindHeader();
  updateQuota();
  const preview = document.getElementById("preview");
  on("#redeem-form input", "input", () => preview.replaceChildren());
  on("#redeem-form", "submit", (event, form) => {
    event.preventDefault();
    preview.replaceChildren();
    const code = form.elements.code.value.trim();
    if (!code) return toast("请输入邀请码", true);
    busy(form.querySelector("button"), async () => {
      const offer = await api("/quota/preview", { method: "POST", body: { code } });
      if (code !== form.elements.code.value.trim()) return;
      preview.innerHTML = `<p>将为当前账号 <b>${esc(state.me.user.account)}</b> 兑换</p>
        <p><b>${describe(offer)}</b></p><button class="primary" id="redeem">确认兑换</button>`;
      on("#redeem", "click", (_e, button) => busy(button, async () => {
        form.inert = true;
        try {
          state.quota = await api("/quota/redeem", { method: "POST", body: { code } });
          form.reset();
          preview.textContent = "兑换成功，学习次数已更新。";
          updateQuota();
          refreshQuota();
        } finally {
          form.inert = false;
        }
      }));
    });
  });
}

async function codesPage() {
  let codes = await api("/quota/codes");
  app.innerHTML = `${header()}<main class="account-page">
    <h1>发码管理</h1>
    <section class="card">
      <h2>创建邀请码</h2>
      <form id="issue-form" class="row">
        <label class="field"><span>类型</span><select name="kind">${Object.entries(kinds).map(([value, title]) =>
          `<option value="${value}">${title}</option>`).join("")}</select></label>
        <label class="field"><span id="amount-label">增加次数</span><input name="amount" type="number" inputmode="numeric" required min="1" max="100000" step="1" /></label>
        <button class="primary" type="submit">生成邀请码</button>
      </form>
      <div id="issued" aria-live="polite"></div>
    </section>
    <section class="card"><h2>发码记录</h2><div id="codes"></div></section>
  </main>`;
  bindHeader();
  const list = document.getElementById("codes");
  function drawCodes() {
    const statuses = { unused: "未兑换", redeemed: "已兑换", revoked: "已停用" };
    list.innerHTML = codes.map((item) => `<div class="list-item row between">
      <div><b>#${esc(item.id)} · ${describe(item)}</b><div class="small muted">${formatDate(item.created_at)}（北京时间）</div></div>
      <div class="row"><span class="tag">${esc(statuses[item.status])}</span>
      ${item.status === "unused" ? `<button class="small danger" data-revoke="${esc(item.id)}">停用</button>` : ""}</div>
    </div>`).join("") || `<p class="muted">暂无发码记录。</p>`;
    on("[data-revoke]", "click", (_e, button) => {
      const id = button.dataset.revoke;
      if (!confirm(`确定停用 #${id} 邀请码吗？停用后将无法兑换。`)) return;
      busy(button, async () => {
        await api(`/quota/codes/${encodeURIComponent(id)}/revoke`, { method: "POST" });
        codes.find((item) => String(item.id) === id).status = "revoked";
        const issued = document.getElementById("issued");
        if (issued.dataset.id === id) issued.replaceChildren();
        drawCodes();
      });
    });
  }
  drawCodes();
  on("#issue-form select", "change", (_e, select) => {
    document.getElementById("amount-label").textContent = select.value === "count" ? "增加次数" : "每日上限";
  });
  on("#issue-form", "submit", (event, form) => {
    event.preventDefault();
    const kind = form.elements.kind.value;
    const amount = form.elements.amount.valueAsNumber;
    busy(form.querySelector("button"), async () => {
      const issued = document.getElementById("issued");
      if (issued.childElementCount && !confirm("请先保存上一个邀请码。继续生成会替换当前显示的码。")) return;
      const result = await generateResult("/quota/codes", { kind, amount });
      issued.dataset.id = result.id;
      issued.innerHTML = `<p>#${esc(result.id)} · ${describe(result)}，邀请码只显示一次，请立即保存。</p><code>${esc(result.code)}</code>`;
      codes = await api("/quota/codes");
      drawCodes();
    });
  });
}

// ---------- 今日 ----------

async function todayPage() {
  const c = child();
  const data = await api(`/children/${c.id}/today`);
  const due = data.due
        .map(
          (m) => `<div class="list-item row between"><div><span class="tag">${esc(subjectName(m.subject))}</span> ${esc(m.stem)}</div>
          <button class="small primary" data-review="${m.id}">复习这道</button></div>`,
        )
        .join("");
  const weak = data.weak
        .map(
          (p) => `<div class="list-item row between"><div><span class="tag ${esc(p.label)}">${esc(p.label)}</span> ${esc(p.name)}
          <span class="muted small">${esc(subjectName(p.subject))} · ${esc(p.grade)} · 掌握 ${pct(p.level)}</span></div>
          <button class="small" data-practice="${esc(p.id)}">练一道</button></div>`,
        )
        .join("");
  const fresh = data.fresh.length
    ? data.fresh
        .map(
          (p) => `<div class="list-item row between"><div><span class="tag">${esc(p.subject_name)}</span> ${esc(p.unit)} / ${esc(p.name)}</div>
          <button class="small" data-practice="${esc(p.id)}">开始</button></div>`,
        )
        .join("")
    : `<p class="muted">本年级的知识点都练过了，去知识地图挑一挑吧。</p>`;
  shell(`
    ${deskWelcome(c.name)}
    <div class="study-rows">
      <a href="#/ask"><span class="stamp">${icon("chat")}</span><div><b>问老师</b><small>拍照或输入一道题</small></div>${icon("arrow")}</a>
      <a href="#/map"><span class="stamp">${icon("book")}</span><div><b>自主练习</b><small>从知识地图选题</small></div>${icon("arrow")}</a>
    </div>
    ${data.due.length || data.weak.length ? `<div class="grid">
      ${data.due.length ? `<section class="card"><h2>到期复习（${data.due.length}）</h2>${due}</section>` : ""}
      ${data.weak.length ? `<section class="card"><h2>需要加强</h2>${weak}</section>` : ""}
    </div>` : ""}
    <section class="card"><h2>本年级还没练过的</h2>${fresh}
      <p class="small"><a href="#/map">去知识地图看全部 →</a></p></section>
    ${isManager() && data.pending_cards ? `<section class="card"><h2>家长提问卡</h2><p>有 ${data.pending_cards} 张提问卡还没记录结果，<a href="#/parent">去${parentTitle()}</a>。</p></section>` : ""}`);
  bindPracticeButtons();
}

function bindPracticeButtons() {
  on("[data-practice]", "click", (_e, el) =>
    busy(el, async () => {
      // 不选难度时不传，由后端按这个知识点当前的难度档出题。
      const chosen = Number(document.getElementById("difficulty")?.value || 0);
      const ex = await generateResult(`/children/${state.childId}/exercises`,
        chosen ? { kp_id: el.dataset.practice, difficulty: chosen } : { kp_id: el.dataset.practice });
      location.hash = `#/practice/${ex.id}`;
    }, "出题中…"),
  );
  on("[data-review]", "click", (_e, el) =>
    busy(el, async () => {
      const ex = await generateResult(`/mistakes/${el.dataset.review}/review`);
      location.hash = `#/practice/${ex.id}`;
    }, "出题中…"),
  );
}

// ---------- 知识地图 ----------

const mapState = { subject: null, grade: null };

async function mapPage() {
  const c = child();
  const subjects = subjectsFor(c.grade).length ? subjectsFor(c.grade) : state.curriculum.subjects;
  if (!mapState.subject || !state.curriculum.subjects.some((s) => s.id === mapState.subject)) mapState.subject = subjects[0].id;
  const subject = state.curriculum.subjects.find((s) => s.id === mapState.subject);
  if (!subject.grades.includes(mapState.grade)) {
    mapState.grade = subject.grades.includes(c.grade) ? c.grade : subject.grades.filter((g) => g <= c.grade).pop() || subject.grades[0];
  }
  const data = await api(`/children/${c.id}/map?subject=${subject.id}&grade=${mapState.grade}`);
  const units = data.units
    .map(
      (u) => `<div class="unit"><h3>${esc(u.unit)}</h3><div class="points">${u.points
        .map(
          (p) => `<div class="point"><div style="flex:1"><div class="name">${esc(p.name)}</div>
            <div class="row small"><span class="tag ${esc(p.label)}">${esc(p.label)}</span><span class="tag" title="${esc(p.tier_reason || "还没有升降过档")}">第 ${p.tier} 档</span>${p.attempts ? `<span class="muted">${pct(p.level)} · ${p.attempts} 次</span>` : ""}</div>
            <div class="bar"><i style="width:${pct(p.level)}"></i></div></div>
            <button class="small" data-practice="${esc(p.id)}">练</button></div>`,
        )
        .join("")}</div></div>`,
    )
    .join("");
  const editions = Object.entries(subject.editions || {}).map(([k, v]) => `${esc(k)}：${esc(v)}`).join("；");
  shell(`
    <h1>知识地图</h1>
    <div class="card row inline">
      <label>学科 <select id="map-subject">${state.curriculum.subjects
        .map((s) => `<option value="${esc(s.id)}" ${s.id === subject.id ? "selected" : ""}>${esc(s.name)}</option>`)
        .join("")}</select></label>
      <label>年级 <select id="map-grade">${subject.grades
        .map((g) => `<option value="${g}" ${g === mapState.grade ? "selected" : ""}>${esc(gradeName(g))}</option>`)
        .join("")}</select></label>
      <label>出题难度 <select id="difficulty">
        <option value="" selected>自动（按难度档）</option>
        <option value="1">1 基础</option><option value="2">2 常规</option><option value="3">3 综合</option>
        <option value="4">4 提高</option><option value="5">5 挑战</option></select></label>
    </div>
    <p class="muted small">难度档：独立做对升一档，靠提示做对留在本档，看了解答退一档，每个知识点单独定档。</p>
    <p class="muted small">教材版本和教学进度以学校安排为准。${esc(subject.note)}</p>
    ${editions ? `<details class="muted small"><summary>查看参考教材</summary>
      <p>资料来源地区为${esc(subject.region)}。</p><p>${editions}</p></details>` : ""}
    ${units || `<p class="muted">这个年级暂时没有这门学科的内容。</p>`}`);
  document.getElementById("map-subject").addEventListener("change", (e) => {
    mapState.subject = e.target.value;
    mapState.grade = null;
    render();
  });
  document.getElementById("map-grade").addEventListener("change", (e) => {
    mapState.grade = Number(e.target.value);
    render();
  });
  bindPracticeButtons();
}

// ---------- 练习 ----------

async function practicePage(id) {
  const ex = await api(`/exercises/${id}`);
  if (ex.child_id !== state.childId) throw new Error("请切换到这道练习所属的档案。");
  const verdictWord = { correct: "正确", partial: "部分正确", wrong: "不正确" };
  const attempts = ex.attempts
    .map((a) => `<div class="attempt ${esc(a.verdict)}"><b>${esc(verdictWord[a.verdict] || a.verdict)}</b>：${esc(a.answer)}<div class="muted small pre">${esc(a.feedback)}</div></div>`)
    .join("");
  const solution = ex.answer
    ? `<div class="solution"><b>参考解答</b>${ex.key_idea ? `<p>思路：${esc(ex.key_idea)}</p>` : ""}${stepsHtml(ex.steps)}<p><b>答案：</b>${esc(ex.answer)}</p></div>`
    : "";
  shell(`
    <div class="row between"><h1>${ex.review_of ? "错题复习" : "练习"} · ${esc(ex.kp_name)}</h1><a href="#/map">← 返回知识地图</a></div>
    <section class="card stack">
      <div class="row"><span class="tag">${esc(subjectName(ex.subject))}</span><span class="tag">${esc(ex.grade_name)}</span>
        <span class="tag">${esc(ex.unit)}</span><span class="tag">难度 ${ex.difficulty}</span><span class="tag ok" title="${esc(ex.check_note)}">已双重核验</span></div>
      <div class="stem">${esc(ex.stem)}</div>
      ${attempts}
      <div id="hints">${ex.last_hint ? `<div class="hint">最近提示：${esc(ex.last_hint)}</div>` : ""}</div>
      ${
        ex.finished
          ? solution
          : `<label class="field"><span>你的答案（写出关键步骤更好）</span><textarea id="answer" placeholder="在这里写答案"></textarea></label>
        <div class="row">
          <button class="primary" id="submit">提交</button>
          <button data-hint="1">提示 1</button><button data-hint="2">提示 2</button><button data-hint="3">提示 3</button>
          <button class="danger" id="reveal">看解答</button>
        </div>
        <p class="muted small">提示会逐级具体；用了提示再做对，掌握度加分会少一些。看解答后这道题会记进错题本。</p>`
      }
      ${ex.finished ? `<div class="row"><button class="primary" data-again="${ex.difficulty}">再来一道</button><button data-again="${Math.min(5, ex.difficulty + 1)}">难一点</button></div>` : ""}
    </section>`);
  if (!ex.finished) {
    document.getElementById("submit").addEventListener("click", (e) =>
      busy(e.currentTarget, async () => {
        const answer = document.getElementById("answer").value;
        const res = await api(`/exercises/${id}/answer`, { method: "POST", body: { answer } });
        const tier = res.result.tier_change ? `（${res.result.tier_change}）` : "";
        toast(res.result.verdict === "correct" ? `答对了！${tier}` : "还差一点，再想想");
        render();
      }, "批改中…"),
    );
    on("[data-hint]", "click", (_e, el) =>
      busy(el, async () => {
        const res = await api(`/exercises/${id}/hint`, { method: "POST", body: { level: Number(el.dataset.hint) } });
        document.getElementById("hints").insertAdjacentHTML("beforeend", `<div class="hint">提示 ${esc(res.level)}：${esc(res.hint)}</div>`);
      }, "思考中…"),
    );
    document.getElementById("reveal").addEventListener("click", (e) => {
      if (!confirm("确定要看解答吗？这道题会记进错题本，过几天再复习。")) return;
      busy(e.currentTarget, async () => {
        const shown = await api(`/exercises/${id}/reveal`, { method: "POST" });
        if (shown.tier_change) toast(shown.tier_change);
        render();
      });
    });
  }
  on("[data-again]", "click", (_e, el) =>
    busy(el, async () => {
      const next = await generateResult(`/children/${state.childId}/exercises`, {
        kp_id: ex.kp_id, difficulty: Number(el.dataset.again),
      });
      location.hash = `#/practice/${next.id}`;
    }, "出题中…"),
  );
}

// ---------- 问老师 ----------

const CHECK_TAG = { verified: "ok", arbitrated: "warn", unverified: "warn", unsolved: "bad" };

async function askListPage() {
  const c = child();
  const threads = await api(`/children/${c.id}/ask`);
  const subjects = subjectsFor(c.grade).length ? subjectsFor(c.grade) : state.curriculum.subjects;
  shell(`
    <h1>问老师</h1>
    <section class="card">
      <h2>带一道题来</h2>
      <form id="ask-form">
        <div class="row inline"><label>学科 <select name="subject">${subjects.map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join("")}</select></label></div>
        <label class="field"><span>拍照上传（可选）</span><input type="file" name="image" accept="image/*" capture="environment" /></label>
        <label class="field"><span>或者把题目打出来（数学式子可写成 x^2、√2、1/2）</span><textarea name="text" placeholder="例如：解方程 2x + 3 = 11"></textarea></label>
        <button class="primary" type="submit">提交</button>
      </form>
      <p class="muted small">提交后先确认题目文字，再由两位“老师”各自独立解题、互相核对答案，然后陪你一步一步想。</p>
    </section>
    <section class="card"><h2>问过的题</h2>${
      threads.length
        ? threads
            .map(
              (t) => `<div class="list-item row between"><a href="#/ask/${t.id}"><span class="tag">${esc(subjectName(t.subject))}</span> ${esc((t.stem || "（待确认题目）").slice(0, 60))}</a>
              <span>${t.check_state ? `<span class="tag ${CHECK_TAG[t.check_state]}">${esc(t.check_words.slice(0, 12))}</span>` : `<span class="tag">待确认</span>`}</span></div>`,
            )
            .join("")
        : `<p class="muted">还没有问过题。</p>`
    }</section>`);
  const form = document.getElementById("ask-form");
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    busy(form.querySelector("button"), async () => {
      const data = new FormData(form);
      if (data.get("image")?.size && state.quota?.next_source === null) throw new Error("图片识别需要学习次数，请输入题目文字或兑换邀请码。");
      if (!data.get("image")?.size) data.delete("image");
      const res = await api(`/children/${c.id}/ask`, { method: "POST", form: data });
      toast(res.note);
      location.hash = `#/ask/${res.thread.id}`;
    }, "识别中…");
  });
}

async function askThreadPage(id) {
  const t = await api(`/ask/${id}`);
  if (t.child_id !== state.childId) throw new Error("请切换到这道问题所属的档案。");
  const photo = t.has_image ? `<img class="photo" src="/api/ask/${t.id}/image" alt="题目照片" />` : "";
  if (t.status === "confirm") {
    shell(`
      <div class="row between"><h1>确认题目</h1><a href="#/ask">← 返回</a></div>
      <section class="card stack">${photo}
        <label class="field"><span>题目文字（识别有错就直接改）</span><textarea id="stem" style="min-height:140px">${esc(t.stem)}</textarea></label>
        <button class="primary" id="confirm">题目没问题，开始</button>
        <p class="muted small">确认后会由两次独立求解交叉核对参考答案，难题可能需要等待几十秒。</p>
      </section>`);
    document.getElementById("confirm").addEventListener("click", (e) =>
      busy(e.currentTarget, async () => {
        await api(`/ask/${id}/confirm`, { method: "PUT", body: { stem: document.getElementById("stem").value } });
        render();
      }, "两位老师正在解题…"),
    );
    return;
  }
  const messages = t.messages.map((m) => `<div class="msg ${esc(m.role)}">${esc(m.content)}</div>`).join("");
  const solution = t.answer
    ? `<div class="solution"><b>参考解答</b>${t.key_idea ? `<p>思路：${esc(t.key_idea)}</p>` : ""}${stepsHtml(t.steps)}<p><b>答案：</b>${esc(t.answer)}</p>${
        t.check_note ? `<p class="muted small">核验记录：${esc(t.check_note)}</p>` : ""
      }</div>`
    : "";
  shell(`
    <div class="row between"><h1>问老师</h1><a href="#/ask">← 返回</a></div>
    <div class="grid">
      <section class="card stack">
        <div class="row"><span class="tag">${esc(subjectName(t.subject))}</span>${t.kp_names.map((n) => `<span class="tag">${esc(n)}</span>`).join("")}
          <span class="tag ${CHECK_TAG[t.check_state] || ""}">${esc(t.check_words)}</span></div>
        ${photo}<div class="stem">${esc(t.stem)}</div>${solution}
      </section>
      <section class="card stack">
        <div class="chat" id="chat">${messages}</div>
        <div class="row"><input type="text" id="msg" placeholder="说说你的想法，或者问老师" style="flex:1" /><button class="primary" id="send">发送</button></div>
        <div class="row"><input type="text" id="final" placeholder="${t.has_answer ? "写下你的最终答案" : "这道题没有可靠的参考答案"}" style="flex:1" ${t.has_answer ? "" : "disabled"} />
          <button id="check" ${t.has_answer ? "" : "disabled"}>交答案</button>
          ${t.answer ? "" : `<button class="danger" id="reveal">看解答</button>`}</div>
      </section>
    </div>`);
  const chat = document.getElementById("chat");
  chat.scrollTop = chat.scrollHeight;
  const send = (reveal) => (e) =>
    busy(e.currentTarget, async () => {
      const message = reveal ? "" : document.getElementById("msg").value;
      await api(`/ask/${id}/chat`, { method: "POST", body: { message, reveal } });
      render();
    }, "老师在想…");
  document.getElementById("send").addEventListener("click", send(false));
  document.getElementById("msg").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) document.getElementById("send").click();
  });
  document.getElementById("check").addEventListener("click", (e) =>
    busy(e.currentTarget, async () => {
      const res = await api(`/ask/${id}/answer`, { method: "POST", body: { answer: document.getElementById("final").value } });
      toast(res.result.message);
      render();
    }, "判断中…"),
  );
  const reveal = document.getElementById("reveal");
  if (reveal)
    reveal.addEventListener("click", (e) => {
      if (confirm("确定要看完整解答吗？这道题会记进错题本。")) send(true)(e);
    });
}

// ---------- 错题本 ----------

let mistakeTab = "active";

async function mistakesPage() {
  const c = child();
  const rows = await api(`/children/${c.id}/mistakes?status=${mistakeTab}`);
  const tabs = [
    ["active", "复习中"],
    ["mastered", "已掌握"],
    ["archived", "已收起"],
  ];
  const today = new Date().toISOString().slice(0, 10);
  shell(`
    <h1>错题本</h1>
    <div class="row" style="margin-bottom:12px">${tabs
      .map(([k, t]) => `<button class="${k === mistakeTab ? "primary" : ""}" data-tab="${k}">${t}</button>`)
      .join("")}</div>
    <p class="muted small">做错或看了解答的题会进错题本，按 1、2、4、8、16 天的间隔各复习一次（每次出一道同知识点的新题），连续通过 5 次就算掌握；中途没通过就从头再来。</p>
    <section class="card">${
      rows.length
        ? rows
            .map(
              (m) => `<div class="list-item stack">
          <div class="row"><span class="tag">${esc(subjectName(m.subject))}</span>${m.kp_names.map((n) => `<span class="tag">${esc(n)}</span>`).join("")}
            ${m.status === "active" ? `<span class="tag ${m.next_review <= today ? "bad" : ""}">${m.next_review <= today ? "今天该复习" : `下次 ${esc(m.next_review)}`}</span><span class="muted small">已通过 ${m.stage}/5 次</span>` : ""}</div>
          <div class="pre">${esc(m.stem)}</div>
          ${m.note ? `<div class="muted small">情况：${esc(m.note)}</div>` : ""}
          <details><summary>看答案</summary><div class="solution">${stepsHtml(m.steps)}<p><b>答案：</b>${esc(m.answer || "（无）")}</p></div></details>
          <div class="row">
            ${m.status === "active" ? `<button class="small primary" data-review="${m.id}">现在复习</button><button class="small" data-archive="${m.id}">收起</button>` : ""}
            ${m.status === "archived" ? `<button class="small" data-restore="${m.id}">放回复习</button>` : ""}
          </div></div>`,
            )
            .join("")
        : `<p class="muted">这里还没有题。</p>`
    }</section>`);
  on("[data-tab]", "click", (_e, el) => {
    mistakeTab = el.dataset.tab;
    render();
  });
  on("[data-archive]", "click", (_e, el) => busy(el, async () => { await api(`/mistakes/${el.dataset.archive}/archive`, { method: "POST" }); render(); }));
  on("[data-restore]", "click", (_e, el) => busy(el, async () => { await api(`/mistakes/${el.dataset.restore}/restore`, { method: "POST" }); render(); }));
  bindPracticeButtons();
}

// ---------- 家长中心 ----------

async function parentPage() {
  const c = child();
  const [report, cards, decisions] = await Promise.all([
    api(`/children/${c.id}/report`),
    api(`/children/${c.id}/parent-cards`),
    api(`/children/${c.id}/decisions`),
  ]);
  const statusTag = { rewritten: "warn", rejected: "bad", fallback: "warn", failed: "bad" };
  const decisionHtml = decisions.length
    ? decisions
        .map(
          (d) => `<div class="list-item"><div class="row between"><div class="row"><span class="tag">${esc(d.role)}</span>
            <span class="tag ${statusTag[d.status] || ""}">${esc(d.status_words)}</span></div>
            <span class="muted small">${esc(d.created_at.slice(0, 16).replace("T", " "))}</span></div>
            ${d.changes.length ? `<ul class="small">${d.changes.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
            ${d.error ? `<p class="small muted">原因：${esc(d.error)}</p>` : ""}
            ${d.proposal ? `<details><summary class="small">模型原本的输出</summary><pre class="small pre">${esc(d.proposal)}</pre></details>` : ""}</div>`,
        )
        .join("")
    : `<p class="muted small">最近没有被拦下或改写的模型输出。</p>`;
  const subjects = report.subjects
    .map((s) => {
      const groups = ["不会", "不稳", "稳"]
        .map((k) =>
          s.groups[k].length
            ? `<div><span class="tag ${k}">${k} ${s.groups[k].length}</span> <span class="small">${s.groups[k].slice(0, 8).map((p) => esc(p.name)).join("、")}${s.groups[k].length > 8 ? "……" : ""}</span></div>`
            : "",
        )
        .join("");
      return `<div class="list-item"><div class="row between"><b>${esc(s.name)}</b><span class="muted small">练过 ${s.practiced} / ${s.total} 个知识点${s.average === null ? "" : ` · 平均掌握 ${pct(s.average)}`}</span></div>${groups || `<p class="muted small">还没有练习记录。</p>`}</div>`;
    })
    .join("");
  const resultWord = { yes: "答上了", partial: "答对一部分", no: "没答上" };
  const cardHtml = (card) => `
    <div class="card" data-card="${card.id}">
      <div class="row between"><div class="row"><span class="tag">${esc(card.subject_name)}</span>${card.kp_name ? `<span class="tag">${esc(card.kp_name)}</span>` : ""}</div>
        <span class="muted small">${card.created_at.slice(0, 10)}</span></div>
      <p class="pre">${esc(card.explain)}</p>
      ${card.questions
        .map(
          (q, i) => `<div class="question-card"><b>问题 ${i + 1}：</b>${esc(q.q)}
          <details><summary>怎样算答得好</summary><ul>${q.expect.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
          ${q.if_stuck ? `<p class="small">孩子答不上来时：${esc(q.if_stuck)}</p>` : ""}</details></div>`,
        )
        .join("")}
      ${
        card.result
          ? `<p>结果：<span class="tag ${card.result === "yes" ? "ok" : card.result === "partial" ? "warn" : "bad"}">${resultWord[card.result]}</span> ${esc(card.child_said)}</p>`
          : `<input type="text" placeholder="孩子是怎么说的？（选填）" data-said="${card.id}" />
             <div class="row" style="margin-top:8px"><span class="small muted">孩子回答得怎么样：</span>
             <button class="small" data-result="yes" data-id="${card.id}">答上了</button>
             <button class="small" data-result="partial" data-id="${card.id}">答对一部分</button>
             <button class="small" data-result="no" data-id="${card.id}">没答上</button></div>`
      }
    </div>`;
  shell(`
    <h1>${parentTitle()} · ${esc(c.name)}（${esc(c.grade_name)}）</h1>
    <div class="grid">
      <section class="card"><div class="muted small">最近 7 天做题</div><div class="stat">${report.week.attempts}</div><div class="small">答对 ${report.week.correct} 次</div></section>
      <section class="card"><div class="muted small">错题</div><div class="stat">${report.mistakes.active}</div><div class="small">今天该复习 ${report.mistakes.due} 道 · 已掌握 ${report.mistakes.mastered} 道</div></section>
      <section class="card"><div class="muted small">家长提问</div><div class="stat">${report.parent_cards.answered}/${report.parent_cards.total}</div><div class="small">答上 ${report.parent_cards.yes} · 一部分 ${report.parent_cards.partial} · 没答上 ${report.parent_cards.no}</div></section>
    </div>
    <section class="card"><h2>孩子现在学到哪了</h2>
      <p class="muted small">“稳 / 不稳 / 不会”按孩子做题的结果由程序计算：独立做对加分多，用了提示或看了解答加分少或不加分。</p>${subjects}</section>
    <section class="card">
      <div class="row between"><h2>家长提问卡</h2>
        <div class="row inline"><select id="card-subject"><option value="">自动挑选</option>${state.curriculum.subjects.map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join("")}</select>
        <button class="primary" id="new-card">生成一张</button></div></div>
      <p class="muted small">根据孩子最近做错的题或最薄弱的知识点，生成几个口头小问题。您不需要会解题，按“怎样算答得好”听孩子能不能说清楚，再记下结果。</p>
    </section>
    ${cards.map(cardHtml).join("")}
    <section class="card"><h2>模型把关记录</h2>
      <p class="muted small">每次调用大模型，程序都会检查它的输出：比如没请求看解答时不许说出答案、知识点必须在大纲里、批改结论只能是对/部分对/错。这里列出被改写、拦下或用了兜底的记录，方便您了解模型哪里不可靠。</p>
      ${decisionHtml}</section>`);
  document.getElementById("new-card").addEventListener("click", (e) =>
    busy(e.currentTarget, async () => {
      const subject = document.getElementById("card-subject").value || null;
      await api(`/children/${c.id}/parent-cards`, { method: "POST", body: { subject } });
      render();
    }, "生成中…"),
  );
  on("[data-result]", "click", (_e, el) =>
    busy(el, async () => {
      const said = app.querySelector(`[data-said="${el.dataset.id}"]`)?.value || "";
      await api(`/parent-cards/${el.dataset.id}/result`, { method: "POST", body: { result: el.dataset.result, child_said: said } });
      toast("已记录");
      render();
    }),
  );
}

// ---------- 设置 ----------

async function settingsPage() {
  const model = await api("/settings/model");
  const gradeOptions = (selected) =>
    state.curriculum.grades.map((g) => `<option value="${g.grade}" ${g.grade === selected ? "selected" : ""}>${esc(g.name)}（${esc(g.stage)}）</option>`).join("");
  const word = studentWord();
  const profile = (c) => `
    <div class="list-item">
      <div class="row between">
        <div><b>${esc(c.name)}</b> <span class="muted">${esc(c.grade_name)}</span></div>
        <div class="row inline"><select data-grade="${esc(c.id)}" aria-label="${esc(c.name)}的年级">${gradeOptions(c.grade)}</select>
          <button class="small danger" data-remove="${esc(c.id)}">删除</button></div>
      </div>
      ${c.has_login ? `<span class="tag ok">已开通独立账号</span>` : `
        <details class="profile-login">
          <summary>给${esc(c.name)}开通${word}账号</summary>
          <p class="muted small">使用独立账号登录后，${word}只能使用自己的档案。新账号可用 10 次 AI 学习辅导。</p>
          <form data-login="${esc(c.id)}" class="row">
            <label class="field"><span>${word}账号</span><input type="text" name="account" required minlength="3" maxlength="80" autocomplete="off" /></label>
            <label class="field"><span>密码（至少 8 位）</span><input type="password" name="password" required minlength="8" maxlength="128" autocomplete="new-password" /></label>
            <button class="primary" type="submit">开通账号</button>
          </form>
        </details>`}
    </div>`;
  shell(`
    <div class="row between"><h1>设置</h1>${state.children.length ? `<a href="#/today">进入学习 →</a>` : ""}</div>
    <section class="card">
      <h2>${word}档案</h2>
      ${state.children.length ? state.children.map(profile).join("") : `<p class="banner">先添加${word}档案，选择年级后就可以开始学习。</p>`}
      <form id="child-form" class="row" style="margin-top:12px">
        <input type="text" name="name" placeholder="${word}的名字或昵称" required maxlength="40" style="flex:1;min-width:160px" />
        <select name="grade" aria-label="年级" style="width:auto">${gradeOptions(7)}</select>
        <button class="primary" type="submit">添加${word}</button>
      </form>
    </section>
    <section class="card">
      <h2>大模型接入</h2>
      <p class="muted small">每个账号使用自己的模型配置，密钥加密保存，页面上不会再显示明文。支持 OpenAI 兼容接口。下面的预设只是示例，模型名以服务商控制台为准；拍照识题需要选择支持图片的模型并勾选“能识别图片”。</p>
      <div class="row" style="margin-bottom:10px">${model.presets.map((p, i) => `<button class="small" data-preset="${i}">${esc(p.name)}</button>`).join("")}</div>
      <form id="model-form">
        <label class="field"><span>接口地址（Base URL）</span><input type="text" name="base_url" value="${esc(model.base_url)}" placeholder="https://..." /></label>
        <label class="field"><span>模型名</span><input type="text" name="model" value="${esc(model.model)}" /></label>
        <label class="field"><span>API Key ${model.key_hint ? `（已保存：${esc(model.key_hint)}，不修改请留空）` : ""}</span><input type="password" name="api_key" autocomplete="off" /></label>
        <label class="row small"><input type="checkbox" name="vision" ${model.vision ? "checked" : ""} /> 能识别图片（拍照识题）</label>
        <div class="row" style="margin-top:10px"><button class="primary" type="submit">保存</button><button type="button" id="test-model">测试连接</button>
          <span class="tag ${model.ready ? "ok" : "warn"}">${model.ready ? "已配置" : "未配置，正在使用模拟模型"}</span></div>
      </form>
    </section>
    <section class="card">当前账号 <b>${esc(state.me.user.account)}</b></section>`);
  on("[data-login]", "submit", (event, form) => {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(form));
    busy(form.querySelector("button"), async () => {
      await api(`/children/${form.dataset.login}/login`, { method: "POST", body });
      form.reset();
      state.children = await api("/children");
      toast(`${word}账号已开通，可独立登录`);
      render();
    });
  });
  const childForm = document.getElementById("child-form");
  childForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(childForm));
    busy(childForm.querySelector("button"), async () => {
      const created = await api("/children", { method: "POST", body: { name: data.name, grade: Number(data.grade) } });
      state.children = await api("/children");
      chooseChild(created.id);
      toast("已添加");
      render();
    });
  });
  on("[data-grade]", "change", (_e, el) =>
    busy(null, async () => {
      const c = state.children.find((x) => x.id === Number(el.dataset.grade));
      await api(`/children/${c.id}`, { method: "PUT", body: { name: c.name, grade: Number(el.value) } });
      state.children = await api("/children");
      toast("年级已更新");
      render();
    }),
  );
  on("[data-remove]", "click", (_e, el) => {
    if (!confirm(`删除后，这个${word}的所有学习记录都会被删除，不能恢复。确定删除吗？`)) return;
    busy(el, async () => {
      await api(`/children/${el.dataset.remove}`, { method: "DELETE" });
      state.children = await api("/children");
      chooseChild(state.children[0]?.id ?? null);
      render();
    });
  });
  const modelForm = document.getElementById("model-form");
  on("[data-preset]", "click", (_e, el) => {
    const p = model.presets[Number(el.dataset.preset)];
    modelForm.base_url.value = p.base_url;
    modelForm.model.value = p.model;
    modelForm.vision.checked = p.vision;
  });
  modelForm.addEventListener("submit", (event) => {
    event.preventDefault();
    busy(modelForm.querySelector("button[type=submit]"), async () => {
      const key = modelForm.api_key.value.trim();
      await api("/settings/model", {
        method: "PUT",
        body: { base_url: modelForm.base_url.value, model: modelForm.model.value, vision: modelForm.vision.checked, api_key: key ? key : null },
      });
      state.me = await api("/auth/me");
      toast("已保存");
      render();
    });
  });
  document.getElementById("test-model").addEventListener("click", (e) =>
    busy(e.currentTarget, async () => {
      const res = await api("/settings/model/test", { method: "POST" });
      toast(res.message, !res.ok);
    }, "测试中…"),
  );
}

// ---------- 路由 ----------

async function render() {
  const current = ++view;
  const [, page, id] = (location.hash || "#/").split("/");
  app.inert = true;
  try {
    if (!state.me) state.me = await api("/auth/me");
    app.className = !state.me ? "login" : page === "creation" ? "arcade" : page ? "notebook" : "lagoon";
    if (!state.me) return authPage(page === "register");
    if (page !== "codes") refreshQuota();
    if (page === "creation") return portalPage(true);
    if (page === "codes" && canIssue()) return await codesPage();
    if (!page) return portalPage(false);
    if (page === "quota") return quotaPage();
    const routes = ["today", "ask", "practice", "map", "mistakes"];
    if (isManager()) routes.push("parent", "settings");
    if (!routes.includes(page)) {
      history.replaceState(null, "", "/");
      app.className = "lagoon";
      return portalPage(false);
    }
    await loadLearning();
    if (isManager() && (page === "settings" || !child())) return await settingsPage();
    if (!child()) throw new Error("未找到学习档案，请联系家长或机构。");
    if (page === "map") return await mapPage();
    if (page === "practice" && /^\d+$/.test(id)) return await practicePage(id);
    if (page === "ask" && /^\d+$/.test(id)) return await askThreadPage(id);
    if (page === "ask") return await askListPage();
    if (page === "mistakes") return await mistakesPage();
    if (page === "parent") return await parentPage();
    return await todayPage();
  } catch (error) {
    if (current !== view) return;
    app.className = "notebook";
    app.innerHTML = `${state.me ? header() : ""}<main><section class="card">
      <p>${esc(error.message)}</p><button id="retry">重试</button> <a href="#/">返回首页</a>
    </section></main>`;
    bindHeader();
    on("#retry", "click", render);
  } finally {
    if (current === view) app.inert = false;
  }
}

window.addEventListener("storage", (event) => {
  if (event.key === "wenhaodao.session") resetSession(false);
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) resetSession(false, true);
});
document.addEventListener("visibilitychange", () => {
  if (state.me && !document.hidden) refreshQuota();
});
window.addEventListener("focus", () => {
  if (state.me) refreshQuota();
});
window.addEventListener("hashchange", () => {
  if (generatingAt !== null) {
    history.replaceState(null, "", generatingAt);
    toast("正在生成，请稍候再切换页面。");
    return;
  }
  window.scrollTo(0, 0);
  render();
});
render();
