import './style.css';
import {ProfileDownload} from './download.js';
import '@fontsource/inter/cyrillic-400.css';
import '@fontsource/inter/cyrillic-500.css';
import '@fontsource/inter/cyrillic-600.css';
import '@fontsource/inter/cyrillic-700.css';
import '@fontsource/inter/latin-400.css';
import '@fontsource/inter/latin-600.css';
import '@fontsource/inter/latin-700.css';
import {escapeHTML as e, bytes, ago, clientState, clientActivity, activeJob, filterClients, percent, memoryPercent, countLabel, profileAvailable, visibleJob, clientComment, clientEditValues, clientExpiryLabel, clientEditPatch, nodeTraffic, trafficAmount, trafficLabel, trafficQuota, clientLimitLabel, profileScopes, scopeTitle} from './logic.js';

const files = import.meta.glob('../node_modules/@phosphor-icons/core/assets/regular/{lock-key,arrows-clockwise,circle-notch,check-circle,warning-circle,x,hard-drives,monitor,arrows-left-right,cpu,caret-right,info,file-text,plus,users,user,house,download-simple,paper-plane-tilt,sliders-horizontal,play,pause,arrow-left,dots-three,stop,clock,plug,arrow-counter-clockwise,key,trash,magnifying-glass,gear,broadcast,device-mobile,laptop,device-tablet}.svg', {query:'?url', import:'default', eager:true});
const icon = (name, cls = '') => `<img class="icon ${cls}" src="${files[`../node_modules/@phosphor-icons/core/assets/regular/${name}.svg`]}" alt="" aria-hidden="true">`;
const tg = window.Telegram?.WebApp;
const view = document.querySelector('#view'), nav = document.querySelector('#navigation');
const sheet = document.querySelector('#sheet');
let state = null, token = '', tab = 'overview', selected = null, mode = 'full', search = '', filter = 'all', sort = 'name', listScroll = 0;
let posting = false, pollTimer, lastError = '', modalAction = null, seenJobs = new Set(), started = false, pendingRequest = null;
let refreshing = false;
let profileScope = 'both';
const profileDownload = new ProfileDownload({origin:location.origin,changed:() => render()});
const dismissedJobs = new Set();
const busy = () => posting || !!activeJob(state);
const disable = () => busy() ? 'disabled' : '';
const dot = tone => `<span class="dot ${tone}" aria-hidden="true"></span>`;
const badge = (text, tone) => `<span class="badge ${tone}">${dot(tone)}${e(text)}</span>`;
const button = (text, cmd, cls = 'primary', attrs = '') => `<button type="button" class="${cls}" data-cmd="${cmd}" ${attrs}>${text}</button>`;
const date = ms => ms >= 253370736000000 ? 'Без срока' : new Date(ms).toLocaleDateString('ru-RU', {timeZone:'Europe/Moscow',day:'numeric',month:'long',year:'numeric'});
const name = a => a.username?.replace(/^client_/, '') || 'Клиент';

async function api(path, options = {}) {
  const response = await fetch('/api/' + path, {...options, headers:{'Content-Type':'application/json', ...(token ? {Authorization:'Bearer ' + token} : {}), ...options.headers}, cache:'no-store', signal:AbortSignal.timeout(12000)});
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 && path !== 'session') {
      token = ''; clearTimeout(pollTimer); locked(data.error);
    }
    const error = new Error(data.error || 'Не удалось выполнить запрос.');
    error.status = response.status;
    throw error;
  }
  return data;
}

function toast(text, error = false) {
  const box = document.querySelector('#toast');
  box.textContent = text; box.hidden = false; box.className = error ? 'error' : '';
  clearTimeout(box.timer); box.timer = setTimeout(() => box.hidden = true, 6000);
}

function locked(message = 'Открой приложение кнопкой «Управление VPN» в нашем Telegram-боте.') {
  profileDownload.clear();
  nav.hidden = true;
  view.innerHTML = `<section class="welcome">${icon('lock-key', 'welcome-icon')}<h1>Hysteria</h1><p class="subtitle">Управление VPN</p><p>${e(message)}</p><p class="muted small">Доступ к клиентам и серверам есть только у владельца бота.</p>${tg?.initData ? button('Повторить вход', 'login', 'primary') : '<a class="primary" href="https://t.me/marz17bot">Открыть Telegram-бота</a>'}</section>`;
  document.querySelector('#job-dock').innerHTML = '';
}

function header(title, subtitle, action = '') {
  return `<header class="page-head"><div><h1>${e(title)}</h1><p class="subtitle">${e(subtitle)}</p></div>${action}</header>`;
}

function freshness() {
  return `<div class="freshness">${icon('arrows-clockwise')}<span>${state.checked ? 'Обновлено ' + e(ago(state.checked)) : 'Получаю данные…'}</span>${button('Обновить', 'refresh', 'text-button', `aria-label="Обновить состояние" ${disable()}`)}</div>${lastError ? '<p class="notice" role="status">Связь с управлением потеряна. Показаны последние полученные данные.</p>' : ''}`;
}

