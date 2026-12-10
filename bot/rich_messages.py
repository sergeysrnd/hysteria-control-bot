"""Pure Rich Messages presentation. Never runs actions or reads production state."""
import copy
import datetime
import re
import time


def paragraph(text):
    return {'type': 'paragraph', 'text': str(text)}


def heading(text):
    return {'type': 'heading', 'text': str(text), 'size': 5}


def table(rows):
    return {'type': 'table', 'is_compact': True,
            'cells': [[{'text': str(value)} for value in row] for row in rows]}


def details(title, blocks):
    return {'type': 'details', 'summary': title, 'blocks': blocks}


def pair(line):
    return line.split(': ', 1) if ': ' in line else [line, '']


def paragraphs(text):
    return [paragraph(chunk) for chunk in text.split('\n\n') if chunk.strip()]


def title_body(text):
    first, _, rest = text.partition('\n')
    if len(first) > 100:
        return paragraphs(text)
    return [heading(first)] + paragraphs(rest.strip())


def button(original):
    result = copy.deepcopy(original)
    data = result.get('callback_data', '')
    label = result['text']
    if data.startswith(('profiles:', 'config:')) or data in ('add', 'backupmake', 'check'):
        result['style'] = 'primary'
    elif data.startswith(('disable:', 'delete:', 'reset:', 'rotate:', 'kick:')) or data in ('stopproto', 'restart', 'panelrestart'):
        result['style'] = 'danger'
    elif data.startswith('enable:'):
        result['style'] = 'success'
    elif data in ('menu', 'settings', 'listback') or data.startswith(('card:', 'list:', 'navpage:')):
        result['style'] = 'link'
    if data.startswith('config:'):
        result['text'] = 'Весь интернет'
    elif data.startswith('split:'):
        result['text'] = 'По списку IP'
    elif data == 'backupmake':
        result['text'] = 'Создать копию'
    elif data.startswith('native:'):
        result['text'] = 'Получить архив Hysteria'
    elif data == 'miniapp:open':
        result['text'] = 'Открыть мини-приложение'
    # A web_app has no callback data. Telegram permits link style only for callbacks.
    if not data and result.get('style') == 'link':
        result.pop('style')
    return result


def buttons(rows):
    return [{'type': 'buttons', 'buttons': [button(b) for b in row]}
            for row in rows if row]


def partition(rows, classify):
    groups = {}
    for row in rows:
        # Group individual buttons so mixed rows never hide/drop an action.
        for b in row:
            groups.setdefault(classify(b.get('callback_data', '')), []).append(b)
    return groups


def in_rows(items, width=2):
    return [items[i:i+width] for i in range(0, len(items), width)]


def menu_blocks(text, rows, settings, probe):
    blocks = [heading('Hysteria2 · управление VPN')]
    if settings.get('server'):
        blocks.append(paragraph('Сервер: ' + settings['server']))
    if probe and isinstance(probe.get('checked'), (int, float)):
        age = time.time() - probe['checked']
        stamp = datetime.datetime.fromtimestamp(probe['checked'],
            datetime.timezone(datetime.timedelta(hours=3))).strftime('%d.%m %H:%M МСК')
        label = ('Последняя проверка прошла' if probe.get('ok') else 'Последняя проверка не прошла')
        blocks.append(paragraph(label + ' · ' + stamp + ('\nДанные проверки устарели.' if age > 600 else '')))
    flat = partition(rows, lambda data: 'extra' if data in ('settings', 'help') else 'app' if not data else 'main')
    blocks += buttons(in_rows(flat.get('main', [])))
    if flat.get('extra'):
        blocks.append(details('Настройки и помощь', buttons(in_rows(flat['extra']))))
    blocks += buttons(in_rows(flat.get('app', []), 1))
    return blocks


