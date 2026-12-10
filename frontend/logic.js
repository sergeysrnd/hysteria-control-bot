export function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
export function bytes(value) {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toLocaleString('ru-RU', {maximumFractionDigits:1})} ГБ`;
  return `${Math.round(value / 1024 ** 2).toLocaleString('ru-RU')} МБ`;
}
export function ago(timestamp, now = Date.now() / 1000) {
  if (!timestamp) return 'Ещё не обновлялось';
  const n = Math.max(0, Math.round(now - timestamp));
  if (n < 5) return 'только что';
  if (n < 60) return `${n} сек. назад`;
  if (n < 3600) return `${Math.floor(n / 60)} мин. назад`;
  if (n < 86400) return `${Math.floor(n / 3600)} ч. назад`;
  return new Date(timestamp * 1000).toLocaleString('ru-RU', {timeZone:'Europe/Moscow',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}) + ' МСК';
}
export function clientState(a, now = Date.now()) {
  if (a.deleted) return {label:'Отключён', tone:'muted'};
  if (a.expireTime < now) return {label:'Срок истёк', tone:'warn'};
  if (a.kickUtilTime > now) return {label:'Временно заблокирован', tone:'warn'};
  const exhausted = x => x.quota >= 0 && x.download + x.upload >= x.quota;
  if (exhausted(a) && (!a.replica || exhausted(a.replica))) return {label:'Лимит исчерпан', tone:'warn'};
  const online = a.activity ? a.activity.online === true && typeof a.activity.checkedAt === 'number' &&
    a.activity.checkedAt <= now + 300000 && now - a.activity.checkedAt <= 90000 : a.online || a.replica?.online;
  return online ? {label:'Подключён', tone:'good'} : {label:'Доступ открыт', tone:'muted'};
}
export function clientActivity(account, now = Date.now()) {
  const activity = account.activity;
  const checked = activity?.checkedAt;
  const fresh = typeof checked === 'number' && Number.isFinite(checked) && checked <= now + 300000 && now - checked <= 90000;
  const valid = value => typeof value === 'number' && Number.isFinite(value) && value >= 946684800000 && value <= now + 300000;
  const seen = valid(activity?.lastSeenAt) ? Math.min(activity.lastSeenAt, now) : null;
  const connected = valid(activity?.lastConnectedAt) ? Math.min(activity.lastConnectedAt, now) : null;
  const timestamp = Math.max(seen || 0, connected || 0) || null;
  const observed = seen != null && seen >= (connected || 0);
  const uncertain = !fresh || activity?.online == null;
  const exact = value => new Date(value).toLocaleString('ru-RU', {timeZone:'Europe/Moscow',day:'numeric',month:'long',year:'numeric',hour:'2-digit',minute:'2-digit'}) + ' МСК';
  if (fresh && activity.online === true) return {label:'Сейчас онлайн', detail:account.nodes?.length === 1 ? 'Подключён к VPN-серверу.' : 'Подключён хотя бы к одному серверу.', timestamp};
  if (timestamp) return {
    label:`${observed ? 'Был онлайн' : 'Подключался'}: ${ago(timestamp / 1000, now / 1000)}`,
    detail:`${observed ? 'Последняя активность' : 'Последнее подключение'}: ${exact(timestamp)}.${uncertain ? ' Текущий статус уточняется.' : ''}`,
    timestamp
  };
  return {label:uncertain ? 'Статус уточняется' : 'Подключений пока не было',
    detail:uncertain ? (account.nodes?.length === 1 ? 'Нет свежих данных сервера.' : 'Нет свежих данных обоих серверов.') : (account.nodes?.length === 1 ? 'Ещё нет данных о подключениях.' : 'На обоих серверах ещё нет данных о подключениях.'), timestamp:null};
}
export function percent(value) {
  return value != null && Number.isFinite(Number(value)) && Number(value) >= 0 && Number(value) <= 100
    ? `${Math.round(Number(value))}%` : 'Нет данных';
}
export function memoryPercent(node) {
  if (percent(node.memoryPercent) !== 'Нет данных') return percent(node.memoryPercent);
  return node.memoryUsed != null && node.memoryTotal > 0
    ? percent(node.memoryUsed / node.memoryTotal * 100) : 'Нет данных';
}
export function countLabel(count, forms = ['клиент','клиента','клиентов']) {
  const n = Math.abs(count), last = n % 10, tail = n % 100;
  return `${count} ${forms[tail >= 11 && tail <= 14 ? 2 : last === 1 ? 0 : last >= 2 && last <= 4 ? 1 : 2]}`;
}
export const profileAvailable = (a, now = Date.now()) => !a.deleted && a.expireTime >= now;
export function visibleJob(state, now = Date.now() / 1000) {
  return activeJob(state) || state?.jobs?.find(j => now - (j.finished || j.created) < 120);
}
export const activeJob = state => state?.jobs?.find(j => ['queued', 'running'].includes(j.status));
export function clientComment(account) {
  const value = typeof account.remark === 'string' ? account.remark : '';
  const normalized = value.trim().replace(/\s+/g, ' ').toLowerCase();
  return ['telegram owner bot', 'telegram bot owner'].includes(normalized) ? '' : value;
}
export function commentUpdate(account, value) {
  // Hiding a legacy label must not overwrite stored metadata on unrelated edits.
  return value === clientComment(account) ? {} : {remark:value};
}
export function clientEditValues(account) {
  return {gb:account.quota < 0 ? 0 : account.quota / 1024**3,
    devices:account.deviceNo, remark:clientComment(account)};
}
export function clientExpiryLabel(account, now = Date.now()) {
  const expiry = account.expireTime;
  if (typeof expiry !== 'number' || !Number.isFinite(expiry) || expiry <= 0) return 'Нет данных о сроке';
  if (expiry >= 253370736000000) return 'Без срока';
  const date = new Date(expiry).toLocaleString('ru-RU', {timeZone:'Europe/Moscow',day:'numeric',month:'long',year:'numeric',hour:'2-digit',minute:'2-digit'});
  return `${expiry < now ? 'Срок истёк' : 'Доступ до'} ${date} МСК`;
}
export function clientEditPatch(account, values) {
  const original = clientEditValues(account), patch = {};
  if (values.expiry_mode === 'unlimited') {
    if (account.expireTime < 253370736000000) patch.days = 0;
  } else if (values.expiry_mode === 'days') {
    if (!Number.isInteger(values.days) || values.days < 1 || values.days > 3650) throw new Error('Новый срок: от 1 до 3650 целых дней.');
    patch.days = values.days;
  } else if (values.expiry_mode != null && values.expiry_mode !== 'keep') throw new Error('Выбери, как изменить срок.');
  for (const [key,min,max] of [['gb',0,100000],['devices',1,100]]) {
    if (!(key in values) || values[key] === original[key]) continue;
    if (!Number.isInteger(values[key]) || values[key] < min || values[key] > max) throw new Error(key === 'gb' ? 'Лимит: от 0 до 100000 целых ГБ.' : 'Устройств: от 1 до 100.');
    patch[key] = values[key];
  }
  if ('remark' in values) Object.assign(patch, commentUpdate(account, values.remark));
  return patch;
}
export function nodeTraffic(node) {
  const valid = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;
  return node && valid(node.upload) && valid(node.download) ? node.upload + node.download : null;
}
export function clientTraffic(account) {
  const nodes = account.nodes || ['primary','backup'];
  const primary = account.homeNode === 'backup' ? null : nodeTraffic(account);
  const backup = account.homeNode === 'backup' ? nodeTraffic(account) : nodeTraffic(account.replica);
  const known = nodes.map(node => node === 'primary' ? primary : backup).filter(value => value != null);
  return {primary, backup, total:known.length ? known.reduce((a,b) => a + b, 0) : null,
    complete:known.length === nodes.length};
}
export function trafficAmount(value) {
  return value == null ? 'Нет данных' : value > 0 && value < 1024 ** 2 ? '<1 МБ' : bytes(value);
}
export function trafficLabel(account) {
  const usage = clientTraffic(account);
  return (usage.total != null && !usage.complete ? 'от ' : '') + trafficAmount(usage.total);
}
export function trafficQuota(node) {
  const used = nodeTraffic(node), limit = node?.quota;
  if (used == null || typeof limit !== 'number' || !Number.isFinite(limit) || limit < 0) return null;
  return {used, limit, percent:limit === 0 ? 100 : Math.min(100, used / limit * 100)};
}
export function clientLimitLabel(account) {
  if (account.nodes?.length === 1) return account.quota < 0 ? 'Без лимита' : bytes(account.quota);
  const primary = account.quota, backup = account.replica?.quota;
  if (typeof primary !== 'number' || typeof backup !== 'number' || !Number.isFinite(primary) || !Number.isFinite(backup)) return 'Лимиты по серверам';
  if (primary < 0 && backup < 0) return 'Без лимита';
  return primary === backup && primary >= 0 ? `${bytes(primary)} на сервер` : 'Разные лимиты';
}
export function profileScopes(account) {
  const nodes = account.nodes || ['primary','backup'];
  return nodes.length === 2 ? ['both','primary','backup'] : nodes;
}
export const scopeTitle = scope => ({both:'Оба сервера',primary:'Основной сервер',backup:'Резервный сервер'}[scope] || 'Серверы');
export function filterClients(rows, search, filter, sort = 'name', now = Date.now()) {
  const text = search.trim().toLowerCase();
  return rows.filter(a => (!text || `${a.username} ${clientComment(a)}`.toLowerCase().includes(text)) &&
    (filter === 'all' || (filter === 'online' && clientState(a, now).label === 'Подключён') ||
      (filter === 'disabled' && a.deleted) || (filter === 'expired' && a.expireTime < now)))
    .sort((a,b) => {
      if (sort === 'recent' || sort === 'oldest') {
        const time = account => {
          const activity = clientActivity(account, now);
          return activity.label === 'Сейчас онлайн' ? now : activity.timestamp;
        };
        const av = time(a), bv = time(b);
        if (av == null && bv != null) return 1;
        if (bv == null && av != null) return -1;
        if (av != null && bv != null && av !== bv) return sort === 'recent' ? bv - av : av - bv;
      }
      if (sort === 'traffic') {
        const av = clientTraffic(a).total, bv = clientTraffic(b).total;
        if (av == null && bv != null) return 1;
        if (bv == null && av != null) return -1;
        if (av != null && bv != null && av !== bv) return bv - av;
      }
      return a.username.localeCompare(b.username);
    });
}