function renderJob(job = visibleJob(state)) {
  if (!job || dismissedJobs.has(job.id)) return '';
  const running = ['queued', 'running'].includes(job.status), good = job.status === 'success';
  return `<section class="operation ${running ? 'running' : good ? 'done' : 'attention'}" aria-label="Ход операции" role="status">
    ${icon(running ? 'circle-notch' : good ? 'check-circle' : 'warning-circle', running ? 'spin' : '')}
    <div><strong>${e(job.message)}</strong><p>${running ? `${Math.min(job.current + 1, job.total)} из ${job.total} · можно перейти в другой раздел` : e(ago(job.finished || job.created))}</p></div>
    ${!running ? button(icon('x'), 'dismiss-job', 'icon-button', `data-job="${e(job.id)}" aria-label="Скрыть результат операции"`) : ''}</section>`;
}

const multipleServers = () => state.nodes.length > 1;
const serverTitle = scope => multipleServers() ? scopeTitle(scope) : 'VPN-сервер';

function servers() {
  let html = header(multipleServers() ? 'Серверы' : 'Сервер', 'Состояние VPN и нагрузка') + freshness();
  html += `<div class="servers">${state.nodes.map(n => {
    const good = n.panel && n.running, tone = good ? 'good' : n.panel ? 'warn' : 'muted';
    const p = n.probe, old = p && Date.now() / 1000 - p.checked > 900;
    const probeTone = p ? (p.ok && !old ? 'good' : p.ok ? 'muted' : 'warn') : 'muted';
    return `<section class="server" aria-label="${e(n.title)} сервер">
      <div class="server-heading"><span class="server-icon">${icon('hard-drives')}</span><div class="server-name"><h2>${e(n.title)}</h2><span>${multipleServers() ? 'VPN-сервер' : e(n.address)}</span></div>${badge(good ? 'Запущен' : n.panel ? 'Остановлен' : 'Нет связи', tone)}${button(icon('dots-three'), 'node-menu', 'icon-button', `data-node="${n.id}" aria-label="Действия: ${e(n.title)} сервер"`)}</div>
      <dl class="diagnostics"><div><dt>${icon('monitor')}Управление</dt><dd>${dot(n.panel ? 'good' : 'warn')}${n.panel ? 'Доступно' : 'Нет связи'}</dd></div>
      <div><dt>${icon('arrows-left-right')}Проверка</dt><dd>${dot(probeTone)}<span>${p ? p.ok ? 'Соединение установлено' : 'Соединение не установлено' : 'Ещё не запускалась'}${p ? `<small>${e(ago(p.checked))}${old ? ' · повтори проверку' : ''}</small>` : ''}</span></dd></div></dl>
      <button class="resources" data-cmd="node-details" data-node="${n.id}" aria-label="Подробности: ${e(n.title)} сервер">${icon('cpu')}<span>Процессор ${percent(n.cpu)} <span class="sep">·</span> Память ${memoryPercent(n)}</span>${icon('caret-right')}</button>
    </section>`;
  }).join('')}</div>`;
  if (!state.nodes.length) html += `<div class="empty">Получаю состояние серверов…</div>`;
  html += button(icon('arrows-clockwise') + (multipleServers() ? 'Проверить оба сервера' : 'Проверить VPN'), 'probe', 'primary wide', disable());
  html += button('Что проверяется?', 'probe-info', 'text-button probe-help');
  html += renderJob() + button(icon('file-text') + '<span>Журнал операций</span>' + icon('caret-right'), 'history', 'link-row');
  if (multipleServers()) html += button(icon('users') + '<span>Синхронизировать клиентов</span>' + icon('caret-right'), 'sync', 'link-row', disable());
  return html;
}