def status_blocks(text, rows):
    resources, services, clients, network, notes, other = [], [], [], [], [], []
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith(('Сервер:', 'Работает:', 'CPU:', 'Нагрузка ', 'Память:', 'Swap:', 'Диск:')):
            resources.append(pair(line))
        elif line.startswith(('H‑UI:', 'Hysteria:', 'Бот:', 'UDP ')):
            services.append(pair(line))
        elif line.startswith(('Клиенты:', 'Онлайн:', 'Трафик клиентов')):
            clients.append(pair(line))
        elif line.startswith(('Сеть ', 'Скорость ')):
            network.append(paragraph(line))
        elif line.startswith(('Последняя проверка', 'Уведомления:')):
            notes.append(paragraph(line))
        elif re.search(r'\b(?:Ubuntu|Debian|Linux)\b', line):
            resources.append(['ОС', line])
        else:
            other.append(paragraph(line))
    blocks = [heading('Состояние сервера')]
    blocks += [table(services)] if services else []
    blocks += [table(clients)] if clients else []
    blocks += [details('Ресурсы VPS', [table(resources)])] if resources else []
    blocks += [details('Сеть и мониторинг', network + notes)] if network or notes else []
    return blocks + other + buttons(rows)


def card_blocks(text, rows, card):
    lines = [line for line in text.splitlines() if line.strip()]
    values = dict(pair(line) for line in lines if ': ' in line)
    blocks = [heading(values.get('Клиент', card.get('username', 'Клиент')))]
    if values.get('Доступ'):
        blocks.append(paragraph('Доступ: ' + values['Доступ']))
    if values.get('Комментарий'):
        blocks.append(paragraph(values['Комментарий']))
    primary = []
    if 'download' in card and 'upload' in card:
        primary.append(['Трафик', '{:.2f} ГБ'.format((card['download'] + card['upload'])/1024**3)])
    for key in ('Срок', 'Лимит', 'Устройств сейчас', 'Сейчас устройств'):
        if key in values:
            primary.append([key, values[key]])
    if primary:
        blocks.append(table(primary))
    extra = [pair(line) for line in lines if line.startswith(('Скачано:', 'Отправлено:', 'Последнее подключение:', 'Временная блокировка'))]
    if extra:
        blocks.append(details('Подробности подключения', [table(extra)]))
    # Preserve every original line that was not represented above.
    known = {'Клиент','Доступ','Комментарий','Срок','Лимит','Устройств сейчас','Сейчас устройств',
             'Скачано','Отправлено','Последнее подключение','Временная блокировка до'}
    blocks += [paragraph(line) for line in lines if pair(line)[0] not in known
               and not line.startswith('Временная блокировка')]
    groups = partition(rows, lambda d: 'profile' if d.startswith(('profiles:', 'config:')) else 'rest')
    blocks += buttons(in_rows(groups.get('profile', []), 1))
    blocks += buttons(in_rows(groups.get('rest', [])))
    return blocks


def protocol_buttons(rows):
    def category(d):
        if d in ('obfs','hopping'): return 'main'
        if d in ('udp','dns','congestion','bandwidth','speedtest'): return 'network'
        if d in ('protocolview','protocoledit','versions'): return 'config'
        if d in ('restart','startproto','stopproto'): return 'service'
        if d in ('menu','settings'): return 'nav'
        return 'other'
    groups = partition(rows, category)
    blocks = buttons(in_rows(groups.get('main', [])))
    for key, label in [('network','Сеть и производительность'), ('config','Конфигурация и версии'), ('service','Управление службой')]:
        if groups.get(key):
            blocks.append(details(label, buttons(in_rows(groups[key]))))
    return blocks + buttons(in_rows(groups.get('other', []))) + buttons(in_rows(groups.get('nav', [])))


def client_tools(text, rows):
    def category(d):
        if d.startswith(('reset:', 'rotate:')): return 'credentials'
        if d.startswith('delete:'): return 'delete'
        return 'main'
    groups = partition(rows, category)
    blocks = title_body(text) + buttons(in_rows(groups.get('main', [])))
    for key, label in [('credentials','Пароль и счётчики'), ('delete','Удаление клиента')]:
        if groups.get(key):
            blocks.append(details(label, buttons(in_rows(groups[key]))))
    return blocks


