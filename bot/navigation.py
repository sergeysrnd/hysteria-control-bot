"""A persistent Telegram control message; documents and alerts stay separate."""
import copy
import logging
import secrets
import time
from rich_messages import build_message, can_fallback


def enhance_bot(Base,UserError,NO_EXPIRY):
    class NavigationBot(Base):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs)
            saved=self.store.read('navigation.json',{})
            self.screen_id=saved.get('message_id')
            self.list_context=saved.get('list',{'page':0,'mode':'all'})
            self._payload=None; self._rows=[]; self._interaction=False; self._notice=''; self._card=None; self._section='menu'; self._creating=False
            self.rich_messages=bool(self.s.get('rich_messages',False))

        def send_screen(self,method,payload):
            if not self.rich_messages:
                return self.telegram(method,payload)
            try:
                content=build_message(payload['text'],payload['reply_markup']['inline_keyboard'],
                    section=self._section,card=self._card,settings=self.s,
                    probe=self.store.read('probe.json',None) if self._section=='menu' else None)
            except (ValueError,KeyError,TypeError):
                logging.warning('Rich presentation unavailable; using classic menu')
                return self.telegram(method,payload)
            wire={'chat_id':payload['chat_id'],'rich_message':content}
            # Clear an old inline keyboard when converting its message to Rich.
            if method=='editMessageText':
                wire.update(message_id=payload['message_id'],reply_markup={'inline_keyboard':[]})
            try:
                result=self.telegram('sendRichMessage' if method=='sendMessage' else method,wire)
                logging.info('Bot control message rendered: rich')
                return result
            except RuntimeError as error:
                if not can_fallback(error):
                    raise
                self.rich_messages=False
                logging.warning('Rich presentation rejected; using classic menu')
                return self.telegram(method,payload)

        def fresh_menu(self):
            # /start must be visible at the bottom, even when the menu is unchanged.
            # Publish/persist the replacement before retiring the previous screen.
            old=(self.screen_id,self._payload,self._rows,self._section)
            self.screen_id=None;self._payload=None
            try:
                self.menu()
            except Exception:
                if self.screen_id is None:
                    self.screen_id,self._payload,self._rows,self._section=old
                raise
            if old[0] and old[0]!=self.screen_id:
                try:
                    self.telegram('deleteMessage',{'chat_id':self.s['owner_id'],'message_id':old[0]})
                except RuntimeError:
                    # Old/deleted messages and unavailable cleanup must not trap /start.
                    try:
                        self.telegram('editMessageReplyMarkup',{'chat_id':self.s['owner_id'],'message_id':old[0],
                            'reply_markup':{'inline_keyboard':[]}})
                    except RuntimeError:pass

        def persist_navigation(self):
            self.store.write('navigation.json',{'message_id':self.screen_id,'list':self.list_context})

        def buttons(self,text,rows):
            rows=copy.deepcopy(rows)
            if self._card:
                a=self._card; aid=str(a['id']); changed=[]
                for row in rows:
                    new=[]
                    for label,data in row:
                        if data.startswith('extend:') and a['expireTime']>=NO_EXPIRY: continue
                        if data.startswith('edit:'):
                            changed.append([('Изменить срок','editdays:'+aid),('Изменить лимит','editgb:'+aid)]); continue
                        if data.startswith('list:'): label,data='Назад к списку','listback'
                        new.append((label,data))
                    if new: changed.append(new)
                rows=changed
            rows=[[('Назад' if data==row[-1][1] else label,data) for label,data in row if not data.startswith('opconfirm:')] if any(data.startswith('opconfirm:') and data.split(':',1)[1] not in self.pending for _,data in row) else row for row in rows]
            if self._section in ('protocol','paneltools','backups','logs','notices','history','inventory'):
                rows=[[('Назад к настройкам','settings') if data=='menu' else (label,data) for label,data in row] for row in rows]
            if self._notice and self._notice!=text:
                text=self._notice+'\n\n'+text; self._notice=''
            text=text[:4000]
            payload={'chat_id':self.s['owner_id'],'text':text,'reply_markup':{'inline_keyboard':[[({'text':label,'web_app':{'url':'https://tgbot.batldc.ru/'}} if data=='miniapp:open' else {'text':label,'callback_data':data}) for label,data in row] for row in rows]},'link_preview_options':{'is_disabled':True}}
            self._rows=rows
            if self.screen_id and payload==self._payload: return {'message_id':self.screen_id}
            if self.screen_id:
                try:
                    result=self.send_screen('editMessageText',dict(payload,message_id=self.screen_id))
                    self._payload=payload; return result
                except RuntimeError as error:
                    description=getattr(error,'description','').lower()
                    if 'message is not modified' in description:
                        self._payload=payload; return {'message_id':self.screen_id}
                    if not any(x in description for x in ('message to edit not found',"message can't be edited",'message_id_invalid')): raise
                    self.screen_id=None
            result=self.send_screen('sendMessage',payload)
            self.screen_id=result.get('message_id') if isinstance(result,dict) else None
            self._payload=payload; self.persist_navigation(); return result

        def say(self,text):
            if not self._interaction or 'hysteria2://' in text or 'hy2://' in text:
                return super().say(text)
            self._notice=text[:1800]
            return self.buttons(text[:3800],self._rows or [[('Главная','menu')]])

        def menu(self):
            self.dialog=None; self.actions.clear(); self.pending.clear(); self._section='menu'
            self.buttons('Управление VPN. Выбери действие:',[
                [('Открыть мини-приложение','miniapp:open')],
                [('Клиенты','listback'),('Добавить клиента','add')],
                [('Состояние сервера','status'),('Проверить подключение','check')],
                [('Настройки и обслуживание','settings'),('Помощь','help')]])

        def settings_menu(self):
            self.dialog=None; self.pending.clear(); self._section='settings'
            self.buttons('Настройки и обслуживание:',[
                [('Протокол','protocol'),('Панель','paneltools')],
                [('Резервные копии','backups'),('Логи','logs')],
                [('Уведомления','notices'),('Журнал действий','history')],
                [('Возможности','inventory'),('Главная','menu')]])

        def clients(self,page=None,mode=None):
            self.dialog=None; self.actions.clear(); self.pending.clear(); self._section='clients'
            context=self.list_context
            if mode is None: mode=context.get('mode','all')
            if page is None: page=context.get('page',0)
            rows=[a for a in self.panel.accounts() if a['role']!='admin']; now=time.time()*1000
            if mode=='online': rows=[a for a in rows if a.get('online')]
            elif mode=='expired': rows=[a for a in rows if a['expireTime']<now]
            elif mode=='disabled': rows=[a for a in rows if a['deleted']]
            elif mode.startswith('search:'):
                search=mode.split(':',1)[1].lower(); rows=[a for a in rows if search in a['username'].lower() or search in a.get('remark','').lower()]
            rows.sort(key=lambda a:a['username']); page=max(0,min(int(page),max(0,(len(rows)-1)//8)))
            self.list_context={'page':page,'mode':mode}; self.persist_navigation()
            def label(a):
                state='отключён' if a['deleted'] else ('срок истёк' if a['expireTime']<now else ('лимит исчерпан' if a['quota']>=0 and a['download']+a['upload']>=a['quota'] else ('онлайн' if a.get('online') else '')))
                return a['username']+(' · '+state if state else '')
            keys=[[(label(a),'card:'+str(a['id']))] for a in rows[page*8:page*8+8]]
            nav=[]
            if page: nav.append(('Предыдущая','navpage:'+str(page-1)))
            if (page+1)*8<len(rows): nav.append(('Следующая','navpage:'+str(page+1)))
            if nav: keys.append(nav)
            keys.extend([[('Все','filter:all:0'),('Онлайн','filter:online:0')],[('Истёкшие','filter:expired:0'),('Отключённые','filter:disabled:0')],[('Поиск','search'),('Добавить','add')],[('Главная','menu')]])
            title='Поиск: '+mode.split(':',1)[1] if mode.startswith('search:') else {'all':'Все клиенты','online':'Онлайн','expired':'Истёкшие','disabled':'Отключённые'}.get(mode,'Клиенты')
            self.buttons(title+f' · {len(rows)}\nСтраница {page+1} из {max(1,(len(rows)+7)//8)}',keys)

        def card(self,a):
            self._section='card'; self._card=a
            try: return super().card(a)
            finally: self._card=None

        def single_edit(self,a,step):
            self.pending.clear(); self.dialog={'kind':'edit','single':step,'step':step,'days':'keep','gb':'keep','id':str(a['id']),'name':a['username'],'expected':self.fingerprint(a),'token':secrets.token_hex(8),'until':time.time()+600}
            self.edit_prompt()

        def choose_client(self,action,page=0):
            if action not in ('profiles','disable'): raise UserError('Открой выбор клиента заново.')
            self.dialog=None
            rows=[a for a in self.panel.accounts() if a.get('role')!='admin' and (action!='disable' or not a['deleted'])]
            rows.sort(key=lambda a:a['username'].lower())
            page=max(0,min(page,max(0,(len(rows)-1)//8)))
            keys=[[(a['username'],action+':'+str(a['id']))] for a in rows[page*8:page*8+8]]
            nav=[]
            if page: nav.append(('Предыдущая',f'pick:{action}:{page-1}'))
            if (page+1)*8<len(rows): nav.append(('Следующая',f'pick:{action}:{page+1}'))
            if nav: keys.append(nav)
            keys.append([('Главная','menu')])
            self.buttons(('Чьи настройки получить?' if action=='profiles' else 'Кого отключить? После выбора потребуется подтверждение.')+f'\nСтраница {page+1} из {max(1,(len(rows)+7)//8)}'+('' if rows else '\nПодходящих клиентов нет.'),keys)

        def prompt(self,step):
            if step!='days': return super().prompt(step)
            token=self.dialog['token']
            self.buttons('Выбери условия доступа. Можно сразу создать клиента без срока и лимита или настроить ограничения.',[
                [('Без срока и лимита','quickcreate:'+token)],
                [('Без срока, выбрать лимит','days:'+token+':0'),('30 дней','days:'+token+':30')],
                [('Отмена','menu')]])

        def issue(self,a):
            if self._creating:
                return self.profiles(a)
            return super().issue(a)

        def dialog_input(self,text):
            d=self.dialog
            if d and d.get('single')=='days' and d['step']=='days':
                if d['until']<time.time(): raise UserError('Диалог завершён. Открой карточку заново.')
                if text!='keep' and (not text.isascii() or not text.isdigit() or not 0<=int(text)<=3650): raise UserError('Срок: 0–3650 дней. 0 = без срока.')
                d['days']=text if text=='keep' else int(text); d['step']='gb'
                return super().dialog_input('keep')
            if d and d.get('kind')=='search': self.list_context={'page':0,'mode':'all'}
            return super().dialog_input(text)

        def callback(self,query):
            msg=query.get('message',{}); sender=query.get('from',{}); chat=msg.get('chat',{})
            if sender.get('id')!=self.s['owner_id'] or sender.get('is_bot') or chat.get('type')!='private' or chat.get('id')!=self.s['owner_id']: return
            data=query.get('data',''); mid=msg.get('message_id')
            if query.get('id')!='command' and self.screen_id and mid and mid!=self.screen_id:
                try:
                    self.telegram('answerCallbackQuery',{'callback_query_id':query['id'],'text':'Это старое меню. Открой /start.'})
                except RuntimeError:
                    # An expired notification must never keep this update at the queue head.
                    pass
                return
            previous=self._interaction; self._interaction=True; self._notice=''
            try:
                if data.startswith('pick:'):
                    self.acknowledge(query)
                    _,action,page=data.split(':')
                    return self.choose_client(action,int(page))
                if data in ('settings','listback','help') or data.startswith(('navpage:','editdays:','editgb:','quickcreate:')):
                    self.acknowledge(query)
                    if data=='settings': self.settings_menu()
                    elif data=='listback': self.clients()
                    elif data=='help': self.buttons('Клиенты: доступ, срок, лимит и выдача профиля.\nСостояние сервера: ресурсы и службы.\nПроверка подключения выполняется с VPS.\nРасширенные функции находятся в настройках.\nМеню можно открыть командой /start.',[[('Главная','menu')]])
                    elif data.startswith('navpage:'): self.clients(int(data.split(':')[1]))
                    elif data.startswith('quickcreate:'):
                        d=self.dialog
                        if not d or d.get('step')!='days' or d.get('token')!=data.split(':',1)[1] or d['until']<time.time(): raise UserError('Кнопка устарела. Открой добавление клиента заново.')
                        d.update(days=0,gb=0,step='create')
                        self.buttons('Создать client_'+d['name']+' без срока и лимита?',[[('Создать','create:'+d['token']),('Отмена','menu')]])
                    else: action,aid=data.split(':'); self.single_edit(self.by_id(aid),'days' if action=='editdays' else 'gb')
                else:
                    if data.startswith('list:'): self.acknowledge(query); return self.clients()
                    if data=='menu': self._section='menu'
                    elif data in ('protocol','paneltools','backups','logs','notices','history','inventory'): self._section=data
                    elif data in ('status','check','add'): self._section=data
                    return super().callback(query)
            except (ValueError,UserError) as error:
                self.say(str(error) if isinstance(error,UserError) else 'Открой раздел заново.')
            finally: self._interaction=previous; self._notice=''

        def handle(self,update):
            if 'callback_query' in update: return self.callback(update['callback_query'])
            msg=update.get('message',{}); sender=msg.get('from',{}); chat=msg.get('chat',{})
            if sender.get('id')!=self.s['owner_id'] or sender.get('is_bot') or chat.get('type')!='private' or chat.get('id')!=self.s['owner_id']: return
            parts=msg.get('text','').strip().split(maxsplit=1)
            command=(parts[0].split('@')[0].lower()+(' '+parts[1] if len(parts)>1 else '')) if parts else ''
            previous=self._interaction; self._interaction=True; self._notice=''
            was_creating=self._creating
            if command.split(' ',1)[0]=='/add': self._creating=True
            if command in ('/status','/check','/history'): self._section=command[1:]
            try:
                if command=='/start': return self.fresh_menu()
                if command=='/cancel':
                    if self.dialog and self.dialog.get('id'): return self.card(self.by_id(self.dialog['id']))
                    return self.menu()
                if command=='/help': return self.callback({'id':'command','from':sender,'message':msg,'data':'help'})
                if command=='/users': return self.clients(0,'all')
                if command in ('/menu','/settings','/add'):
                    self.dialog=None
                    return self.callback({'id':'command','from':sender,'message':msg,'data':{'/menu':'menu','/settings':'settings','/add':'add'}[command]})
                if command in ('/config','/disable'):
                    return self.choose_client('profiles' if command=='/config' else 'disable')
                return super().handle(update)
            finally: self._interaction=previous; self._notice=''; self._creating=was_creating

    return NavigationBot
