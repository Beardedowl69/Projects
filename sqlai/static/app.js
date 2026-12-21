/* SQLAI — фронтенд: чат, артефакты (SQL / таблица / график), подключения,
   настройки, остановка генерации, живые размышления модели, предпросмотр таблиц */

const state = {
  settings: null,
  models: [],
  conns: [],
  activeId: null,
  schema: null,
  history: [],
  busy: false,
  controller: null,
  reqId: null,
  previewTable: null,
  previewData: null,
  currentChatId: null,
  chats: [],
  streamTimer: null,
  msgStart: 0,
};

const chatEl = document.getElementById('chat');
const composer = document.getElementById('composer');
const input = document.getElementById('input');
const btnSend = document.getElementById('btnSend');

/* ---------- утилиты ---------- */

let toastTimer = null;
function toast(text){
  const t = document.getElementById('toast');
  t.textContent = text;
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 3500);
}

function escapeHtml(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function fmtNum(v){
  if(typeof v === 'number' && Number.isFinite(v)){
    if(Number.isInteger(v) && Math.abs(v) < 1e15) return v.toLocaleString('ru-RU');
    return v.toLocaleString('ru-RU', { maximumFractionDigits: 3 });
  }
  return v;
}

/* ---------- статус, индикатор Ollama и статус-бар ---------- */

async function loadStatus(){
  try{
    const res = await fetch('/api/status');
    const s = await res.json();
    state.settings = s.settings;
    state.models = s.models || [];
    state.conns = s.connections || [];
    state.activeId = s.active;
    document.getElementById('modelBadge').textContent = 'модель: ' + (s.settings.model || '—');
    renderOllamaStatus(s);
    renderConnections();
    if(state.activeId){
      const c = state.conns.find(x => x.id === state.activeId);
      document.getElementById('dbBadge').textContent = c ? c.name : 'База не подключена';
      document.getElementById('schemaBlock').hidden = false;
      if(!state.schema) loadSchema();
    } else {
      document.getElementById('dbBadge').textContent = 'База не подключена';
      document.getElementById('schemaBlock').hidden = true;
    }
    loadChats();
  }catch(e){
    renderOllamaStatus({ ollama_state: 'down', ollama_error: 'Сервер приложения недоступен' });
  }
}

function renderOllamaStatus(s){
  const st = s.ollama_state || (s.ollama_ok ? 'ok' : 'down');
  const fs = document.getElementById('ollamaStatus');
  const badgeText = document.getElementById('ollamaBadgeText');
  let cls = 'side-footer', badgeCls = 'ollama-badge', text;
  if(st === 'ok'){
    cls += ' ok'; badgeCls += ' ok';
    text = 'Ollama: подключена (' + (s.models ? s.models.length : state.models.length) + ' моделей)';
    badgeText.textContent = 'Ollama';
  } else if(st === 'starting'){
    cls += ' start'; badgeCls += ' start';
    text = 'Ollama: запускается...';
    badgeText.textContent = 'Ollama запускается';
  } else {
    cls += ' err'; badgeCls += ' err';
    text = 'Ollama недоступна — ' + (s.ollama_error || 'проверьте, что она запущена');
    badgeText.textContent = 'Ollama нет связи';
  }
  fs.className = cls;
  fs.innerHTML = '<span class="ollama-dot"></span>' + escapeHtml(text);
  const badge = document.getElementById('ollamaBadge');
  badge.className = badgeCls;
  badge.querySelector('.ollama-dot').className = 'ollama-dot';
}

/* ---------- подключения в сайдбаре ---------- */

function renderConnections(){
  const ul = document.getElementById('connList');
  ul.innerHTML = '';
  state.conns.forEach(c => {
    const li = document.createElement('li');
    if(c.id === state.activeId) li.classList.add('active');
    li.innerHTML = '<span class="conn-name">' + escapeHtml(c.name) + '</span>' +
      '<span class="conn-kind">' + escapeHtml(c.kind) + '</span>' +
      (c.id === state.activeId ? '<button class="btn btn-danger btn-sm del-btn">×</button>' : '');
    li.querySelector('.conn-name').title = c.params_hint || c.name;
    li.addEventListener('click', e => {
      if(e.target.closest('.del-btn')) return;
      activateConn(c.id);
    });
    const del = li.querySelector('.del-btn');
    if(del) del.addEventListener('click', () => deleteConn(c.id));
    ul.appendChild(li);
  });
}

async function activateConn(id){
  await fetch('/api/connections/' + id + '/activate', { method: 'POST' });
  state.schema = null;
  state.history = [];
  state.currentChatId = null;
  await loadStatus();
}

async function deleteConn(id){
  if(!confirm('Удалить подключение?')) return;
  await fetch('/api/connections/' + id, { method: 'DELETE' });
  state.schema = null;
  await loadStatus();
}

/* ---------- схема, предпросмотр таблиц и анализ ---------- */

async function loadSchema(){
  if(!state.activeId) return;
  try{
    const res = await fetch('/api/connections/' + state.activeId + '/schema');
    const data = await res.json();
    if(!res.ok) throw new Error(data.error || 'Ошибка загрузки схемы');
    state.schema = data.tables;
    renderSchema();
  }catch(e){ toast(e.message); }
}

function renderSchema(){
  const ul = document.getElementById('schemaList');
  ul.innerHTML = '';
  (state.schema || []).forEach(t => {
    const li = document.createElement('li');
    li.title = 'Предпросмотр таблицы ' + t.name;
    li.innerHTML = '<div class="schema-table"><b>' + escapeHtml(t.name) + '</b>' +
      '<span class="conn-kind">' + t.row_count.toLocaleString('ru-RU') + '</span></div>' +
      '<div class="schema-cols">' + escapeHtml(t.columns.join(', ')) + '</div>';
    li.addEventListener('click', () => openTablePreview(t.name));
    ul.appendChild(li);
  });
}

async function openTablePreview(name){
  if(!state.activeId) return;
  state.previewTable = name;
  document.getElementById('tblTitle').textContent = name;
  document.getElementById('tblMeta').textContent = 'Загрузка...';
  document.getElementById('tblLimit').value = '50';
  document.getElementById('tblBody').innerHTML = '';
  openModal('tableModal');
  await loadTablePreview(name, 50);
}

async function loadTablePreview(name, limit){
  document.getElementById('tblMeta').textContent = 'Загрузка...';
  try{
    const res = await fetch('/api/connections/' + state.activeId +
      '/table/' + encodeURIComponent(name) + '?limit=' + limit);
    const data = await res.json();
    if(!res.ok) throw new Error(data.error || 'Ошибка загрузки таблицы');
    const total = data.row_count !== null && data.row_count !== undefined
      ? data.row_count.toLocaleString('ru-RU') : '—';
    document.getElementById('tblMeta').textContent =
      'Всего строк: ' + total + ' · показано: ' + data.table.rows.length +
      (data.table.truncated ? ' (первые)' : '');
    state.previewData = data.table;
    renderTableInto(document.getElementById('tblBody'), data.table);
  }catch(e){
    document.getElementById('tblMeta').textContent = 'Ошибка: ' + e.message;
  }
}

async function analyzeDb(auto){
  const id = state.activeId;
  if(!id) return;
  const btn = document.getElementById('btnAnalyze');
  const box = document.getElementById('analysisBox');
  const text = document.getElementById('analysisText');
  btn.disabled = true; btn.textContent = 'Анализ...';
  box.hidden = false;
  text.hidden = false;
  document.getElementById('btnCollapseAnalysis').textContent = 'Свернуть';
  text.textContent = 'Модель изучает структуру базы (может занять минуту)...';
  try{
    const res = await fetch('/api/connections/' + id + '/analyze', { method: 'POST' });
    const data = await res.json();
    if(!res.ok) throw new Error(data.error || 'Ошибка анализа');
    text.textContent = data.analysis;
  }catch(e){
    text.textContent = 'Ошибка анализа: ' + e.message;
    if(auto) toast('Анализ не удался: ' + e.message);
  }
  btn.disabled = false; btn.textContent = 'Анализ LLM';
}

/* ---------- сессии чатов ---------- */

async function loadChats(){
  const block = document.getElementById('chatsBlock');
  if(!state.activeId){ block.hidden = true; return; }
  block.hidden = false;
  try{
    const res = await fetch('/api/chats?connection_id=' + encodeURIComponent(state.activeId));
    const data = await res.json();
    state.chats = data.chats || [];
  }catch(e){ state.chats = []; }
  renderChatList();
}

function renderChatList(){
  const ul = document.getElementById('chatList');
  ul.innerHTML = '';
  if(!state.chats || !state.chats.length){
    ul.innerHTML = '<div class="muted small" style="padding:2px;">Пока нет сохранённых чатов</div>';
    return;
  }
  state.chats.forEach(c => {
    const li = document.createElement('li');
    if(c.id === state.currentChatId) li.classList.add('active');
    li.innerHTML = '<div class="chat-item"><span class="chat-title">' + escapeHtml(c.title || 'Без названия') +
      '</span><span class="chat-time">' + escapeHtml((c.updated_at || '').slice(5, 16).replace('T', ' ')) +
      '</span><button class="btn btn-danger btn-sm del-btn" title="Удалить сессию">×</button></div>';
    li.title = c.title || '';
    li.querySelector('.del-btn').addEventListener('click', () => deleteChat(c.id));
    li.addEventListener('click', e => {
      if(e.target.closest('.del-btn')) return;
      openChat(c.id);
    });
    ul.appendChild(li);
  });
}

async function openChat(id){
  if(state.busy){ toast('Дождитесь завершения ответа модели'); return; }
  try{
    const res = await fetch('/api/chats/' + id);
    const data = await res.json();
    if(!res.ok) throw new Error(data.error || 'Ошибка загрузки сессии');
    state.currentChatId = id;
    state.history = [];
    chatEl.querySelectorAll('.msg').forEach(m => m.remove());
    document.getElementById('welcome').hidden = true;
    (data.messages || []).forEach(m => {
      if(m.role === 'user'){
        addMessage('msg-user', escapeHtml(m.text || ''));
        state.history.push({ role: 'user', content: m.text || '' });
      } else if(m.final){
        const el = addMessage('msg-ai', '');
        renderFinal(el, m.final);
        renderMeta(el, m.final.meta);
      }
    });
    renderChatList();
    chatEl.scrollTop = chatEl.scrollHeight;
  }catch(e){ toast(e.message); }
}

function newChat(){
  if(state.busy){ toast('Дождитесь завершения ответа модели'); return; }
  state.currentChatId = null;
  state.history = [];
  chatEl.querySelectorAll('.msg').forEach(m => m.remove());
  document.getElementById('welcome').hidden = false;
  renderChatList();
}

async function deleteChat(id){
  if(state.busy){ toast('Дождитесь завершения ответа модели'); return; }
  if(!confirm('Удалить эту сессию чата?')) return;
  await fetch('/api/chats/' + id + '?connection_id=' + encodeURIComponent(state.activeId),
    { method: 'DELETE' });
  if(state.currentChatId === id) newChat();
  await loadChats();
}

/* ---------- экспорт таблиц и графиков ---------- */

function stamp(){
  const d = new Date();
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '_' +
    p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
}

async function exportTable(table, fmt, name){
  if(!table || !table.rows || !table.rows.length){ toast('Нет данных для экспорта'); return; }
  try{
    const res = await fetch('/api/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ format: fmt, columns: table.columns, rows: table.rows,
                             name: (name || 'sqlai_export') })
    });
    if(!res.ok){
      const e = await res.json().catch(() => ({}));
      throw new Error(e.error || 'Ошибка экспорта');
    }
    const blob = await res.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (name || 'sqlai_export') + '.' + fmt;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
  }catch(e){ toast(e.message); }
}