function overview() {
  const nodesOk = !lastError && state.nodes.length > 0 && state.nodes.every(n => n.panel && n.running);
  const managementOk = !lastError && state.nodes.length > 0 && state.nodes.every(n => n.panel);
  const clients = state.clients || [], online = clients.filter(a => clientState(a).label === 'Подключён').length;
  const recent = filterClients(clients, '', 'all', 'recent').slice(0, 3);
  const probes = state.nodes.map(n => n.probe).filter(Boolean);
  const checked = probes.length === state.nodes.length && probes.length ? Math.min(...probes.map(p => p.checked)) : null;
  const probeFailed = probes.some(p => !p.ok);
  const statusTitle = !managementOk ? 'Нет связи с управлением' : !nodesOk ? 'VPN остановлен' : 'VPN работает';
  const statusNote = !managementOk ? 'Обнови данные или открой сервер' : probeFailed ? 'Проверка трафика не прошла' : checked ? 'Проверено ' + ago(checked) : 'Трафик ещё не проверен';
  const clientIcon = a => {
    const text = `${clientComment(a)} ${a.username}`.toLowerCase();
    return /ноут|laptop|компьютер/.test(text) ? 'laptop' : /планшет|tablet/.test(text) ? 'device-tablet' : /телефон|phone/.test(text) ? 'device-mobile' : 'user';
  };
  return `<div class="overview-brand"><span>Hysteria2</span>${button(icon('gear'), 'overview-settings', 'icon-button', 'aria-label="Управление VPN"')}</div>` +
    `<header class="overview-heading"><h1>Обзор</h1></header>` +
    `<button class="overview-status ${nodesOk && !probeFailed ? 'healthy' : 'attention'}" data-cmd="go-servers" aria-label="${e(statusTitle)}. Состояние сервера">${icon(nodesOk && !probeFailed ? 'check-circle' : 'warning-circle')}<span class="overview-status-copy"><strong>${e(statusTitle)}</strong><span class="overview-address">${e(multipleServers() ? state.nodes.length + ' сервера' : state.nodes[0]?.address || 'Получаю адрес…')}</span><small>${e(statusNote)}</small></span></button>` +
    (lastError ? '<p class="notice" role="status">Показаны последние полученные данные.</p>' : '') +
    `<div class="overview-metrics" aria-label="Статистика клиентов"><span>${icon('users')}<strong>${state.clientsAvailable ? e(countLabel(clients.length)) : 'Нет данных'}</strong></span><span>${icon('broadcast')}<strong>${state.clientsAvailable ? e(countLabel(online, ['подключён', 'подключены', 'подключено'])) : 'Статус уточняется'}</strong></span></div>` +
    button(icon('plus') + 'Добавить клиента', 'create', 'primary wide overview-add', disable()) +
    `<section class="overview-clients" aria-labelledby="overview-clients-title"><div class="overview-section-head"><h2 id="overview-clients-title">Клиенты</h2>${clients.length ? button('Все', 'go-clients', 'text-button', 'aria-label="Все клиенты"') : ''}</div>` +
    `<div class="overview-client-list">${recent.map(a => {
      const status = clientState(a);
      const activityFresh = a.activity && Date.now() - a.activity.checkedAt <= 90000 && a.activity.online != null;
      const label = status.label === 'Доступ открыт' ? (!state.clientsAvailable ? 'Статус уточняется' : activityFresh ? 'Не подключён' : status.label) : status.label;
      return `<button class="overview-client" data-cmd="card" data-id="${e(a.id)}"><span class="overview-client-icon">${icon(clientIcon(a))}</span><span class="overview-client-info"><strong>${e(clientComment(a) || name(a))}</strong><small class="${status.tone}">${dot(status.tone)}${e(label)}</small></span><span class="overview-client-traffic">${e(trafficLabel(a))}</span>${icon('caret-right')}</button>`;
    }).join('') || `<div class="overview-empty"><strong>${state.clientsAvailable ? 'Добавь первого клиента' : 'Список пока недоступен'}</strong><p>${state.clientsAvailable ? 'Здесь появятся подключения и их настройки.' : 'Проверь связь с сервером и обнови данные.'}</p></div>`}</div></section>` +
    button(icon('arrows-clockwise') + '<span>Проверить подключение</span>' + icon('caret-right'), 'probe', 'link-row overview-probe', disable()) + renderJob();
}

function clients() {
  if (selected != null) return clientCard();
  const rows = filterClients(state.clients || [], search, filter, sort);
  return header('Клиенты', countLabel(state.clients.length), button(icon('plus'), 'create', 'icon-button accent', `aria-label="Добавить клиента" ${disable()}`)) +
    `<label class="search">${icon('magnifying-glass')}<input id="search" type="search" autocomplete="off" placeholder="Найти клиента" aria-label="Найти клиента" value="${e(search)}"></label>
    <div class="filters" aria-label="Фильтр клиентов">${[['all','Все'],['online','Подключены'],['disabled','Отключены'],['expired','Срок истёк']].map(([k,t]) => button(e(t), 'filter', filter === k ? 'chip selected' : 'chip', `data-filter="${k}" aria-pressed="${filter === k}"`)).join('')}</div>
    <div class="list-tools"><label class="client-sort"><span class="sr-only">Порядок клиентов</span><select id="client-sort" aria-label="Порядок клиентов"><option value="name" ${sort === 'name' ? 'selected' : ''}>По имени</option><option value="traffic" ${sort === 'traffic' ? 'selected' : ''}>Больше трафика</option><option value="recent" ${sort === 'recent' ? 'selected' : ''}>Недавно подключались</option><option value="oldest" ${sort === 'oldest' ? 'selected' : ''}>Давно подключались</option></select></label>${button('О трафике', 'traffic-info', 'text-button')}</div>
    ${!state.clientsAvailable ? '<div class="notice">Нет связи с основной панелью. Показан последний полученный список.</div>' : ''}
    <div class="client-list">${rows.map(a => {
      const status = clientState(a);
      return `<button class="client-row" data-cmd="card" data-id="${e(a.id)}"><span class="client-icon">${icon('user')}</span><span class="client-main"><strong>${e(name(a))}</strong>${clientComment(a) ? `<small class="client-comment">${e(clientComment(a))}</small>` : ''}<span class="${status.tone}">${dot(status.tone)}${e(status.label)}</span><small class="client-activity">${e(clientActivity(a).label)}</small><small class="client-placement">${e(serverTitle(a.scope || 'both'))}</small><span class="client-traffic">Трафик: <strong>${e(trafficLabel(a))}</strong></span><small>${e(date(a.expireTime))} · ${e(clientLimitLabel(a))}</small></span>${icon('caret-right')}</button>`;
    }).join('') || '<div class="empty">Клиенты не найдены</div>'}</div>`;
}