def build_message(text, rows, section='', card=None, settings=None, probe=None):
    """Build documented InputRichMessage blocks; retain existing callback payloads."""
    settings = settings or {}
    flat = [b for row in rows for b in row]
    keys = [b.get('callback_data', '') for b in flat]
    if any(k.startswith('opconfirm:') for k in keys):
        action_rows = copy.deepcopy(rows)
        for row in action_rows:
            for b in row:
                if b.get('callback_data', '').startswith('opconfirm:'):
                    b['style'] = 'danger' if any(x in text.lower() for x in ('удалить', 'отключить', 'разорвать', 'обнулить', 'пароль', 'остановить', 'перезапуст')) else 'primary'
        blocks = [heading('Подтверждение'), {'type':'blockquote','blocks':paragraphs(text)}] + buttons(action_rows)
    elif card:
        blocks = card_blocks(text, rows, card)
    elif section == 'menu' and text.startswith('Управление VPN.'):
        blocks = menu_blocks(text, rows, settings, probe)
    elif text.startswith('Сервер:') and section == 'status':
        blocks = status_blocks(text, rows)
    elif text.startswith('Hysteria 2\nПорт:'):
        lines = text.splitlines()
        blocks = [heading('Протокол Hysteria2'), table([pair(line) for line in lines[1:] if line.strip()])] + protocol_buttons(rows)
    elif any(k.startswith('devices:') for k in keys) and any(k.startswith('rotate:') for k in keys):
        blocks = client_tools(text, rows)
    elif any(k.startswith('native:') for k in keys) and any(k.startswith('split:') for k in keys):
        main = [[b for b in flat if b.get('callback_data','').startswith(('config:', 'split:'))]]
        native = [[b for b in flat if b.get('callback_data','').startswith('native:')]]
        rest = [[b for b in row if not b.get('callback_data','').startswith(('config:','split:','native:'))] for row in rows]
        blocks = title_body(text) + buttons(main) + [details('Официальный клиент Hysteria', buttons(native))] + buttons(rest)
    elif any(k == 'backupmake' for k in keys):
        groups = partition(rows, lambda d: 'copies' if d.startswith('backup:') else 'main')
        blocks = title_body(text) + buttons(in_rows(groups.get('main', []), 1))
        if groups.get('copies'):
            blocks.append(details('Сохранённые копии', buttons(in_rows(groups['copies'], 1))))
    elif text.startswith('Уведомления\n'):
        blocks = [heading('Уведомления'), table([pair(line) for line in text.splitlines()[1:] if line.strip()])] + buttons(rows)
    else:
        blocks = title_body(text) + buttons(rows)
    validate(blocks)
    return {'blocks': blocks, 'skip_entity_detection': True}


def validate(blocks):
    total = 0
    def walk(items, depth=0):
        nonlocal total
        if depth > 12: raise ValueError('Rich presentation nesting limit')
        for block in items:
            total += 1
            if block['type'] == 'buttons':
                if not 1 <= len(block['buttons']) <= 8: raise ValueError('Rich button row size')
                for b in block['buttons']:
                    if 'callback_data' in b and not 1 <= len(b['callback_data'].encode()) <= 64:
                        raise ValueError('Rich callback length')
            walk(block.get('blocks', []), depth+1)
    walk(blocks)
    if total > 450: raise ValueError('Rich presentation block limit')


def can_fallback(error):
    """Only explicit format/method rejections; never retry uncertain network sends."""
    description = getattr(error, 'description', '').lower()
    return bool(description) and (
        description in ('not found', 'bad request: method not found') or
        any(x in description for x in ('unknown method', 'method is not supported', 'rich message', 'rich_message', 'unsupported block'))
    )