/* ---------- графики ---------- */

function renderChart(el, chart){
  if(!window.Chart){
    el.innerHTML += '<div class="muted">Библиотека графиков не загрузилась (нет доступа к CDN) — график недоступен офлайн.</div>';
    return;
  }
  const wrap = document.createElement('div');
  wrap.innerHTML = '<div class="chart-title">' + escapeHtml(chart.title || '') + '</div>' +
    '<div class="chart-wrap"><canvas></canvas></div>' +
    '<div class="art-toolbar"><button class="btn btn-ghost btn-sm dl-png">Скачать PNG</button></div>';
  el.appendChild(wrap);
  const t = chart.type;
  const isPie = t === 'pie' || t === 'doughnut';
  const palette = ['#4f8cff','#41c9a4','#f0a35e','#e06c9f','#9d7bff','#5ec2e8','#c9d15e','#e0705e','#7fa0c9','#a3e06c','#c95e7c','#5ec9c0'];
  new Chart(wrap.querySelector('canvas'), {
    type: t === 'hbar' ? 'bar' : t,
    data: {
      labels: chart.labels,
      datasets: chart.datasets.map((d, i) => ({
        label: d.label,
        data: d.data,
        backgroundColor: isPie ? palette : (t === 'line' ? 'rgba(79,140,255,0.18)' : palette[i % palette.length]),
        borderColor: t === 'line' ? '#4f8cff' : (isPie ? '#10151d' : undefined),
        fill: t === 'line',
        tension: 0.3,
        borderWidth: isPie ? 2 : 0,
        pointBackgroundColor: '#4f8cff'
      }))
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          display: chart.datasets.length > 1 || isPie,
          labels: { color: '#e3e7f5', boxWidth: 12 }
        }
      },
      scales: isPie ? {} : {
        x: { ticks: { color: '#8b97ab', maxRotation: 45 }, grid: { color: 'rgba(255,255,255,0.06)' } },
        y: { ticks: { color: '#8b97ab' }, grid: { color: 'rgba(255,255,255,0.06)' }, beginAtZero: true },
        ...(t === 'hbar' ? { indexAxis: 'y' } : {})
      }
    }
  });
  const cv = wrap.querySelector('canvas');
  wrap.querySelector('.dl-png').addEventListener('click', () => {
    const out = document.createElement('canvas');
    out.width = cv.width;
    out.height = cv.height;
    const ctx = out.getContext('2d');
    ctx.fillStyle = '#10151d';
    ctx.fillRect(0, 0, out.width, out.height);
    ctx.drawImage(cv, 0, 0);
    const a = document.createElement('a');
    a.download = 'sqlai_chart_' + stamp() + '.png';
    a.href = out.toDataURL('image/png');
    a.click();
  });
}