function clientCard() {
  const a = state.clients.find(a => String(a.id) === String(selected));
  if (!a) { selected = null; return clients(); }
  const status = clientState(a);
  const androidTelegram = tg?.platform === 'android';
  const sendingProfile = activeJob(state)?.action === 'send_profile';
  const needsPrimary = a.homeNode === 'backup' && a.scope === 'both';
  const mutationDisabled = `${disable()} ${needsPrimary ? 'disabled' : ''}`;
  const scopes = multipleServers() ? (state.features?.serverScopes ? profileScopes(a) : ['both']) : ['primary'];
  if (!scopes.includes(profileScope)) profileScope = scopes[0];
  const prepared = profileDownload.view({id:a.id,revision:a.revision,mode,scope:profileScope});
  const preparing = ['preparing','checking'].includes(prepared.phase);
  const prepareLabel = prepared.phase === 'preparing' ? 'Готовлю файл…' : prepared.phase === 'checking' ? 'Проверяю файл…' : prepared.phase === 'ready' ? 'Подготовить заново' : prepared.phase === 'done' ? 'Подготовить ещё раз' : 'Подготовить файл';
  const downloadControls = `${prepared.phase === 'ready' || prepared.phase === 'saving' ? `<p class="download-status" role="status">Файл готов: ${e(prepared.download.name)}</p>${button(icon('download-simple') + (prepared.phase === 'saving' ? 'Открываю скачивание…' : 'Скачать файл'), 'save-profile', 'primary wide', `${disable()} ${prepared.phase === 'saving' || !profileAvailable(a) ? 'disabled' : ''}`)}` : ''}
    ${prepared.phase === 'done' ? '<p class="download-status" role="status">Файл передан на скачивание.</p>' : ''}${prepared.message ? `<p class="notice" role="status">${e(prepared.message)}</p>` : ''}
    ${button(icon('file-text') + prepareLabel, 'download', prepared.phase === 'ready' ? 'secondary wide' : 'primary wide', `${disable()} ${preparing || prepared.phase === 'saving' || !profileAvailable(a) ? 'disabled' : ''}`)}`;
  const usageCell = (node, title) => {
    const usage = trafficQuota(node);
    const knownLimit = typeof node?.quota === 'number' && Number.isFinite(node.quota);
    return `<span>${e(trafficAmount(nodeTraffic(node)))}</span>${usage ? `<small>из ${e(bytes(usage.limit))}</small><progress class="traffic-progress ${usage.percent >= 80 ? 'near-limit' : ''}" max="100" value="${usage.percent}" aria-label="Использование лимита: ${e(title)} сервер">${Math.round(usage.percent)}%</progress>` : knownLimit ? node.quota < 0 ? '<small>Без лимита</small>' : `<small>Лимит ${e(bytes(node.quota))}</small>` : ''}`;
  };
  return button(icon('arrow-left') + 'К списку клиентов', 'back-clients', 'back-button') +
    header(name(a), [clientComment(a),serverTitle(a.scope || 'both')].filter(Boolean).join(' · '), button(icon('dots-three'), 'client-menu', 'icon-button', `aria-label="Другие действия клиента" ${mutationDisabled}`)) +
    badge(status.label, status.tone) + `<p class="access-summary">${e(date(a.expireTime))} · ${e(clientLimitLabel(a))}<br><span class="client-activity">${e(clientActivity(a).label)}</span><br><span class="card-traffic">Трафик: <strong>${e(trafficLabel(a))}</strong></span></p><p class="small muted activity-detail">${e(clientActivity(a).detail)}</p>` +
    `<section class="profiles"><h2>Настройки подключения</h2>${multipleServers() ? `<label class="profile-server">Сервер профиля<select id="profile-scope" aria-label="Сервер профиля">${scopes.map(scope => `<option value="${scope}" ${scope === profileScope ? 'selected' : ''}>${scopeTitle(scope)}</option>`).join('')}</select></label>` : ''}<p class="small muted">${profileScope === 'both' ? 'Автовыбор доступного сервера.' : (multipleServers() ? 'В файле будет только выбранный сервер.' : 'Настройки подключения к VPN-серверу.')}</p><div class="segmented" aria-label="Режим подключения">${button('Весь интернет', 'mode', mode === 'full' ? 'selected' : '', 'data-mode="full" aria-pressed="' + (mode === 'full') + '"')}${button('По списку', 'mode', mode === 'split' ? 'selected' : '', 'data-mode="split" aria-pressed="' + (mode === 'split') + '"')}</div><p class="mode-help">${mode === 'full' ? 'Весь интернет-трафик через VPN.' : 'Только адреса из настроенного списка идут через VPN. Остальной трафик — напрямую.'}</p>
    ${!profileAvailable(a) ? '<p class="notice">Чтобы получить настройки, включи доступ и проверь его срок.</p>' : ''}
    ${androidTelegram ? button(icon('paper-plane-tilt') + (sendingProfile ? 'Отправляю файл…' : 'Получить файл в Telegram'), 'send-profile', 'primary wide', `${disable()} ${!profileAvailable(a) ? 'disabled' : ''}`) + '<p class="small muted profile-delivery-help">Бот пришлёт готовый JSON-документ в твой чат. Сохрани его и импортируй в sing-box.</p>' : downloadControls + button(icon('paper-plane-tilt') + 'Получить в Telegram', 'send-profile', 'secondary wide', `${disable()} ${!profileAvailable(a) ? 'disabled' : ''}`)}</section>` +
    (needsPrimary ? '<p class="notice">Для изменения общего клиента нужна основная панель. Настройки резервного сервера можно скачать отдельно.</p>' : '') +
    button(icon('sliders-horizontal') + '<span>Изменить параметры</span>' + icon('caret-right'), 'edit', 'link-row', mutationDisabled) +
    button(icon(a.deleted ? 'play' : 'pause') + (a.deleted ? '<span>Включить доступ</span>' : '<span>Отключить доступ</span>') + icon('caret-right'), a.deleted ? 'enable' : 'disable', 'link-row', mutationDisabled) +
    `<details class="usage-details" data-details="client-${e(a.id)}"><summary>Расход и устройства</summary><p class="small muted">${e(serverTitle(a.scope || 'both'))}. Расход — с последнего сброса счётчиков.</p><table class="usage-table"><thead><tr><th>Сервер</th><th>Трафик</th><th>Устройства</th></tr></thead><tbody>${(a.nodes || ['primary','backup']).map(node => {const metrics = node === (a.homeNode || 'primary') ? a : a.homeNode === 'backup' ? null : a.replica; return `<tr><th>${multipleServers() ? (node === 'primary' ? 'Основной' : 'Резервный') : 'VPN'}</th><td>${usageCell(metrics, scopeTitle(node))}</td><td>${metrics ? `${metrics.device} из ${metrics.deviceNo}` : 'Нет данных'}</td></tr>`;}).join('')}</tbody></table><p class="small muted">Скачанное и отправленное суммируются. Логин: ${e(a.username)}.</p></details>`;
}

