// 学伴前端：原生 JavaScript 单页应用，不需要构建步骤。

const app = document.getElementById("app");
const state = { me: null, children: [], childId: null, curriculum: null };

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

async function api(path, { method = "GET", body, form } = {}) {
  const options = { method, credentials: "same-origin", headers: {} };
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
  let data = null;
  try {
    data = await response.json();
  } catch {
    /* 非 JSON 响应 */
  }
  if (response.status === 401 && !path.startsWith("/auth/")) {
    state.me = null;
    location.hash = "#/login";
    throw new Error("请先登录");
  }
  if (!response.ok) throw new Error(detailOf(data) || `请求失败（${response.status}）`);
  return data;
}

// 按钮点击期间禁用，并显示“处理中”；出错弹提示。
async function busy(button, task, label = "处理中……") {
  const old = button ? button.textContent : "";
  if (button) {
    button.disabled = true;
    button.textContent = label;
  }
  try {
    return await task();
  } catch (error) {
    toast(error.message, true);
    return undefined;
  } finally {
    if (button && button.isConnected) {
      button.disabled = false;
      button.textContent = old;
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

// ---------- 骨架 ----------

const NAV = [
  ["#/", "今日"],
  ["#/map", "知识地图"],
  ["#/ask", "问老师"],
  ["#/mistakes", "错题本"],
  ["#/parent", "家长中心"],
  ["#/settings", "设置"],
];

function shell(content) {
  const hash = location.hash || "#/";
  const options = state.children
    .map((c) => `<option value="${c.id}" ${c.id === state.childId ? "selected" : ""}>${esc(c.name)} · ${esc(c.grade_name)}</option>`)
    .join("");
  const banner =
    state.me?.model_mode === "mock"
      ? `<div class="banner">当前使用的是<b>离线模拟模型</b>，只会出简单算式，用来体验流程。请到 <a href="#/settings">设置</a> 填写大模型接口和密钥后正式使用。</div>`
      : "";
  app.innerHTML = `
    <header class="topbar"><div class="topbar-inner">
      <span class="brand">学伴<small>河南中小学 AI 学习辅导</small></span>
      <nav class="links">${NAV.map(([h, t]) => {
        const active = h === "#/" ? hash === "#/" || hash === "" : hash.startsWith(h);
        return `<a href="${h}" class="${active ? "active" : ""}">${t}</a>`;
      }).join("")}</nav>
      ${state.children.length ? `<label class="child-picker">当前孩子 <select id="child-select">${options}</select></label>` : ""}
    </div></header>
    <main>${banner}${content}</main>`;
  const select = document.getElementById("child-select");
  if (select)
    select.addEventListener("change", () => {
      state.childId = Number(select.value);
      localStorage.setItem("xueban.child", String(state.childId));
      render();
    });
}

async function loadSession() {
  try {
    state.me = await api("/auth/me");
  } catch {
    state.me = null;
    return false;
  }
  state.curriculum = await api("/curriculum");
  state.children = await api("/children");
  const saved = Number(localStorage.getItem("xueban.child"));
  state.childId = state.children.some((c) => c.id === saved) ? saved : state.children[0]?.id ?? null;
  return true;
}

// ---------- 登录注册 ----------

function authPage(mode) {
  const signup = mode === "register";
  app.innerHTML = `
    <div class="auth card">
      <span class="brand">学伴</span>
      <p class="lead">河南中小学 AI 学习辅导</p>
      <form id="auth-form">
        <label class="field"><span>账号（手机号或邮箱）</span><input type="text" name="account" required minlength="3" autocomplete="username" /></label>
        ${signup ? `<label class="field"><span>称呼（选填）</span><input type="text" name="name" maxlength="40" /></label>` : ""}
        <label class="field"><span>密码${signup ? "（至少 8 位）" : ""}</span><input type="password" name="password" required minlength="${signup ? 8 : 1}" autocomplete="${signup ? "new-password" : "current-password"}" /></label>
        <button class="primary" style="width:100%" type="submit">${signup ? "注册并登录" : "登录"}</button>
      </form>
      <p class="muted small" style="text-align:center">${
        signup ? `已有账号？<a href="#/login">去登录</a>` : `还没有账号？<a href="#/register">注册一个</a>`
      }</p>
    </div>`;
  const form = document.getElementById("auth-form");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    await busy(form.querySelector("button"), async () => {
      await api(signup ? "/auth/register" : "/auth/login", { method: "POST", body: data });
      await loadSession();
      location.hash = state.children.length ? "#/" : "#/settings";
      render();
    });
  });
}

// ---------- 今日 ----------

async function todayPage() {
  const c = child();
  const data = await api(`/children/${c.id}/today`);
  const due = data.due.length
    ? data.due
        .map(
          (m) => `<div class="list-item row between"><div><span class="tag">${esc(subjectName(m.subject))}</span> ${esc(m.stem)}</div>
          <button class="small primary" data-review="${m.id}">复习这道</button></div>`,
        )
        .join("")
    : `<p class="muted">今天没有到期的错题。</p>`;
  const weak = data.weak.length
    ? data.weak
        .map(
          (p) => `<div class="list-item row between"><div><span class="tag ${p.label}">${p.label}</span> ${esc(p.name)}
          <span class="muted small">${esc(subjectName(p.subject))} · ${esc(p.grade)} · 掌握 ${pct(p.level)}</span></div>
          <button class="small" data-practice="${p.id}">练一道</button></div>`,
        )
        .join("")
    : `<p class="muted">还没有发现薄弱的知识点。</p>`;
  const fresh = data.fresh.length
    ? data.fresh
        .map(
          (p) => `<div class="list-item row between"><div><span class="tag">${esc(p.subject_name)}</span> ${esc(p.unit)} / ${esc(p.name)}</div>
          <button class="small" data-practice="${p.id}">开始</button></div>`,
        )
        .join("")
    : `<p class="muted">本年级的知识点都练过了，去知识地图挑一挑吧。</p>`;
  shell(`
    <h1>${esc(c.name)}，今天学点什么？</h1>
    <div class="grid">
      <section class="card"><h2>到期复习（${data.due.length}）</h2>${due}</section>
      <section class="card"><h2>需要加强</h2>${weak}</section>
    </div>
    <section class="card"><h2>本年级还没练过的</h2>${fresh}
      <p class="small"><a href="#/map">去知识地图看全部 →</a></p></section>
    ${data.pending_cards ? `<section class="card"><h2>家长提问卡</h2><p>有 ${data.pending_cards} 张提问卡还没记录结果，<a href="#/parent">去家长中心</a>。</p></section>` : ""}`);
  bindPracticeButtons();
}

function bindPracticeButtons() {
  on("[data-practice]", "click", (_e, el) =>
    busy(el, async () => {
      // 不选难度时不传，由后端按这个知识点当前的难度档出题。
      const chosen = Number(document.getElementById("difficulty")?.value || 0);
      const ex = await api(`/children/${state.childId}/exercises`, {
        method: "POST",
        body: chosen ? { kp_id: el.dataset.practice, difficulty: chosen } : { kp_id: el.dataset.practice },
      });
      location.hash = `#/practice/${ex.id}`;
    }, "出题中…"),
  );
  on("[data-review]", "click", (_e, el) =>
    busy(el, async () => {
      const ex = await api(`/mistakes/${el.dataset.review}/review`, { method: "POST" });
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
            <div class="row small"><span class="tag ${p.label}">${p.label}</span><span class="tag" title="${esc(p.tier_reason || "还没有升降过档")}">第 ${p.tier} 档</span>${p.attempts ? `<span class="muted">${pct(p.level)} · ${p.attempts} 次</span>` : ""}</div>
            <div class="bar"><i style="width:${pct(p.level)}"></i></div></div>
            <button class="small" data-practice="${p.id}">练</button></div>`,
        )
        .join("")}</div></div>`,
    )
    .join("");
  const editions = Object.entries(subject.editions || {}).map(([k, v]) => `${esc(k)}：${esc(v)}`).join("；");
  shell(`
    <h1>知识地图</h1>
    <div class="card row inline">
      <label>学科 <select id="map-subject">${state.curriculum.subjects
        .map((s) => `<option value="${s.id}" ${s.id === subject.id ? "selected" : ""}>${esc(s.name)}</option>`)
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
    <p class="muted small">教材：${editions}。${esc(subject.note)}</p>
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
  const verdictWord = { correct: "正确", partial: "部分正确", wrong: "不正确" };
  const attempts = ex.attempts
    .map((a) => `<div class="attempt ${a.verdict}"><b>${verdictWord[a.verdict] || a.verdict}</b>：${esc(a.answer)}<div class="muted small pre">${esc(a.feedback)}</div></div>`)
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
      <div id="hints"></div>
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
        document.getElementById("hints").insertAdjacentHTML("beforeend", `<div class="hint">提示 ${res.level}：${esc(res.hint)}</div>`);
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
      const next = await api(`/children/${state.childId}/exercises`, {
        method: "POST",
        body: { kp_id: ex.kp_id, difficulty: Number(el.dataset.again) },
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
        <div class="row inline"><label>学科 <select name="subject">${subjects.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("")}</select></label></div>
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
      if (!data.get("image")?.size) data.delete("image");
      const res = await api(`/children/${c.id}/ask`, { method: "POST", form: data });
      toast(res.note);
      location.hash = `#/ask/${res.thread.id}`;
    }, "识别中…");
  });
}

