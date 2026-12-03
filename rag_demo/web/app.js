/*
页面脚本，负责五件事：
  1. 对话：把你输入的问题发给小服务（web.py），把回答画出来；处理期间转圈、显示已用秒数和正在调用的工具，可以点「停止」
  2. 确认：Agent 要改文件时，把"需要你确认"的卡片摆到输入框上方，等你点按钮
  3. 多对话：新建一段对话（模型从零开始记）、在历史对话之间切换、删掉某一段
  4. 设置：读出当前模型设置、测试连接、保存
页面自己不连模型、不碰文件——这些全部由 web.py 在后面完成。
*/

const $ = (sel) => document.querySelector(sel);

// 常用服务商的预设：选一个就自动填好接口地址和一个默认模型名（模型名随时可以自己改）
const PRESETS = [
  { name: 'DeepSeek', base_url: 'https://api.deepseek.com', model: 'deepseek-chat' },
  { name: '火山方舟', base_url: 'https://ark.cn-beijing.volces.com/api/v3', model: 'doubao-seed-2-1-pro-260915' },
  { name: '通义千问', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus' },
  { name: 'Kimi', base_url: 'https://api.moonshot.cn/v1', model: 'kimi-k2.6' },
  { name: '智谱', base_url: 'https://open.bigmodel.cn/api/paas/v4', model: 'glm-4.7' },
];

const state = {
  turns: [],    // 当前这段对话的所有轮次：{ question, calls, answer, error, tokens, trimmed, stopped }
  busy: false,  // Agent 正在处理（这时输入框锁住）
  turnId: 0,    // 第几轮：用来丢弃"上一轮剩下的"过期查询结果
  timer: null,  // "思考中 x 秒"的计时器
  startedAt: 0,
  conversations: [],  // 历史对话列表：{ id, title, updated, count }
  current: null,      // 当前这段对话的 id
  live: null,         // 正在处理的那一轮在页面上的节点：工具进度、停止按钮都画在它上面
};

// ─────────────── 小工具 ───────────────
function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

const ICONS = {
  wrench: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
  alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  pen: '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
};
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  for (const [k, v] of Object.entries({ viewBox: '0 0 24 24', width: '16', height: '16', fill: 'none', stroke: 'currentColor', 'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' })) {
    svg.setAttribute(k, v);
  }
  svg.innerHTML = ICONS[name];
  return svg;
}

async function api(path, options = {}) {
  const res = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...options });
  let data = {};
  try { data = await res.json(); } catch (e) { /* 回的不是 JSON 就当空 */ }
  if (!res.ok) {
    const err = new Error(data.error || `请求失败（${res.status}）`);
    err.data = data;  // 有的回包里还带着最新的对话状态，调用方要用
    throw err;
  }
  return data;
}
function post(path, body) {
  return api(path, { method: 'POST', body: JSON.stringify(body) });
}

let toastTimer = null;
function toast(text, ms = 2600) {
  const box = $('#toast');
  box.textContent = text;
  box.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove('show'), ms);
}

function scrollToBottom(instant) {
  const chat = $('#chat');
  if (instant) chat.style.scrollBehavior = 'auto';  // 刚打开页面 / 刚切换对话：直接跳到最底部，不要从顶部慢慢滚下来
  chat.scrollTop = chat.scrollHeight;
  if (instant) chat.style.scrollBehavior = '';
}

function atBottom() {  // 对话区现在是不是停在最新那句（留几个像素的余量）
  const chat = $('#chat');
  return chat.scrollHeight - chat.clientHeight - chat.scrollTop < 4;
}