function render() {
  if (!token || !state) return;
  const focus = document.activeElement;
  const cursor = focus?.id === 'search' ? focus.selectionStart : null;
  const scroll = window.scrollY;
  const expanded = [...view.querySelectorAll('details[open][data-details]')].map(el => el.dataset.details);
  const html = tab === 'servers' ? servers() : tab === 'clients' ? clients() : overview();
  view.classList.toggle('overview-page', tab === 'overview');
  view.innerHTML = html;
  for (const el of view.querySelectorAll('details[data-details]')) el.open = expanded.includes(el.dataset.details);
  nav.hidden = false;
  nav.innerHTML = [['overview','house','Обзор'],['clients','users','Клиенты'],['servers','hard-drives',multipleServers() ? 'Серверы' : 'Сервер']].map(([key,ico,title]) => `<button data-cmd="tab" data-tab="${key}" class="${tab === key ? 'active' : ''}" aria-current="${tab === key ? 'page' : 'false'}">${icon(ico)}<span>${title}</span></button>`).join('');
  if (cursor != null) { const s = document.querySelector('#search'); s.focus({preventScroll:true}); s.setSelectionRange(cursor,cursor); }
  window.scrollTo(0, scroll);
  const job = activeJob(state);
  document.querySelector('#job-dock').innerHTML = job && tab === 'clients' ? `<button class="job-dock" data-cmd="go-servers">${icon('circle-notch','spin')}<span>${e(job.message)}</span>${icon('caret-right')}</button>` : '';
  tg?.BackButton?.[selected != null || sheet.open ? 'show' : 'hide']();
}

function modal(title, content, action = null) {
  modalAction = action;
  sheet.innerHTML = `<div class="sheet-head"><h2 id="sheet-title">${e(title)}</h2>${button(icon('x'), 'close-sheet', 'icon-button', 'aria-label="Закрыть"')}</div>${content}`;
  if (!sheet.open) sheet.showModal();
  tg?.BackButton?.show();
}
function closeModal() { sheet.close(); modalAction = null; render(); }

function nodeMenu(id) {
  const n = state.nodes.find(x => x.id === id);
  modal(n.title + ' сервер', `<p class="muted">${e(n.address)}</p>` +
    button(icon('arrows-clockwise') + '<span>Проверить VPN</span>', 'node-probe', 'link-row', `data-node="${id}" ${disable()}`) +
    button(icon('cpu') + '<span>Подробности сервера</span>', 'node-details', 'link-row', `data-node="${id}"`) +
    button(icon('arrows-clockwise') + '<span>Перезапустить VPN</span>', 'server-confirm', 'link-row', `data-node="${id}" data-action="restart" ${disable()}`) +
    button(icon(n.running ? 'stop' : 'play') + `<span>${n.running ? 'Остановить' : 'Запустить'} VPN</span>`, 'server-confirm', 'link-row', `data-node="${id}" data-action="${n.running ? 'stop' : 'start'}" ${disable()}`));
}

function nodeDetails(id) {
  const n = state.nodes.find(x => x.id === id);
  const row = (label, value) => `<div><dt>${label}</dt><dd>${e(value)}</dd></div>`;
  modal(n.title + ' · подробности', `<p class="muted">${e(n.address)} · ${e(ago(n.checked))}</p><dl class="detail-list">` +
    row('Процессор', `${percent(n.cpu)}${n.cores ? ' · ядер: ' + n.cores : ''}`) +
    row('Память', memoryPercent(n)) +
    (n.memoryTotal > 0 ? row('Всего памяти', bytes(n.memoryTotal)) : '') +
    row('Диск', n.diskTotal ? `${bytes(n.diskUsed)} из ${bytes(n.diskTotal)}` : 'Нет данных') +
    row('Без перезагрузки', n.uptime ? `${Math.floor(n.uptime / 86400)} д. ${Math.floor(n.uptime / 3600) % 24} ч.` : 'Нет данных') +
    row('Hysteria', n.version || 'Нет данных') + row('H-UI', n.panelVersion || 'Нет данных') +
    row('Клиентов онлайн', n.online ?? 'Нет данных') + row('Активных устройств', n.devices ?? 'Нет данных') +
    row('Проверка VPN', n.probe ? `${n.probe.ok ? 'Успешна' : 'Не прошла'} · ${ago(n.probe.checked)}` : 'Ещё не запускалась') +
    row('Длительность проверки', n.probe?.seconds != null ? n.probe.seconds + ' с' : 'Нет данных') +
    `</dl>`);
}