/* ---------- сообщения чата ---------- */

function addMessage(cls, html){
  const div = document.createElement('div');
  div.className = 'msg ' + cls;
  div.innerHTML = html;
  chatEl.appendChild(div);
  chatEl.scrollTop = chatEl.scrollHeight;
  return div;
}

function renderTableInto(el, table){
  el.innerHTML = '';
  if(!table.rows.length){
    el.innerHTML = '<div class="muted">Таблица пуста.</div>';
    return;
  }
  const wrap = document.createElement('div'); wrap.className = 'table-wrap';
  const tab = document.createElement('table');
  tab.innerHTML = '<thead><tr>' + table.columns.map(c => '<th>' + escapeHtml(c) + '</th>').join('') + '</tr></thead>';
  const tb = document.createElement('tbody');
  table.rows.forEach(r => {
    const tr = document.createElement('tr');
    tr.innerHTML = r.map(v => '<td>' + escapeHtml(v === null ? '—' : fmtNum(v)) + '</td>').join('');
    tb.appendChild(tr);
  });
  tab.appendChild(tb); wrap.appendChild(tab); el.appendChild(wrap);
}

function renderTable(el, table){
  const head = document.createElement('div');
  head.innerHTML = '<div class="art-title"><span>Результат запроса</span><span class="tbl-actions">' +
    '<button class="btn btn-ghost btn-sm dl-csv">CSV</button>' +
    '<button class="btn btn-ghost btn-sm dl-xlsx">XLSX</button></span></div>' +
    (table.truncated ? '<div class="muted small">Показаны первые ' + table.rows.length + ' строк.</div>' : '');
  renderTableInto(el, table);
  // renderTableInto перезаписывает содержимое el — вставляем шапку с кнопками перед таблицей
  const wrapEl = el.querySelector('.table-wrap');
  if(wrapEl) el.insertBefore(head, wrapEl); else el.appendChild(head);
  const name = 'sqlai_' + stamp();
  head.querySelector('.dl-csv').addEventListener('click', () => exportTable(table, 'csv', name));
  head.querySelector('.dl-xlsx').addEventListener('click', () => exportTable(table, 'xlsx', name));
}