// 最小 Markdown 渲染：先全部转义再拼标签，所以回答或文件名里即使有 <script> 也只会当文字显示
function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function inline(s) {
  return esc(s).replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
}
function md(text) {
  const lines = String(text).replace(/\r\n/g, '\n').split('\n');
  const special = /^(```|#{1,4}\s|\s*[-*]\s|\s*\d+[.、)]\s)/;
  let html = '';
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.startsWith('```')) {  // 代码块：从 ``` 到下一个 ```
      const buf = [];
      i += 1;
      while (i < lines.length && !lines[i].startsWith('```')) { buf.push(lines[i]); i += 1; }
      i += 1;
      html += `<pre><code>${esc(buf.join('\n'))}</code></pre>`;
    } else if (/^#{1,4}\s/.test(line)) {
      html += `<h4>${inline(line.replace(/^#{1,4}\s+/, ''))}</h4>`;
      i += 1;
    } else if (/^\s*[-*]\s+/.test(line)) {  // 无序列表
      const buf = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) { buf.push(`<li>${inline(lines[i].replace(/^\s*[-*]\s+/, ''))}</li>`); i += 1; }
      html += `<ul>${buf.join('')}</ul>`;
    } else if (/^\s*\d+[.、)]\s+/.test(line)) {  // 有序列表
      const buf = [];
      while (i < lines.length && /^\s*\d+[.、)]\s+/.test(lines[i])) { buf.push(`<li>${inline(lines[i].replace(/^\s*\d+[.、)]\s+/, ''))}</li>`); i += 1; }
      html += `<ol>${buf.join('')}</ol>`;
    } else if (!line.trim()) {
      i += 1;
    } else {  // 普通段落：连着的几行合成一段
      const buf = [];
      while (i < lines.length && lines[i].trim() && !special.test(lines[i])) { buf.push(inline(lines[i])); i += 1; }
      html += `<p>${buf.join('<br>')}</p>`;
    }
  }
  return html;
}

// ─────────────── 对话区 ───────────────
// call.status：running（正在执行，高亮 + 小转圈）/ done（跑完，变淡）/ error（琥珀色）；老对话里存的调用没有 status，当作已完成
function callNode(call) {
  const status = call.status || 'done';
  const box = el('details', `call ${status}`);
  const summary = el('summary');
  if (status === 'running') summary.append(el('span', 'spinner mini'));
  summary.append(icon('wrench'), el('span', null, call.name || '工具'));
  box.append(summary, el('pre', null, JSON.stringify(call.args ?? {}, null, 2)));
  return box;
}

function buildTurn(turn, animate) {
  const box = el('div', animate ? 'turn' : 'turn still');
  const q = el('div', 'msg user');
  q.append(el('div', 'bubble', turn.question));
  q.hidden = !turn.question;
  const calls = el('div', 'calls');
  const a = el('div', 'msg bot');
  const bubble = el('div', 'bubble');
  a.append(bubble);
  const meta = el('div', 'turn-meta');  // 回答下面的一行小字：这一轮花了多少 token
  box.append(q, calls, a, meta);
  box._parts = { calls, a, bubble, meta };
  updateTurn(box, turn);
  return box;
}

function updateTurn(box, turn) {
  const { calls, a, bubble, meta } = box._parts;
  calls.replaceChildren(...(turn.calls || []).map(callNode));
  calls.hidden = !(turn.calls || []).length;
  const notes = [];
  if (turn.error) {
    a.className = 'msg err';
    bubble.className = 'bubble';
    bubble.textContent = `这一轮出错了，没拿到回答：${turn.error}`;
  } else if (turn.answer) {
    a.className = 'msg bot';
    bubble.className = 'bubble md';
    bubble.innerHTML = md(turn.answer);
    if (turn.tokens != null) notes.push(`本轮 ${turn.tokens.toLocaleString('en-US')} tokens`);
    if (turn.late_stop) notes.unshift('你点了停止，但那一刻答案已经生成完了，这一轮照常算完成');
  } else if (turn.stopped) {  // 用户点了停止：这一轮没有回答（和"出错"分开显示，用虚线框、字变淡）
    a.className = 'msg bot';
    bubble.className = 'bubble stopped';
    const n = (turn.calls || []).length;
    bubble.textContent = n ? `已停止。停止之前调用过 ${n} 次工具，已经改动过的文件不会自动还原。` : '已停止，这一轮没有调用任何工具。';
    if (turn.tokens > 0) notes.push(`停止前已用 ${turn.tokens.toLocaleString('en-US')} tokens`);
  } else {  // 还在处理：转圈 + 停止按钮
    a.className = 'msg bot';
    bubble.className = 'bubble thinking';
    const label = el('span', 'think-label', turn.waiting || '思考中');
    const stop = el('button', 'btn-stop', '停止');
    stop.type = 'button';
    stop.title = '让 Agent 停下这一轮（正在执行的工具会先跑完）';
    stop.addEventListener('click', () => requestStop(stop, label));
    bubble.replaceChildren(el('span', 'spinner'), label, el('span', 'think-sec'), stop);
    tick();
  }
  if (turn.trimmed > 0) notes.push(`历史太长，这次只带了最近的消息（省略 ${turn.trimmed} 条）`);
  meta.textContent = notes.join(' · ');
  meta.hidden = !notes.length;
}