function history() {
  const titles = {probe:'Проверка туннелей',refresh:'Обновление состояния',create:'Добавление клиента',edit:'Параметры клиента',disable:'Отключение клиента',enable:'Включение клиента',delete:'Удаление клиента',restart:'Перезапуск Hysteria',start:'Запуск Hysteria',stop:'Остановка Hysteria',sync:'Синхронизация',download:'Скачивание профиля',send_profile:'Профиль в чат',reset:'Сброс трафика',kick:'Разрыв соединений',rotate:'Смена пароля'};
  const rows = [...(state.jobs || []).map(j => ({time:j.finished || j.created,action:titles[j.action] || j.action,message:j.message,status:j.status,target:j.target})), ...(state.botHistory || [])].sort((a,b) => b.time - a.time).slice(0,50);
  modal('Журнал операций', `<p class="muted small">Действия из мини-приложения и Telegram-бота.</p><div class="history">${rows.map(j => `<article>${icon(j.status === 'success' ? 'check-circle' : j.status && j.status !== 'running' && j.status !== 'queued' ? 'warning-circle' : 'clock')}<div><strong>${e(j.action)}${j.target ? ' · ' + e(j.target) : ''}</strong><p>${e(j.message)}</p><small>${e(ago(j.time))}${j.source === 'bot' ? ' · бот' : ' · приложение'}</small></div></article>`).join('') || '<p>Операций пока нет.</p>'}</div>`);
}

function editForm(create) {
  const a = state.clients.find(x => String(x.id) === String(selected));
  const current = create ? {} : clientEditValues(a);
  const number = (label, field, help, max, value = '', step = '1') => `<label>${label}<input name="${field}" type="number" inputmode="numeric" min="0" max="${max}" step="${step}" value="${e(value)}" ${create ? 'required' : ''}><small>${help}</small></label>`;
  const expiry = `<label class="expiry-choice">Срок доступа<span class="current-expiry">${e(create ? '' : clientExpiryLabel(a))}</span><select name="expiry_mode" aria-label="Изменение срока"><option value="keep">Оставить текущий срок</option><option value="unlimited">Без срока</option><option value="days">Задать новый срок от сегодня</option></select></label><label class="expiry-days" hidden>Новый срок, дней<input name="days" type="number" inputmode="numeric" min="1" max="3650" step="1" disabled><small>От 1 до 3650 дней, начиная с момента сохранения.</small></label>`;
  modal(create ? 'Добавить клиента' : 'Изменить параметры', `<form id="client-form">${create ? '<label>Имя<input name="name" autocomplete="off" pattern="[A-Za-z0-9_]{1,24}" maxlength="24" required placeholder="Например, phone"><small>Латинские буквы, цифры и _. До 24 символов.</small></label>' : '<p>Текущие параметры клиента. Меняй только то, что нужно.</p>'}
    ${create ? (multipleServers() ? `<label>Создать на сервере<select name="scope" aria-label="Создать на сервере">${(state.features?.serverScopes ? ['both','primary','backup'] : ['both']).map(scope => `<option value="${scope}">${scopeTitle(scope)}</option>`).join('')}</select><small>${state.features?.serverScopes ? 'Клиент на одном сервере не копируется на другой.' : 'Обновление управления серверами ещё не установлено.'}</small></label>` : '<input type="hidden" name="scope" value="primary">') : `<p class="small muted">${e(serverTitle(a.scope || 'both'))}</p>`}
    ${create ? `<div class="form-pair">${number('Срок, дней', 'days', '0 — без срока', 3650, 0)}${number('Лимит, ГБ', 'gb', (multipleServers() ? '0 — без лимита на каждом сервере' : '0 — без лимита'), 100000, 0)}</div>` : expiry + number('Лимит, ГБ', 'gb', (multipleServers() ? '0 — без лимита на каждом сервере' : '0 — без лимита'), 100000, current.gb, 'any')}
    <label>${multipleServers() ? 'Устройств на каждом сервере' : 'Количество устройств'}<input name="devices" type="number" inputmode="numeric" min="1" max="100" step="1" value="${create ? 3 : a.deviceNo}" required></label>
    <label>Комментарий<textarea name="remark" maxlength="32" rows="2">${create ? '' : e(clientComment(a))}</textarea><small>Не больше 32 символов.</small></label>
    <p class="small muted">${create ? (multipleServers() ? 'По умолчанию — без срока и лимита трафика. Лимиты действуют на каждом выбранном сервере отдельно.' : 'По умолчанию — без срока и лимита трафика.') : 'Использованный трафик и пароль сохранятся. Уменьшение лимита ниже расхода ограничит доступ.'}</p>
    <button class="primary wide" type="submit">${create ? 'Создать клиента' : 'Сохранить параметры'}</button><p id="form-error" class="form-error" role="alert"></p></form>`, {type:create ? 'create' : 'edit', account:a});
}

function confirmation(action, data, title, text, danger = false) {
  modal(title, `<p class="confirm-text">${e(text)}</p>${button(e(title.replace(/\?$/, '')), 'confirmed', danger ? 'danger wide' : 'primary wide', disable())}${button('Отмена', 'close-sheet', 'secondary wide')}`, {type:action,data:{...data,confirm:true}});
}