/* ---------- метрики ответа: время и скорость генерации ---------- */

function renderMeta(el, meta){
  if(!meta) return;
  const parts = ['Ответ за ' + Number(meta.elapsed_s || 0).toFixed(1) + ' с'];
  if(meta.tokens) parts.push(meta.tokens.toLocaleString('ru-RU') + ' токенов');
  if(meta.tps) parts.push(meta.tps.toFixed(1) + ' ток/с');
  const d = document.createElement('div');
  d.className = 'meta-line';
  d.textContent = parts.join(' · ');
  el.appendChild(d);
}

function renderSqlArt(el, sql){
  const card = document.createElement('div'); card.className = 'art-card';
  card.innerHTML = '<div class="art-title"><span>SQL-запрос</span>' +
    '<button class="btn btn-ghost btn-sm copy-btn">Копировать</button></div>' +
    '<pre class="sql-code">' + escapeHtml(sql) + '</pre>';
  card.querySelector('.copy-btn').addEventListener('click', () => {
    navigator.clipboard.writeText(sql).then(() => {
      const b = card.querySelector('.copy-btn'); b.textContent = 'Скопировано';
      setTimeout(() => b.textContent = 'Копировать', 1500);
    });
  });
  el.appendChild(card);
}

function renderThink(el, reasoning, open){
  if(!reasoning) return;
  let d = el.querySelector('.think-details');
  if(!d){
    d = document.createElement('details'); d.className = 'think-details';
    d.innerHTML = '<summary>Размышления модели</summary><div class="think-body"></div>';
    el.appendChild(d);
  }
  d.querySelector('.think-body').textContent = reasoning;
  if(open) d.open = true;
}