let stopSent = false;  // 这一轮的"停止"已经发给服务端了：按钮不用连点

async function requestStop(btn, label) {
  if (stopSent) return;
  stopSent = true;
  btn.disabled = true;
  label.dataset.stopping = '1';
  label.textContent = '正在停止…';
  try {
    await post('/api/cancel', {});
  } catch (e) {
    stopSent = false;
    delete label.dataset.stopping;
    btn.disabled = false;
    toast(e.message);
  }
}

// 处理期间实时画工具进度：正在跑的工具高亮，跑完的变淡；气泡上的字跟着换成"正在调用 xx"
function renderProgress(progress) {
  const node = state.live;
  if (!node) return;
  const { calls, bubble } = node._parts;
  const stick = atBottom();  // 先记下：用户现在是不是停在最新这里（进度条一画出来，高度就变了，再量就不准了）
  calls.replaceChildren(...progress.map(callNode));
  calls.hidden = !progress.length;
  const label = bubble.querySelector('.think-label');
  if (label && !label.dataset.stopping) {
    const running = progress.find((c) => c.status === 'running');
    label.textContent = running ? `正在调用 ${running.name}…` : '思考中';
  }
  if (stick) scrollToBottom();  // 进度条插在气泡上面，会把气泡（连同「停止」按钮）顶出屏幕：本来就停在底部的，跟着贴到底；用户自己往上翻了的，不打扰
}

function startTimer() {
  state.startedAt = Date.now();
  state.timer = setInterval(tick, 100);
}
function stopTimer() {
  clearInterval(state.timer);
}
function tick() {
  const sec = `${((Date.now() - state.startedAt) / 1000).toFixed(1)}s`;
  document.querySelectorAll('.think-sec').forEach((n) => { n.textContent = sec; });
}

function setBusy(on) {
  const input = $('#input');
  input.disabled = on;
  $('#btn-send').disabled = on;
  input.placeholder = on ? 'Agent 正在处理，稍等…' : '输入你的问题，回车发送';
  if (!on) input.focus();
}

function hideWelcome() {
  $('#welcome').hidden = true;
}
function showWelcome() {
  $('#welcome').hidden = false;
}