async function run(action, data = {}, request = null) {
  if (busy()) { toast('Дождись завершения текущей операции.'); return; }
  posting = true; lastError = ''; render();
  const req = request || {action, data, key:crypto.randomUUID()};
  if (action === 'download') profileDownload.begin(req.data);
  pendingRequest = req;
  try {
    const job = await api('jobs', {method:'POST',body:JSON.stringify(req)});
    if (action === 'download') {
      profileDownload.attach(req.data, job.id);
      if (job.result?.download) profileDownload.check(job.id, job.result.download);
    }
    pendingRequest = null;
    if (!state.jobs) state.jobs = [];
    state.jobs = [job, ...state.jobs.filter(j => j.id !== job.id)];
    render(); clearTimeout(pollTimer); await refreshState();
  } catch (error) {
    if (action === 'download') profileDownload.fail('Не удалось подготовить файл. Проверь результат или подготовь его заново.');
    if(error.status) pendingRequest = null;
    toast(error.message, true);
    if (pendingRequest) showRetry(error.message);
  } finally { posting = false; render(); }
}

function showRetry(message) {
  if (!token) return;
  modal('Ответ не получен', `<p>Связь прервалась до получения ответа.</p><p class="small muted">Операция могла начаться. Можно безопасно проверить её результат.</p>${button('Проверить результат', 'retry', 'primary wide')}${button('Закрыть', 'close-sheet', 'secondary wide')}`);
}

async function refreshState() {
  if(refreshing) return;
  refreshing = true;
  try {
    const next = await api('state');
    lastError = '';
    if (!started) {
      seenJobs = new Set(next.jobs?.filter(j => !['running','queued'].includes(j.status)).map(j => j.id));
      started = true;
    }
    state = next;
    for (const j of next.jobs || []) {
      if (!['queued','running'].includes(j.status) && !seenJobs.has(j.id)) {
        seenJobs.add(j.id);
        if (j.result?.clientId) { selected = j.result.clientId; tab = 'clients'; profileScope = 'both'; mode = 'full'; }
        if (j.result?.download) profileDownload.check(j.id, j.result.download);
        toast(j.message, j.status !== 'success');
      }
    }
    render();
  } catch (error) {
    if (token && lastError !== error.message) { toast('Нет связи с управлением. Последние данные могут устареть.',true); }
    lastError = error.message;
    if (token) render();
  } finally {
    refreshing = false;
    clearTimeout(pollTimer);
    if (token) pollTimer = setTimeout(refreshState, activeJob(state) ? 1800 : lastError ? 5000 : 15000);
  }
}

document.addEventListener('click', async event => {
  const target = event.target.closest('[data-cmd]');
  if (!target || target.disabled) return;
  const cmd = target.dataset.cmd, id = target.dataset.node;
  const a = state?.clients?.find(a => String(a.id) === String(selected));
  const clientData = a ? {id:a.id,revision:a.revision} : {};
  if (cmd === 'login') return login();
  if (cmd === 'close-sheet') return closeModal();
  if (cmd === 'save-profile') {
    if (a && profileAvailable(a)) profileDownload.save({...clientData,mode,scope:profileScope}, {telegram:tg,document,
      cancelled:() => toast('Скачивание отменено. Файл можно скачать повторным нажатием.')});
    return;
  }
  if (cmd === 'tab' || cmd.startsWith('go-')) { if (sheet.open) closeModal(); tab = cmd === 'tab' ? target.dataset.tab : cmd.slice(3); selected = null; render(); window.scrollTo(0,0); return; }
  if (cmd === 'card') { listScroll = tab === 'clients' ? window.scrollY : 0; tab = 'clients'; selected = target.dataset.id; mode = 'full'; profileScope = 'both'; render(); window.scrollTo(0,0); return; }
  if (cmd === 'back-clients') { selected = null; render(); window.scrollTo(0,listScroll); return; }
  if (cmd === 'mode') { mode = target.dataset.mode; render(); return; }
  if (cmd === 'filter') { filter = target.dataset.filter; render(); return; }
  if (cmd === 'node-menu') return nodeMenu(id);
  if (cmd === 'node-details') return nodeDetails(id);
  if (cmd === 'history') return history();
  if (cmd === 'overview-settings') return modal('Управление VPN', button(icon('hard-drives') + '<span>Состояние сервера</span>' + icon('caret-right'), 'go-servers', 'link-row') + button(icon('arrows-clockwise') + '<span>Обновить данные</span>', 'refresh', 'link-row', disable()) + button(icon('file-text') + '<span>Журнал операций</span>', 'history', 'link-row'));
  if (cmd === 'traffic-info') return modal('Как считается трафик', '<p>Это сумма скачанного и отправленного через оба сервера с последнего сброса счётчиков. Это накопленный расход, а не расход за сутки.</p><p>Лимит действует отдельно на каждом сервере. Общую сумму не нужно сравнивать с лимитом одного сервера.</p><p>Если данных одного сервера нет, показывается «от …» — известная часть расхода. Сортировка учитывает доступные данные.</p>');
  if (cmd === 'probe-info') return modal('Что проверяется?', '<p>Проверяем, проходит ли интернет-трафик через VPN каждого сервера.</p><p>Проверка выполняется с сервера. Чтобы проверить подключение именно с телефона, включи VPN и открой сайт на телефоне.</p>');
  if (cmd === 'create' || cmd === 'edit') return editForm(cmd === 'create');
  if (cmd === 'server-confirm') {
    const action = target.dataset.action;
    const node = state.nodes.find(n => n.id === id);
    return confirmation(action, {node:id}, `${{restart:'Перезапустить',start:'Запустить',stop:'Остановить'}[action]} VPN?`, `${node.title} сервер. ${action === 'start' ? 'VPN будет запущен на выбранном сервере.' : (multipleServers() ? 'Его текущие соединения прервутся. Второй сервер продолжит работу.' : 'Текущие VPN-соединения прервутся.')}`, action === 'stop');
  }
  if (cmd === 'client-menu') return modal('Действия клиента', `<p class="muted">${e(a.username)}</p>` + [['kick','plug','Разорвать соединения'],['reset','arrow-counter-clockwise','Сбросить трафик'],['rotate','key','Сменить пароль'],['delete','trash','Удалить клиента']].map(([action,ico,text]) => button(icon(ico)+`<span>${text}</span>`,action,'link-row'+(action === 'delete' ? ' destructive' : ''),disable())).join(''));
  if (['disable','enable','kick','reset','rotate','delete'].includes(cmd)) {
    const texts = {disable:['Отключить клиента?', 'Доступ будет отключён на обоих серверах, текущие соединения закроются.'],enable:['Включить клиента?','Доступ будет включён на обоих серверах. Срок и лимиты сохранятся.'],kick:['Разорвать соединения?','Текущие соединения на обоих узлах закроются. Клиент сможет подключиться снова.'],reset:['Сбросить трафик?','Счётчики расхода клиента обнулятся на обоих серверах.'],rotate:['Сменить пароль?','Старые профили перестанут работать. Потребуется скачать и импортировать новые.'],delete:['Удалить клиента?','Клиент будет удалён с обоих серверов. Действие необратимо.']};
    const location = !multipleServers() ? 'на VPN-сервере' : a.scope === 'primary' ? 'на основном сервере' : a.scope === 'backup' ? 'на резервном сервере' : 'на обоих серверах';
    return confirmation(cmd, clientData, texts[cmd][0], `${a.username}. ${texts[cmd][1].replace('на обоих серверах',location).replace('на обоих узлах',location).replace('с обоих серверов',!multipleServers() ? 'с VPN-сервера' : a.scope === 'primary' ? 'с основного сервера' : a.scope === 'backup' ? 'с резервного сервера' : 'с обоих серверов')}`, ['delete','disable','reset'].includes(cmd));
  }
  if (cmd === 'confirmed') { const action = modalAction; closeModal(); return run(action.type, action.data); }
  if (cmd === 'retry') { const request = pendingRequest; closeModal(); if(request) return run(request.action, request.data, request); }
  if (cmd === 'dismiss-job') { dismissedJobs.add(target.dataset.job); render(); return; }
  if (['probe','refresh','sync','node-probe','download','send-profile'].includes(cmd)) {
    if (sheet.open) closeModal();
    return run(cmd === 'node-probe' ? 'probe' : cmd === 'send-profile' ? 'send_profile' : cmd,
      cmd === 'node-probe' ? {node:id} : ['download','send-profile'].includes(cmd) ? {...clientData,mode,scope:profileScope} : {});
  }
});