function renderFinal(el, a){
  if(a.kind === 'stopped'){
    el.innerHTML = '<div class="art-card art-stopped">' + escapeHtml(a.message || 'Генерация остановлена.') + '</div>';
    return;
  }
  if(a.kind === 'text'){
    el.innerHTML = '';
    renderThink(el, a.reasoning, false);
    const t = document.createElement('div');
    t.className = 'msg-text';
    t.textContent = a.text || '';
    el.appendChild(t);
    state.history.push({ role: 'assistant', content: (a.text || '').slice(0, 500) });
    return;
  }
  if(a.kind === 'guard'){
    el.innerHTML = '';
    renderSqlArt(el, a.sql);
    el.innerHTML += '<div class="art-card art-guard">Защита: ' + escapeHtml(a.message) +
      ' Приложение работает только в режиме чтения — изменения данных запрещены.</div>';
    renderThink(el, a.reasoning, false);
    state.history.push({ role: 'assistant', content: 'SQL (заблокирован защитой): ' + a.sql });
    return;
  }
  if(a.kind === 'sql_error'){
    el.innerHTML = '';
    renderSqlArt(el, a.sql);
    el.innerHTML += '<div class="art-card art-error">' + escapeHtml(a.message) + '</div>';
    renderThink(el, a.reasoning, false);
    state.history.push({ role: 'assistant', content: 'SQL (ошибка выполнения): ' + a.sql });
    return;
  }
  el.innerHTML = '';
  renderThink(el, a.reasoning, false);
  renderSqlArt(el, a.sql);
  if(a.explanation){
    const c = document.createElement('div'); c.className = 'art-card';
    c.innerHTML = '<div class="art-title">Почему такой запрос</div><div>' + escapeHtml(a.explanation) + '</div>';
    el.appendChild(c);
  }
  const tbl = document.createElement('div'); tbl.className = 'art-card';
  renderTable(tbl, a.table);
  el.appendChild(tbl);
  if(a.table_note){
    const c = document.createElement('div'); c.className = 'art-card';
    c.innerHTML = '<div class="art-title">Что видно в таблице</div><div>' + escapeHtml(a.table_note) + '</div>';
    el.appendChild(c);
  }
  if(a.chart && a.chart.datasets && a.chart.datasets.length){
    const c = document.createElement('div'); c.className = 'art-card';
    renderChart(c, a.chart);
    el.appendChild(c);
  }
  state.history.push({ role: 'assistant', content: 'SQL-запрос: ' + a.sql });
}

/* ---------- остановка генерации ---------- */

function stopGeneration(){
  if(!state.busy) return;
  const rid = state.reqId;
  if(rid){
    fetch('/api/chat/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ req_id: rid })
    }).catch(() => {});
  }
  if(state.controller) state.controller.abort();
}

/* ---------- отправка сообщения ---------- */