async function send(text) {
  text = (text || '').trim();
  if (!text || state.busy) return;
  hideWelcome();
  state.busy = true;
  stopSent = false;
  const my = ++state.turnId;
  const node = buildTurn({ question: text, calls: [], answer: '', error: '' }, true);
  state.live = node;  // 处理中的这一轮：工具进度、停止按钮都画在它上面
  $('#feed').append(node);
  const input = $('#input');
  input.value = '';
  autosize();
  setBusy(true);
  startTimer();
  scrollToBottom();
  pollPending(my);
  let turn;
  let data;
  try {
    data = await post('/api/chat', { message: text, conversation: state.current || '' });
    turn = data.turn;
  } catch (e) {
    if (e.data && e.data.current) {  // 这个窗口以为的"当前对话"已经被另一个窗口切走了，服务端没发这句话
      state.live = null;
      state.busy = false;
      stopTimer();
      node.remove();
      applyHistory(e.data);  // 换成服务端说的最新状态
      setBusy(false);
      return toast(e.message);
    }
    turn = { question: text, calls: [], answer: '', error: e.message };
  }
  if (my !== state.turnId) return;
  state.live = null;
  state.turns.push(turn);
  updateTurn(node, turn);
  if (data) applyList(data);  // 第一句问题会成为标题、轮数也多了一轮：顺手更新历史列表
  state.busy = false;
  stopTimer();
  setBusy(false);
  scrollToBottom();
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Agent 处理期间反复去问"有没有要确认的卡片"；这一轮一结束就停。
// trustServer 为 true 时以服务端说的"还在处理吗"为准（页面刷新后接手上一轮时用）。
// 自己刚发出问题的那一轮不能以它为准：查询请求可能比问题先到，那一刻服务端还没开始处理，会答"没在处理"
async function pollPending(my, trustServer = false) {
  while (state.busy && my === state.turnId) {
    let data;
    try {
      data = await api('/api/pending?wait=15');  // 长轮询：最多等 15 秒，有卡片或这一轮结束时立刻返回
    } catch (e) {
      await sleep(500);  // 这次没问到，稍后再问；等发问题的那个请求有了结果，循环自然结束
      continue;
    }
    if (my !== state.turnId) return;  // 这是上一轮剩下的结果，丢掉
    renderPending(data.pending || []);
    renderProgress(data.progress || []);
    if (!data.busy) {
      if (trustServer) break;
      await sleep(200);  // 问题可能刚发出、服务端还没开始处理：稍等再问
    }
  }
  if (my === state.turnId) renderPending([]);
}

function renderPending(cards) {
  const dock = $('#dock');
  const wanted = new Set(cards.map((c) => c.id));
  dock.querySelectorAll('.card-confirm').forEach((n) => { if (!wanted.has(n.dataset.id)) n.remove(); });
  const drawn = new Set([...dock.querySelectorAll('.card-confirm')].map((n) => n.dataset.id));
  cards.forEach((c) => { if (!drawn.has(c.id)) dock.append(confirmCard(c)); });
  const showing = dock.children.length > 0;
  const changed = showing !== !dock.hidden;
  dock.hidden = !showing;
  $('.composer').hidden = showing;  // 有卡片没处理时，先不给输入新问题
  if (changed) scrollToBottom();  // 卡片出现或消失时对话区的高度变了，让最新的内容仍然露出来
}

function confirmCard(card) {
  const box = el('div', 'card-confirm' + (card.risky ? ' risky' : ''));
  box.dataset.id = card.id;
  const title = el('div', 'title');
  title.append(icon(card.risky ? 'alert' : 'pen'), el('span', null, `需要你确认：${card.action}`));
  const paths = el('ul', 'paths');
  card.lines.forEach((l) => paths.append(el('li', null, l)));
  const effect = el('div', 'effect');
  effect.append(el('b', null, '后果：'), document.createTextNode(card.effect));
  const actions = el('div', 'actions');
  const no = el('button', 'btn btn-ghost', '取消');
  const ok = el('button', 'btn ' + (card.risky ? 'btn-warn' : 'btn-primary'), '确认');
  no.type = ok.type = 'button';
  actions.append(no, ok);
  box.append(title, paths, effect, actions);
  no.addEventListener('click', () => answer(card.id, false, box));
  ok.addEventListener('click', () => answer(card.id, true, box));
  return box;
}

async function answer(id, ok, box) {
  box.querySelector('.actions').replaceChildren(el('div', 'answered', ok ? '已确认，继续处理…' : '已取消'));
  try {
    await post('/api/confirm', { id, ok });
  } catch (e) {
    toast(e.message);
  }
}

async function clearChat() {
  if (state.busy) return toast('还在处理中，等这一轮结束再清空');
  try {
    applyHistory(await post('/api/clear', {}));
  } catch (e) {
    return toast(e.message);
  }
  toast('已清空当前对话，重新开始');
}

// ─────────────── 多对话：新建 / 切换 / 删除 ───────────────
function applyList(data) {
  state.conversations = data.conversations || [];
  state.current = data.current;
  renderList();
}

// 切换对话、清空、页面刚打开时用：当前对话的轮次和历史列表一起换成服务端给的最新状态
function applyHistory(data) {
  state.turnId += 1;  // 之前那一轮剩下的查询结果全部作废
  state.live = null;
  state.turns = data.turns;
  applyList(data);
  renderFeed();
  renderPending([]);
  scrollToBottom(true);  // 一打开 / 一切换就停在最新那句（以前会停在顶部，要再发一句话才滚到底）
}

function renderFeed() {
  const feed = $('#feed');
  feed.replaceChildren();
  if (!state.turns.length) return showWelcome();
  hideWelcome();
  state.turns.forEach((t, i) => {
    const node = buildTurn(t, false);
    node.style.setProperty('--i', Math.min(i, 5));
    feed.append(node);
  });
}

function renderList() {
  $('#conv-list').replaceChildren(...state.conversations.map((c, i) => {
    const node = convNode(c);
    node.style.setProperty('--i', Math.min(i, 8));
    return node;
  }));
}

function convNode(conv) {
  const li = el('li', 'conv' + (conv.id === state.current ? ' active' : '') + (conv.count ? '' : ' untitled'));
  const main = el('button', 'conv-main');
  main.type = 'button';
  main.title = conv.title;  // 标题太长被截断时，悬停能看到完整的
  main.append(el('span', 'conv-title', conv.title), el('span', 'conv-meta', `${conv.count} 轮 · ${fmtTime(conv.updated)}`));
  const del = el('button', 'conv-del');
  del.type = 'button';
  del.title = '删除这段对话';
  del.append(icon('x'));
  li.append(main, del);
  main.addEventListener('click', () => switchTo(conv.id));
  del.addEventListener('click', () => armDelete(li, del, conv.id));
  return li;
}

// 删除分两步：点一下 × 只是变成「确认删除？」（3.5 秒内再点才真删），不用浏览器原生弹窗
function armDelete(li, del, id) {
  if (state.busy) return toast('还在处理中，等这一轮结束再删除');
  if (!li.classList.contains('confirm-del')) {
    li.classList.add('confirm-del');
    del.textContent = '确认删除？';
    del.title = '再点一次就删掉，删了找不回来';
    li._timer = setTimeout(() => disarm(li, del), 3500);
    return;
  }
  clearTimeout(li._timer);
  deleteConversation(id);
}
function disarm(li, del) {
  li.classList.remove('confirm-del');
  del.replaceChildren(icon('x'));
  del.title = '删除这段对话';
}

async function switchTo(id) {
  if (id === state.current) return closePanels();
  if (state.busy) return toast('还在处理中，等这一轮结束再切换');
  try {
    applyHistory(await post('/api/conversations/switch', { id }));
  } catch (e) {
    return toast(e.message);
  }
  closePanels();
  $('#input').focus();
}

async function newConversation() {
  if (state.busy) return toast('还在处理中，等这一轮结束再新建');
  try {
    applyHistory(await post('/api/conversations', {}));
  } catch (e) {
    return toast(e.message);
  }
  closePanels();
  $('#input').focus();
}

async function deleteConversation(id) {
  const wasCurrent = id === state.current;
  try {
    const data = await post('/api/conversations/delete', { id });
    wasCurrent ? applyHistory(data) : applyList(data);  // 删的不是当前这段：对话区不用重画
  } catch (e) {
    return toast(e.message);
  }
  toast(wasCurrent ? '已删除，切到了最近聊过的一段' : '已删除这段对话');
}

function fmtTime(ts) {
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return d.toDateString() === new Date().toDateString() ? `今天 ${hm}` : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
}

function autosize() {
  const input = $('#input');
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, 160)}px`;
}

// ─────────────── 设置抽屉 ───────────────
function readForm() {
  return { model: $('#f-model').value.trim(), base_url: $('#f-url').value.trim(), api_key: $('#f-key').value.trim() };
}

function buildPresets() {
  const wrap = $('#presets');
  PRESETS.concat([{ name: '自定义' }]).forEach((p) => {
    const chip = el('button', 'chip', p.name);
    chip.type = 'button';
    chip.dataset.name = p.name;
    chip.addEventListener('click', () => {
      if (p.base_url) {
        $('#f-url').value = p.base_url;
        $('#f-model').value = p.model;
      }
      markPreset();
      hideResult();
    });
    wrap.append(chip);
  });
}

function markPreset() {
  const url = $('#f-url').value.trim().replace(/\/+$/, '');
  const hit = PRESETS.find((p) => p.base_url === url);
  const name = hit ? hit.name : '自定义';
  $('#presets').querySelectorAll('.chip').forEach((chip) => chip.classList.toggle('active', chip.dataset.name === name));
}

// ─────────────── 抽屉：右边是模型设置，左边是历史对话，共用一层遮罩 ───────────────
function openPanel(sel) {
  closePanels();
  $(sel).classList.add('open');
  $(sel).setAttribute('aria-hidden', 'false');
  $('#scrim').classList.add('show');
}
function closePanels() {
  document.querySelectorAll('.drawer').forEach((d) => {
    d.classList.remove('open');
    d.setAttribute('aria-hidden', 'true');
  });
  $('#scrim').classList.remove('show');
}

function openDrawer() {
  openPanel('#drawer');
  loadSettings();
}
function openHistory() {
  renderList();
  openPanel('#history');
}

async function loadSettings() {
  try {
    const s = await api('/api/settings');
    $('#f-model').value = s.model;
    $('#f-url').value = s.base_url;
    const key = $('#f-key');
    key.value = '';
    key.type = 'password';
    key.placeholder = s.key_masked ? `已保存 ${s.key_masked}，不改就留空` : '还没有密钥，粘贴进来';
    $('#env-hint').textContent = `保存后写回 ${s.env_file}，网页马上生效；终端版下次启动也会用新模型。密钥只存在这个文件里。`;
    markPreset();
    hideResult();
  } catch (e) {
    toast(e.message);
  }
}

function showResult(ok, text) {
  const box = $('#test-result');
  box.hidden = false;
  box.className = `result ${ok ? 'ok' : 'bad'}`;
  box.textContent = text;
}
function hideResult() {
  const box = $('#test-result');
  box.hidden = true;
  box.textContent = '';
}

async function saveSettings() {
  const form = readForm();
  if (!form.model || !form.base_url) return toast('模型名和接口地址都要填');
  const btn = $('#btn-save');
  btn.disabled = true;
  try {
    await post('/api/settings', form);
    toast(`已保存，现在用的是 ${form.model}`);
    closePanels();
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false;
  }
}

async function testSettings() {
  const form = readForm();
  if (!form.model || !form.base_url) return showResult(false, '模型名和接口地址都要先填好');
  const btn = $('#btn-test');
  btn.disabled = true;
  btn.textContent = '测试中…';
  try {
    const r = await post('/api/settings/test', form);
    showResult(r.ok, r.ok ? `连接成功，模型回复：${r.reply}` : `连不上：${r.error}`);
  } catch (e) {
    showResult(false, e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = '测试连接';
  }
}

// ─────────────── 启动 ───────────────
async function init() {
  let data;
  try {
    data = await api('/api/history');
  } catch (e) {
    return toast(`连不上小服务：${e.message}`);
  }
  if (data.busy) {
    // 打开页面的那一刻上一轮还没处理完（比如处理途中刷新了页面）：先转着圈等它结束，期间照样能收到确认卡片、看进度、点停止
    hideWelcome();
    state.busy = true;
    stopSent = false;
    const my = ++state.turnId;
    const node = buildTurn({ question: '', calls: [], answer: '', error: '', waiting: '上一轮还在处理，等它结束…' }, true);
    node.classList.add('ghost');
    state.live = node;
    $('#feed').append(node);
    setBusy(true);
    startTimer();
    await pollPending(my, true);
    state.busy = false;
    state.live = null;
    stopTimer();
    setBusy(false);
    node.remove();
    return init();
  }
  applyHistory(data);
  $('#input').focus();
}

const input = $('#input');
input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {  // isComposing：中文输入法选字时按的回车不算发送
    e.preventDefault();
    send(input.value);
  }
});
input.addEventListener('input', autosize);
$('#btn-send').addEventListener('click', () => send(input.value));
$('#btn-clear').addEventListener('click', clearChat);
$('#btn-settings').addEventListener('click', openDrawer);
$('#btn-close').addEventListener('click', closePanels);
$('#btn-new').addEventListener('click', newConversation);
$('#btn-history').addEventListener('click', openHistory);
$('#btn-history-close').addEventListener('click', closePanels);
$('#scrim').addEventListener('click', closePanels);
$('#btn-eye').addEventListener('click', () => {
  const key = $('#f-key');
  key.type = key.type === 'password' ? 'text' : 'password';
});
$('#f-url').addEventListener('input', markPreset);
$('#btn-save').addEventListener('click', saveSettings);
$('#btn-test').addEventListener('click', testSettings);
document.querySelectorAll('.sample').forEach((b) => b.addEventListener('click', () => send(b.dataset.q)));
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closePanels();
});

buildPresets();
init();
