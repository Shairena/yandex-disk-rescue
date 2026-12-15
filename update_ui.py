"""Tk front end for desktop updates. No automated installation."""
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
from tkinter.scrolledtext import ScrolledText
import webbrowser

from desktop_updates import GUI, PAGE, PRODUCT_NAME, KEEPER, install, latest_release, numbers, clean_retired
from version import VERSION


class UpdateButton(ttk.Button):
    def __init__(self, parent, app, directory, idle, *, smoke=False):
        super().__init__(parent, command=self.open)
        self.app, self.idle = app, idle
        self.cache = Path(directory) / 'desktop-updates.json'
        self.portable = (os.name == 'nt' and getattr(sys, 'frozen', False)
                         and Path(sys.executable).name.lower() == GUI.lower())
        self.root_dir = Path(sys.executable).resolve().parent
        self.events = queue.SimpleQueue()
        self.cancel = threading.Event()
        self.panel = self.release = None
        self.checking = self.installing = self.installed = False
        self.last = 0
        self.status = tk.StringVar(value='Автоматическая проверка работает, пока программа запущена.')
        self.daily = tk.BooleanVar(value=True)
        self.smoke = smoke
        if not smoke:
            self.load()
            if self.portable:
                try:
                    clean_retired(self.root_dir)
                except OSError:
                    pass
            self.app.after(5000, self.timer)
        self.refresh()

    def load(self):
        try:
            entry = json.loads(self.cache.read_text('utf-8'))
            self.daily.set(entry.get('daily') is not False)
            if entry.get('current') == VERSION and 0 < entry['checked'] <= time.time():
                self.last = entry['checked']
                self.status.set('Последняя проверка: ' + time.strftime('%d.%m.%Y %H:%M', time.localtime(self.last)))
                cached = entry.get('release')
                if (isinstance(cached, dict) and numbers(cached['version']) > numbers(VERSION)
                        and isinstance(cached['notes'], str) and type(cached['size']) is int
                        and isinstance(cached['preview'], bool)):
                    self.release = cached
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            pass

    def save(self):
        tmp = self.cache.with_suffix(f'.{os.getpid()}.tmp')
        try:
            tmp.write_text(json.dumps(dict(daily=self.daily.get(), current=VERSION, checked=self.last,
                                           release=self.release), ensure_ascii=False), 'utf-8')
            os.replace(tmp, self.cache)
        except OSError:
            self.status.set('Не удалось сохранить время проверки и настройки.')

    def timer(self):
        if self.daily.get() and not self.installed and time.time() - self.last >= 86400:
            self.check()
        self.app.after(60000, self.timer)

    def open(self):
        if self.panel is not None:
            self.panel.lift()
            return
        win = self.panel = tk.Toplevel(self.app)
        win.title('Обновления · ' + PRODUCT_NAME)
        win.transient(self.app)
        win.minsize(480, 320)
        box = ttk.Frame(win, padding=16)
        box.pack(fill='both', expand=True)
        self.title = ttk.Label(box, font=('Segoe UI', 13, 'bold'))
        self.title.pack(anchor='w')
        ttk.Label(box, text='Сейчас запущена версия ' + VERSION).pack(anchor='w', pady=(3, 10))
        self.notes = ScrolledText(box, width=68, height=13, wrap='word', borderwidth=1,
                                  font=('Segoe UI', 10), padx=10, pady=8)
        buttons = ttk.Frame(box)
        buttons.pack(side='bottom', fill='x')
        self.check_btn = ttk.Button(buttons, text='Проверить сейчас', command=self.check)
        self.check_btn.pack(side='left')
        ttk.Button(buttons, text='Открыть GitHub', command=lambda: webbrowser.open(PAGE)).pack(side='left', padx=6)
        self.apply_btn = ttk.Button(buttons, command=self.apply)
        self.apply_btn.pack(side='right')
        info = ttk.Label(box, textvariable=self.status, wraplength=440)
        info.pack(side='bottom', anchor='w', pady=(0, 10))
        box.bind('<Configure>', lambda ev: info.configure(wraplength=max(200, ev.width - 34)))
        ttk.Checkbutton(box, text='Проверять GitHub раз в сутки', variable=self.daily,
                        command=self.save).pack(side='bottom', anchor='w', pady=(10, 4))
        self.notes.pack(fill='both', expand=True)
        win.protocol('WM_DELETE_WINDOW', self.dismiss)
        win.bind('<Escape>', lambda _: self.dismiss())
        self.refresh()
        win.update_idletasks()
        win.minsize(max(480, buttons.winfo_reqwidth()+40), max(320, win.winfo_reqheight()-self.notes.winfo_reqheight()+108))
        if not self.release and not self.installed and not self.smoke and not self.last:
            self.check()

    def dismiss(self):
        if self.installing:
            self.cancel.set()
            self.status.set('Ожидание остановки загрузки или завершения установки…')
            return
        self.panel.destroy()
        self.panel = None

    def refresh(self):
        release = self.release
        self.configure(text=('Перезапустите программу' if self.installed else
                       'Доступна ' + release['version'] if release else 'Обновления · ' + VERSION))
        if self.panel is None:
            return
        heading = 'Проверка обновлений'
        text = 'При проверке загружается список выпусков с GitHub. Личные данные приложения не отправляются.'
        if self.installed:
            heading = 'Обновление установлено'
            text = ('Выберите «Выход» в меню значка Keeper у часов и откройте программу снова.' if KEEPER
                    else 'Закройте окно и откройте программу снова.')
            text += ' Для обновления команд MCP перезапустите подключение в Codex.'
        elif release:
            heading = 'Версия ' + release['version'] + (' · предварительная' if release['preview'] else '')
            text = release['notes'] or 'Описание доступно на странице выпуска.'
        elif self.last:
            heading = 'Версия ' + VERSION
        self.title.configure(text=heading)
        self.notes.configure(state='normal')
        self.notes.delete('1.0', 'end')
        self.notes.insert('end', text)
        self.notes.configure(state='disabled')
        locked = self.installing or self.checking or self.installed
        self.check_btn.configure(state='disabled' if locked else 'normal')
        self.apply_btn.configure(text='Установить' if self.portable else 'Скачать вручную',
                                 state='normal' if release and not locked else 'disabled')

    def check(self):
        if self.checking or self.installing or self.installed or self.smoke:
            return
        self.checking = True
        self.last = time.time()
        self.save()
        self.status.set('Проверяю GitHub…')
        self.run(lambda: latest_release(VERSION))

    def apply(self):
        if not self.release or self.checking or self.installing or self.installed or self.smoke:
            return
        if not self.portable:
            webbrowser.open(PAGE)
            return
        if not self.idle():
            self.status.set('Дождитесь окончания работы приложения и повторите установку.')
            return
        release = self.release
        if not messagebox.askyesno('Установить обновление',
                f"Скачать {release['size']/1048576:.1f} МиБ и установить версию {release['version']}?\n\n"
                'Программа проверит запуск. В случае ошибки она попытается вернуть прежние файлы. '
                'После установки потребуется перезапуск.', parent=self.panel):
            return
        if self.checking or self.release != release:
            self.status.set('Проверка обновилась. Сверьте выпуск и повторите установку.')
            return
        if not self.idle() or self.installing:
            self.status.set('Программа занята. Повторите после завершения операции.')
            return
        self.installing = True
        self.cancel.clear()
        self.panel.grab_set()
        def progress(msg):
            self.events.put(('progress', msg))
        self.run(lambda: install(self.root_dir, VERSION, release, progress, self.cancel))

    def run(self, fn):
        events = self.events
        def work():
            try:
                events.put(('done', fn()))
            except Exception as exc:
                events.put(('error', str(exc)[:400]))
        self.refresh()
        threading.Thread(target=work, daemon=not self.installing).start()
        self.app.after(100, self.poll)

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get()
            if kind == 'progress':
                self.status.set(value)
                continue
            applying = self.installing
            self.installing = self.checking = False
            if applying:
                self.panel.grab_release()
            if kind == 'error':
                self.status.set(('Обновление не завершено. ' if applying else 'Проверка не удалась. ') + value)
            elif applying:
                self.installed = True
                self.status.set('Версия ' + self.release['version'] + ' готова к запуску.')
            else:
                self.release = value
                self.status.set('Есть обновление.' if value else 'Подходящих новых выпусков нет.')
                self.save()
            self.refresh()
            return
        self.app.after(150, self.poll)