async function send(text){
  text = (text || '').trim();
  if(state.busy || !text) return;
  if(!state.activeId){ toast('Сначала подключите базу данных'); return; }
  state.busy = true;
  state.reqId = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now());
  state.controller = new AbortController();
  btnSend.textContent = 'Остановить';
  btnSend.classList.add('btn-stop');
  document.getElementById('welcome').hidden = true;
  addMessage('msg-user', escapeHtml(text));
  state.history.push({ role: 'user', content: text });
  const msgEl = addMessage('msg-ai',
    '<div class="typing">Обдумываю запрос<span class="dots"><i></i><i></i><i></i></span></div>');
  state.msgStart = performance.now();
  const timerEl = document.createElement('div');
  timerEl.className = 'msg-timer';
  timerEl.textContent = '0.0 с';
  msgEl.appendChild(timerEl);
  if(state.streamTimer) clearInterval(state.streamTimer);
  state.streamTimer = setInterval(() => {
    timerEl.textContent = ((performance.now() - state.msgStart) / 1000).toFixed(1) + ' с';
  }, 100);

  let content = '';
  let thinkBuf = '';
  let thinkEl = null;

  try{
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text, history: state.history.slice(-10),
                             req_id: state.reqId, connection_id: state.activeId,
                             chat_id: state.currentChatId }),
      signal: state.controller.signal
    });
    if(!res.ok || !res.body){
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || ('HTTP ' + res.status));
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    while(true){
      const { done, value } = await reader.read();
      if(done) break;
      buf += dec.decode(value, { stream: true });
      let idx;
      while((idx = buf.indexOf('\n\n')) !== -1){
        const line = buf.slice(0, idx).trim();
        buf = buf.slice(idx + 2);
        if(!line.startsWith('data:')) continue;
        let ev; try{ ev = JSON.parse(line.slice(5)); }catch(e){ continue; }
        if(ev.t === 'token'){
          content += ev.v;
          let s = msgEl.querySelector('.stream-status');
          if(!s){
            msgEl.innerHTML = '';
            s = document.createElement('div'); s.className = 'stream-status muted small';
            msgEl.appendChild(s);
            if(thinkEl) msgEl.appendChild(thinkEl);
          }
          msgEl.appendChild(timerEl);
          s.textContent = 'Ответ: ' + content.slice(-160);
        } else if(ev.t === 'chat'){
          state.currentChatId = ev.v.chat_id;
          loadChats();
        } else if(ev.t === 'think'){
          thinkBuf += ev.v;
          if(!thinkEl && thinkBuf.trim()){
            const s = msgEl.querySelector('.stream-status');
            msgEl.innerHTML = '';
            thinkEl = document.createElement('details'); thinkEl.className = 'think-details';
            thinkEl.open = true;
            thinkEl.innerHTML = '<summary>Размышления модели</summary><div class="think-body"></div>';
            msgEl.appendChild(thinkEl);
            if(s) msgEl.appendChild(s);
          }
          if(thinkEl) thinkEl.querySelector('.think-body').textContent = thinkBuf;
        } else if(ev.t === 'status'){
          msgEl.innerHTML = '<div class="typing">' + escapeHtml(ev.v) +
            '<span class="dots"><i></i><i></i><i></i></span></div>';
          if(thinkEl) msgEl.appendChild(thinkEl);
          msgEl.appendChild(timerEl);
        } else if(ev.t === 'final'){
          clearInterval(state.streamTimer);
          if(thinkEl && ev.v && ev.v.reasoning){
            // размышления пришли потоком — оставляем блок, обновляем текст
            ev.v.reasoning = thinkBuf + (ev.v.reasoning || '');
          }
          renderFinal(msgEl, ev.v);
          renderMeta(msgEl, ev.v && ev.v.meta);
          if(thinkEl){
            const d = msgEl.querySelector('.think-details');
            if(d) d.open = true;
          }
        } else if(ev.t === 'error'){
          clearInterval(state.streamTimer);
          msgEl.innerHTML = '<div class="art-card art-error">' + escapeHtml(ev.v) + '</div>';
        }
        chatEl.scrollTop = chatEl.scrollHeight;
      }
    }
    if(!msgEl.querySelector('.art-card') && !msgEl.querySelector('.msg-text') && !msgEl.querySelector('.think-details')){
      const leftover = msgEl.querySelector('.stream-status');
      if(leftover){
        msgEl.innerHTML = '<div class="art-card art-error">Ответ модели не был сформирован полностью. Проверьте настройки модели и лимит токенов.</div>';
      }
    }
  }catch(e){
    if(e && e.name === 'AbortError'){
      msgEl.innerHTML = '<div class="art-card art-stopped">Генерация остановлена по запросу пользователя.</div>';
      state.history.pop();
    } else {
      msgEl.innerHTML = '<div class="art-card art-error">' + escapeHtml(e.message || 'Ошибка соединения') + '</div>';
    }
  }
  if(state.streamTimer) clearInterval(state.streamTimer);
  state.streamTimer = null;
  state.busy = false;
  state.controller = null;
  state.reqId = null;
  btnSend.textContent = 'Отправить';
  btnSend.classList.remove('btn-stop');
  chatEl.scrollTop = chatEl.scrollHeight;
}

/* ---------- модальные окна ---------- */

function openModal(id){ document.getElementById(id).classList.remove('hidden'); }
function closeModal(id){ document.getElementById(id).classList.add('hidden'); }