document.addEventListener('input', event => {
  if (event.target.id === 'search') { search = event.target.value; render(); }
});
document.addEventListener('change', event => {
  if (event.target.id === 'profile-scope') { profileScope = event.target.value; render(); }
  if (event.target.id === 'client-sort') { sort = event.target.value; render(); }
  if (event.target.name === 'expiry_mode') {
    const label = sheet.querySelector('.expiry-days'), input = label.querySelector('input');
    label.hidden = event.target.value !== 'days'; input.disabled = label.hidden; input.required = !label.hidden;
    if (!label.hidden) input.focus();
  }
});
sheet.addEventListener('click', event => { if(event.target === sheet && event.offsetY < 0) closeModal(); });
sheet.addEventListener('cancel', event => { event.preventDefault(); closeModal(); });
sheet.addEventListener('submit', event => {
  if (event.target.id !== 'client-form') return;
  event.preventDefault();
  const action = modalAction;
  if (!action || busy()) return;
  let data = {};
  for (const [k,v] of new FormData(event.target)) {
    if (['days','gb','devices'].includes(k)) { if(v !== '') data[k] = Number(v); }
    else data[k] = v;
  }
  if (action.account) {
    try { data = clientEditPatch(action.account, data); }
    catch (error) { sheet.querySelector('#form-error').textContent = error.message; return; }
    if (!Object.keys(data).length) { closeModal(); toast('Параметры не изменились'); return; }
    Object.assign(data, {id:action.account.id,revision:action.account.revision,confirm:true});
  }
  closeModal(); run(action.type,data);
});

async function login() {
  if (!tg?.initData) return locked();
  view.innerHTML = '<div class="welcome"><h1>Hysteria</h1><p>Проверяю доступ…</p></div>';
  try {
    const session = await api('session', {method:'POST',body:JSON.stringify({initData:tg.initData})});
    token = session.token;
    await refreshState();
  } catch(error) { locked(error.message); }
}

try {
  if(tg?.initData) {
    tg.ready(); tg.expand(); tg.setHeaderColor?.('#ffffff'); tg.setBackgroundColor?.('#ffffff');
    if (tg.isVersionAtLeast?.('7.10')) tg.setBottomBarColor?.('#ffffff');
    tg.BackButton?.onClick(() => { if(sheet.open) closeModal(); else {selected = null; render(); window.scrollTo(0,listScroll);} });
    tg.onEvent?.('activated', () => { if(token) refreshState(); });
  }
} catch { /* Older Telegram clients still support the owner authentication flow. */ }
login();
