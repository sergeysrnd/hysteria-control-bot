// Keep the real HTTP filename available to Telegram and older embedded browsers.
function profileLink(download, origin) {
  const name = download?.name;
  if (typeof name !== 'string' || !/^[A-Za-z0-9_.-]+\.json$/i.test(name)) throw new Error('Не удалось определить имя файла настроек. Скачай его заново.');
  const url = new URL(download.url);
  if (url.origin !== origin || url.username || url.password || !url.pathname.startsWith('/api/download/') || !url.pathname.endsWith('/' + name)) throw new Error('Ссылка на файл настроек недействительна. Скачай его заново.');
  return {url:url.href, name};
}

export function saveProfile(download, {telegram, document, origin, cancelled = () => {}, completed = () => {}}) {
  const {url,name} = profileLink(download, origin);
  if (telegram?.platform === 'android') {
    throw new Error('На Android получи файл в чат кнопкой «Получить файл в Telegram».');
  }
  if (telegram?.isVersionAtLeast?.('8.0') && telegram.downloadFile) {
    telegram.downloadFile({url, file_name:name}, accepted => {if (!accepted) cancelled(); completed(accepted);});
    return;
  }
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.rel = 'noopener';
  link.hidden = true;
  document.body.append(link);
  try { link.click(); } finally { link.remove(); }
  completed(true);
}

const ownerKey = owner => `${owner?.id}:${owner?.mode}:${owner?.scope || 'both'}:${owner?.revision}`;

export class ProfileDownload {
  constructor({origin, request = (url,options) => globalThis.fetch(url,options), now = Date.now, changed = () => {}}) {
    Object.assign(this, {origin,request,now,changed});
    this.sequence = 0;
    this.state = {phase:'idle'};
  }
  begin(owner) {
    this.sequence++;
    this.state = {phase:'preparing',owner:ownerKey(owner)};
    this.changed();
  }
  attach(owner, jobId) {
    if (this.state.owner === ownerKey(owner)) this.state.jobId = jobId;
  }
  fail(message) {
    this.sequence++;
    this.state = {...this.state,phase:'error',download:null,message};
    this.changed();
  }
  clear() {
    this.sequence++;
    this.state = {phase:'idle'};
    this.changed();
  }
  view(owner) {
    if (this.state.owner !== ownerKey(owner)) return {phase:'idle'};
    if (this.state.phase === 'ready' && this.now() >= this.state.expiresAt - 5000) return {phase:'expired',message:'Ссылка истекла. Подготовь файл заново.'};
    return this.state;
  }
  async check(jobId, download) {
    if (this.state.jobId !== jobId || this.state.phase !== 'preparing') return;
    const sequence = this.sequence;
    this.state = {...this.state,phase:'checking'};
    this.changed();
    try {
      const {url,name} = profileLink(download, this.origin);
      const response = await this.request(url, {method:'HEAD',cache:'no-store',signal:AbortSignal.timeout(30000)});
      if (sequence !== this.sequence) return;
      if (!response.ok) throw new Error(response.status === 410 ? 'Ссылка истекла. Подготовь файл заново.' : 'Не удалось получить файл настроек. Подготовь его заново.');
      if (!response.headers.get('Content-Type')?.startsWith('application/json') ||
          !response.headers.get('Content-Disposition')?.includes(`filename="${name}"`)) throw new Error('Сервер не вернул файл настроек JSON. Подготовь его заново.');
      const expiresAt = download.expires * 1000;
      if (!Number.isFinite(expiresAt) || this.now() >= expiresAt - 5000) throw new Error('Ссылка истекла. Подготовь файл заново.');
      this.state = {...this.state,phase:'ready',download:{...download,url,name},expiresAt};
    } catch (error) {
      if (sequence !== this.sequence) return;
      this.state = {...this.state,phase:'error',download:null,message:error instanceof TypeError || error.name === 'TimeoutError' ? 'Не удалось проверить файл. Подготовь его ещё раз.' : error.message};
    }
    this.changed();
  }
  save(owner, environment) {
    const view = this.view(owner);
    if (view.phase !== 'ready') {
      if (view.phase === 'expired') this.fail(view.message);
      return false;
    }
    const sequence = this.sequence;
    this.state = {...this.state,phase:'saving'};
    this.changed();
    try {
      // Deliberately synchronous: no HEAD/fetch/await between this click and Telegram.
      saveProfile(view.download, {...environment,origin:this.origin,completed:accepted => {
        if (sequence !== this.sequence) return;
        this.state = accepted ? {phase:'done',owner:this.state.owner} : {...this.state,phase:'ready'};
        this.changed();
      }});
    } catch (error) {
      this.fail(error.message);
    }
    return true;
  }
}