function showConnTab(kind){
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.kind === kind));
  // активны только поля выбранного типа, остальные мьются
  document.querySelectorAll('#connModal [data-kinds]').forEach(el => {
    const on = el.dataset.kinds.split(' ').includes(kind);
    el.querySelectorAll('input, button').forEach(inp => inp.disabled = !on);
    el.classList.toggle('field-off', !on);
  });
  if(kind === 'sqlite' && !document.getElementById('sqlitePath').value){
    document.getElementById('sqlitePath').value = 'ironstore.db';
  }
  const port = document.getElementById('portCommon');
  const user = document.getElementById('userCommon');
  if(kind === 'postgres' && (!port.value || port.value === '3306')) port.value = '5432';
  if(kind === 'mysql' && (!port.value || port.value === '5432')) port.value = '3306';
  if(kind === 'postgres' && (!user.value || user.value === 'root')) user.value = 'postgres';
  if(kind === 'mysql' && (!user.value || user.value === 'postgres')) user.value = 'root';
}

async function connectDb(kind){
  const val = id => document.getElementById(id).value.trim();
  const body = { kind, name: '', params: {} };
  if(kind === 'sqlite'){
    body.params = { path: val('sqlitePath') };
  } else if(kind === 'postgres'){
    body.params = { host: val('hostCommon') || '127.0.0.1', port: val('portCommon') || '5432',
      database: val('dbCommon'), user: val('userCommon') || 'postgres',
      password: val('passCommon'), schema: val('pgSchema') };
  } else {
    body.params = { host: val('hostCommon') || '127.0.0.1', port: val('portCommon') || '3306',
      database: val('dbCommon'), user: val('userCommon') || 'root', password: val('passCommon') };
  }
  if(kind !== 'sqlite' && !body.params.database){ toast('Укажите имя базы данных'); return; }
  const btn = document.getElementById('connSubmit');
  btn.disabled = true; btn.textContent = 'Подключаю...';
  try{
    const res = await fetch('/api/connections', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const data = await res.json();
    if(!res.ok) throw new Error(data.error || 'Ошибка подключения');
    closeModal('connModal');
    toast('База подключена. Запускаю анализ модели...');
    await loadStatus();
    await analyzeDb(true);
  }catch(e){ toast(e.message); }
  btn.disabled = false; btn.textContent = 'Подключить';
}

/* ---------- настройки ---------- */

async function openSettings(){
  const s = state.settings || {};
  document.getElementById('setBaseUrl').value = s.base_url || '';
  document.getElementById('setTemp').value = s.temperature !== undefined ? s.temperature : 0.15;
  document.getElementById('setTempVal').textContent = s.temperature !== undefined ? s.temperature : 0.15;
  document.getElementById('setCtx').value = s.num_ctx || 8192;
  document.getElementById('setPredict').value = s.num_predict || 1536;
  document.getElementById('setThink').checked = !!s.think;
  document.getElementById('setAutoStart').checked = s.auto_start_ollama !== false;
  const sel = document.getElementById('setModel');
  sel.innerHTML = '';
  (state.models && state.models.length ? state.models : [s.model || 'qwen3:8b']).forEach(m => {
    const o = document.createElement('option');
    o.value = m; o.textContent = m;
    sel.appendChild(o);
  });
  if(s.model && [...sel.options].some(o => o.value === s.model)) sel.value = s.model;
  const ta = document.getElementById('setPrompt');
  ta.value = (s.system_prompt || '').trim() ? s.system_prompt
    : '/* Оставьте пустым, чтобы использовать встроенный промпт SQLAI. */';
  openModal('settingsModal');
}

async function saveSettings(){
  const promptVal = document.getElementById('setPrompt').value;
  const isDefault = promptVal.trim().startsWith('/* Оставьте пустым');
  const body = {
    base_url: document.getElementById('setBaseUrl').value,
    model: document.getElementById('setModel').value,
    temperature: parseFloat(document.getElementById('setTemp').value),
    num_ctx: parseInt(document.getElementById('setCtx').value, 10),
    num_predict: parseInt(document.getElementById('setPredict').value, 10),
    think: document.getElementById('setThink').checked,
    auto_start_ollama: document.getElementById('setAutoStart').checked,
    system_prompt: isDefault ? '' : promptVal,
  };
  try{
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    const data = await res.json();
    if(!res.ok) throw new Error(data.error || 'Ошибка сохранения');
    state.settings = data.settings;
    toast('Настройки сохранены');
    closeModal('settingsModal');
    loadStatus();
  }catch(e){ toast(e.message); }
}

/* ---------- события и старт ---------- */

composer.addEventListener('submit', e => {
  e.preventDefault();
  if(state.busy){ stopGeneration(); return; }
  const text = input.value;
  input.value = '';
  send(text);
});
input.addEventListener('keydown', e => {
  if(e.key === 'Enter' && !e.shiftKey){
    e.preventDefault();
    composer.requestSubmit();
  }
});
chatEl.addEventListener('click', e => {
  const chip = e.target.closest('.chip');
  if(chip && !state.busy){ input.value = chip.dataset.q; composer.requestSubmit(); }
});
document.getElementById('btnAddConn').addEventListener('click', () => { showConnTab('sqlite'); openModal('connModal'); });

// ---------- открытие базы из проводника ----------
function baseExtOk(name){
  return /\.(db|sqlite|sqlite3)$/i.test(name || '');
}

async function uploadBaseFile(file){
  if(!baseExtOk(file.name)){ toast('Поддерживаются файлы .db, .sqlite и .sqlite3'); return null; }
  const fd = new FormData();
  fd.append('file', file);
  const res = await fetch('/api/connections/upload', { method: 'POST', body: fd });
  const data = await res.json();
  if(!res.ok) throw new Error(data.error || 'Ошибка загрузки файла');
  return data;
}

async function openDbFromFile(file){
  try{
    const data = await uploadBaseFile(file);
    closeModal('connModal');
    toast('База подключена: ' + data.connection.name);
    await loadStatus();
    await analyzeDb(true);
  }catch(e){ toast(e.message); }
}

async function pickBaseFileIntoField(file){
  try{
    const data = await uploadBaseFile(file);
    document.getElementById('sqlitePath').value = data.path;
    toast('Файл базы загружен — нажмите «Подключить»');
  }catch(e){ toast(e.message); }
}

document.getElementById('btnOpenFile').addEventListener('click',
  () => document.getElementById('fileConnInput').click());
document.getElementById('fileConnInput').addEventListener('change', e => {
  const f = e.target.files[0];
  if(f) openDbFromFile(f);
  e.target.value = '';
});

const pickFileInput = document.getElementById('sqliteFile');
document.getElementById('btnPickFile').addEventListener('click', () => pickFileInput.click());
pickFileInput.addEventListener('change', e => {
  const f = e.target.files[0];
  if(f) pickBaseFileIntoField(f);
  e.target.value = '';
});

const dropZone = document.getElementById('dropZone');
['dragover', 'dragenter'].forEach(ev => dropZone.addEventListener(ev, e => {
  e.preventDefault(); dropZone.classList.add('over');
}));
['dragleave', 'drop'].forEach(ev => dropZone.addEventListener(ev, e => {
  e.preventDefault(); dropZone.classList.remove('over');
}));
dropZone.addEventListener('drop', e => {
  const f = e.dataTransfer.files[0];
  if(f) pickBaseFileIntoField(f);
});
document.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', () => showConnTab(b.dataset.kind)));
document.getElementById('connSubmit').addEventListener('click', () => {
  const kind = document.querySelector('.tab-btn.active').dataset.kind;
  connectDb(kind);
});
document.getElementById('btnSettings').addEventListener('click', openSettings);
document.getElementById('setSave').addEventListener('click', saveSettings);
document.getElementById('btnAnalyze').addEventListener('click', () => analyzeDb(false));
document.getElementById('btnCollapseAnalysis').addEventListener('click', () => {
  const t = document.getElementById('analysisText');
  const show = t.hidden;
  t.hidden = !show;
  document.getElementById('btnCollapseAnalysis').textContent = show ? 'Свернуть' : 'Показать';
});
document.getElementById('setTemp').addEventListener('input', e => {
  document.getElementById('setTempVal').textContent = e.target.value;
});
document.getElementById('btnNewChat').addEventListener('click', newChat);
document.getElementById('tblCsv').addEventListener('click', () => exportTable(state.previewData, 'csv', 'sqlai_' + stamp()));
document.getElementById('tblXlsx').addEventListener('click', () => exportTable(state.previewData, 'xlsx', 'sqlai_' + stamp()));
document.getElementById('tblLimit').addEventListener('change', e => {
  if(state.previewTable) loadTablePreview(state.previewTable, parseInt(e.target.value, 10));
});
document.getElementById('tblRefresh').addEventListener('click', () => {
  if(state.previewTable) loadTablePreview(state.previewTable, parseInt(document.getElementById('tblLimit').value, 10));
});
document.querySelectorAll('[data-close]').forEach(b =>
  b.addEventListener('click', () => closeModal(b.dataset.close)));

loadStatus();
setInterval(loadStatus, 15000);