async function askThreadPage(id) {
  const t = await api(`/ask/${id}`);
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
  const messages = t.messages.map((m) => `<div class="msg ${m.role}">${esc(m.content)}</div>`).join("");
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
    if (e.key === "Enter") document.getElementById("send").click();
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
            ${m.status === "active" ? `<span class="tag ${m.next_review <= today ? "bad" : ""}">${m.next_review <= today ? "今天该复习" : `下次 ${m.next_review}`}</span><span class="muted small">已通过 ${m.stage}/5 次</span>` : ""}</div>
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
    <h1>家长中心 · ${esc(c.name)}（${esc(c.grade_name)}）</h1>
    <div class="grid">
      <section class="card"><div class="muted small">最近 7 天做题</div><div class="stat">${report.week.attempts}</div><div class="small">答对 ${report.week.correct} 次</div></section>
      <section class="card"><div class="muted small">错题</div><div class="stat">${report.mistakes.active}</div><div class="small">今天该复习 ${report.mistakes.due} 道 · 已掌握 ${report.mistakes.mastered} 道</div></section>
      <section class="card"><div class="muted small">家长提问</div><div class="stat">${report.parent_cards.answered}/${report.parent_cards.total}</div><div class="small">答上 ${report.parent_cards.yes} · 一部分 ${report.parent_cards.partial} · 没答上 ${report.parent_cards.no}</div></section>
    </div>
    <section class="card"><h2>孩子现在学到哪了</h2>
      <p class="muted small">“稳 / 不稳 / 不会”按孩子做题的结果由程序计算：独立做对加分多，用了提示或看了解答加分少或不加分。</p>${subjects}</section>
    <section class="card">
      <div class="row between"><h2>家长提问卡</h2>
        <div class="row inline"><select id="card-subject"><option value="">自动挑选</option>${state.curriculum.subjects.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("")}</select>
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
    state.curriculum.grades.map((g) => `<option value="${g.grade}" ${g.grade === selected ? "selected" : ""}>${esc(g.name)}（${g.stage}）</option>`).join("");
  shell(`
    <h1>设置</h1>
    <section class="card">
      <h2>孩子档案</h2>
      ${
        state.children.length
          ? state.children
              .map(
                (c) => `<div class="list-item row between"><div><b>${esc(c.name)}</b> <span class="muted">${esc(c.grade_name)}</span></div>
            <div class="row inline"><select data-grade="${c.id}">${gradeOptions(c.grade)}</select>
            <button class="small danger" data-remove="${c.id}">删除</button></div></div>`,
              )
              .join("")
          : `<p class="banner">先添加一个孩子，才能开始学习。</p>`
      }
      <form id="child-form" class="row" style="margin-top:12px">
        <input type="text" name="name" placeholder="孩子的名字或昵称" required maxlength="40" style="flex:1;min-width:160px" />
        <select name="grade" style="width:auto">${gradeOptions(7)}</select>
        <button class="primary" type="submit">添加孩子</button>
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
    <section class="card row between">
      <div>当前账号：<b>${esc(state.me.user.account)}</b></div>
      <button class="danger" id="logout">退出登录</button>
    </section>`);
  const childForm = document.getElementById("child-form");
  childForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(childForm));
    busy(childForm.querySelector("button"), async () => {
      const created = await api("/children", { method: "POST", body: { name: data.name, grade: Number(data.grade) } });
      state.children = await api("/children");
      state.childId = created.id;
      localStorage.setItem("xueban.child", String(created.id));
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
    if (!confirm("删除后，这个孩子的所有学习记录都会被删除，不能恢复。确定删除吗？")) return;
    busy(el, async () => {
      await api(`/children/${el.dataset.remove}`, { method: "DELETE" });
      state.children = await api("/children");
      state.childId = state.children[0]?.id ?? null;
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
  document.getElementById("logout").addEventListener("click", async () => {
    await api("/auth/logout", { method: "POST" }).catch(() => {});
    state.me = null;
    location.hash = "#/login";
  });
}

// ---------- 路由 ----------

async function render() {
  const hash = location.hash || "#/";
  if (hash === "#/login" || hash === "#/register") {
    if (state.me) {
      location.hash = "#/";
      return;
    }
    return authPage(hash === "#/register" ? "register" : "login");
  }
  if (!state.me && !(await loadSession())) {
    location.hash = "#/login";
    return;
  }
  try {
    if (hash.startsWith("#/settings") || !child()) return await settingsPage();
    const [, page, id] = hash.split("/");
    if (!page) return await todayPage();
    if (page === "map") return await mapPage();
    if (page === "practice" && id) return await practicePage(id);
    if (page === "ask" && id) return await askThreadPage(id);
    if (page === "ask") return await askListPage();
    if (page === "mistakes") return await mistakesPage();
    if (page === "parent") return await parentPage();
    location.hash = "#/";
  } catch (error) {
    shell(`<section class="card"><p>${esc(error.message)}</p><a href="#/">返回首页</a></section>`);
  }
}

window.addEventListener("hashchange", render);
render();
