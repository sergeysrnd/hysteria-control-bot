// Keep the real HTTP filename available to Telegram and older embedded browsers.
export function saveProfile(download, {telegram, document, origin, cancelled = () => {}}) {
  const name = download?.name;
  if (typeof name !== 'string' || !/^[A-Za-z0-9_.-]+\.json$/i.test(name)) throw new Error('Не удалось определить имя файла настроек. Скачай его заново.');
  const url = new URL(download.url);
  if (url.origin !== origin || url.username || url.password || !url.pathname.startsWith('/api/download/') || !url.pathname.endsWith('/' + name)) throw new Error('Ссылка на файл настроек недействительна. Скачай его заново.');
  if (telegram?.isVersionAtLeast?.('8.0') && telegram.downloadFile) {
    telegram.downloadFile({url:url.href, file_name:name}, accepted => {if (!accepted) cancelled();});
    return;
  }
  const link = document.createElement('a');
  link.href = url.href;
  link.download = name;
  link.rel = 'noopener';
  link.hidden = true;
  document.body.append(link);
  try { link.click(); } finally { link.remove(); }
}
