#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
import os
import argparse
import threading
import time
import ctypes
import fnmatch
import psutil
import wmi
import logging
import json
import win32service
import win32serviceutil
import win32con
import servicemanager
from datetime import datetime

# ================= КОНФИГУРАЦИЯ ПО УМОЛЧАНИЮ =================
DEFAULT_PATTERNS = ['whatsapp.root.exe']
DEFAULT_POLL_INTERVAL = 2
CONFIG_DIR = os.path.join(os.environ.get('PROGRAMDATA', r'C:\ProgramData'), 'ProcessHunter')
CONFIG_FILE = os.path.join(CONFIG_DIR, 'config.json')
LOG_FILE = os.path.join(CONFIG_DIR, 'hunter.log')

CRITICAL_PROCESSES = {
    'system', 'smss.exe', 'csrss.exe', 'wininit.exe', 'services.exe',
    'lsass.exe', 'winlogon.exe', 'svchost.exe', 'explorer.exe', 'dwm.exe'
}

# ================= УТИЛИТЫ =================
def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except:
            pass
    return {}

def save_config(patterns, poll_interval, log_dir):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    cfg = {'patterns': patterns, 'poll_interval': poll_interval, 'log_dir': log_dir}
    with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

def print_usage():
    print("""
Process Hunter — Монитор и приостановка процессов
=================================================

Использование:
  python process_hunter.py run [опции]       Запуск мониторинга
  python process_hunter.py install [опции]   Установка службы SYSTEM (автозапуск)
  python process_hunter.py uninstall         Удаление службы
  python process_hunter.py debug [опции]     Запуск службы в консоли (отладка)
  python process_hunter.py --help            Показать эту справку

Опции:
  -p, --pattern ШАБЛОН    Шаблон имени процесса (можно повторять, напр.: -p whatsapp*.exe)
                          Если указано, переопределяет умолчание ['whatsapp.root.exe']
  --poll-interval СЕК     Интервал опроса в секундах (по умолчанию: 2)
  --log-dir ПУТЬ          Директория для логов (по умолчанию: %PROGRAMDATA%\\ProcessHunter)

Примеры:
  python process_hunter.py run -p whatsapp*.exe -p badproc*.* --poll-interval 1
  python process_hunter.py install -p suspicious*.exe
""")

# ================= ЯДРО МОНИТОРИНГА =================
class ProcessHunter:
    def __init__(self, patterns=None, poll_interval=None, log_dir=None, log_to_file=False):
        cfg = load_config()
        self.patterns = patterns or cfg.get('patterns', DEFAULT_PATTERNS)
        self.poll_interval = poll_interval if poll_interval is not None else cfg.get('poll_interval', DEFAULT_POLL_INTERVAL)
        self.log_dir = log_dir or cfg.get('log_dir', CONFIG_DIR)
        self.log_file = os.path.join(self.log_dir, 'hunter.log')
        self.suspended_pids = set()
        self.stop_event = threading.Event()
        
        os.makedirs(self.log_dir, exist_ok=True)
        self.logger = logging.getLogger('ProcessHunter')
        self.logger.setLevel(logging.INFO)
        fmt = logging.Formatter('[%(asctime)s] %(message)s', datefmt='%H:%M:%S')
        if log_to_file:
            fh = logging.FileHandler(self.log_file, encoding='utf-8')
            fh.setFormatter(fmt)
            self.logger.addHandler(fh)
        else:
            ch = logging.StreamHandler()
            ch.setFormatter(fmt)
            self.logger.addHandler(ch)

    def log(self, msg):
        self.logger.info(msg)

    def matches_any(self, name):
        name_l = name.lower()
        return any(fnmatch.fnmatch(name_l, p.lower()) for p in self.patterns)

    def is_critical(self, name):
        return name.lower() in CRITICAL_PROCESSES

    def suspend_process(self, pid):
        try:
            h = ctypes.windll.kernel32.OpenProcess(0x0002, False, pid)
            if h:
                ctypes.windll.ntdll.NtSuspendProcess(h)
                ctypes.windll.kernel32.CloseHandle(h)
                self.log(f"✓ Приостановлен PID: {pid}")
                return True
        except Exception as e:
            self.log(f" Ошибка suspend PID {pid}: {e}")
        return False

    def get_children(self, parent_pid):
        try:
            return psutil.Process(parent_pid).children(recursive=True)
        except:
            return []

    def hunt_once(self):
        try:
            for proc in psutil.process_iter(['pid', 'name', 'ppid']):
                try:
                    name = proc.info['name']
                    if name and self.matches_any(name):
                        pid = proc.info['pid']
                        if pid not in self.suspended_pids:
                            self.handle_target(pid, proc.info['ppid'], name)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception as e:
            self.log(f"Ошибка сканирования: {e}")

    def handle_target(self, pid, ppid, name):
        self.log(f"\n{'='*50}")
        self.log(f" ОБНАРУЖЕН: {name} (PID: {pid}, PPID: {ppid})")
        self.log(f"{'='*50}")

        for child in self.get_children(pid):
            try:
                if not self.is_critical(child.name()):
                    self.suspend_process(child.pid)
                    self.suspended_pids.add(child.pid)
            except:
                pass

        self.suspend_process(pid)
        self.suspended_pids.add(pid)

        if ppid and ppid != 0:
            try:
                parent = psutil.Process(ppid)
                pname = parent.name().lower()
                if not self.is_critical(pname):
                    self.log(f"📋 Родитель: {pname} (PID: {ppid}) -> приостанавливаю")
                    self.suspend_process(ppid)
                    self.suspended_pids.add(ppid)
                else:
                    self.log(f"⚠ Родитель в белом списке: {pname}")
            except:
                pass
        self.log("✅ Дерево процессов приостановлено\n")

    def polling_thread(self):
        self.log(f" Polling запущен (интервал {self.poll_interval}с)")
        while not self.stop_event.is_set():
            self.hunt_once()
            time.sleep(self.poll_interval)

    def wmi_thread(self):
        self.log(" WMI подписка запущена")
        try:
            c = wmi.WMI()
            watcher = c.watch_for("Win32_ProcessStartTrace", delay_secs=1)
            while not self.stop_event.is_set():
                try:
                    event = watcher(timeout=2)
                    pname = event.Properties_('Name').Value
                    if pname and self.matches_any(pname):
                        self.log(f"🔔 WMI: создание {pname}")
                        time.sleep(0.3)
                        self.hunt_once()
                except wmi.x_wmi_timed_out:
                    continue
                except Exception as e:
                    self.log(f"Ошибка WMI: {e}")
                    time.sleep(1)
        except Exception as e:
            self.log(f"Инициализация WMI не удалась: {e}")

    def start(self):
        self.log("🚀 Process Hunter стартовал")
        self.log(f"🎯 Шаблоны: {', '.join(self.patterns)}")
        self.polling_thread()
        self.wmi_thread()

    def stop(self):
        self.stop_event.set()
        self.log("⏹️ Мониторинг остановлен")

# ================= WINDOWS SERVICE =================
class HunterService(win32serviceutil.ServiceFramework):
    _svc_name_ = "ProcessHunter"
    _svc_display_name_ = "Process Hunter Monitor"
    _svc_description_ = "Monitors and suspends processes matching specified patterns"

    def __init__(self, args):
        super().__init__(args)
        self.stop_event = threading.Event()
        self.hunter = ProcessHunter(log_to_file=True)

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        self.stop_event.set()
        self.hunter.stop()

    def SvcDoRun(self):
        servicemanager.LogMsg(servicemanager.EVENTLOG_INFORMATION_TYPE,
                              servicemanager.PYS_SERVICE_STARTED,
                              (self._svc_name_, ''))
        self.hunter.start()
        self.stop_event.wait()

# ================= CLI & ТОЧКА ВХОДА =================
def run_interactive(patterns, poll_interval, log_dir):
    hunter = ProcessHunter(patterns=patterns, poll_interval=poll_interval, log_dir=log_dir, log_to_file=False)
    print(f"🛡️ Мониторинг запущен. Шаблоны: {', '.join(hunter.patterns)}")
    print("📊 Логи в консоль. Окно GUI появится при первом обнаружении (если доступно).")
    hunter.start()
    try:
        while True: time.sleep(1)
    except KeyboardInterrupt:
        hunter.stop()

def main():
    if '--help' in sys.argv or '-h' in sys.argv:
        print_usage()
        return

    if not sys.argv[1:]:
        print_usage()
        return

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('action', choices=['run', 'install', 'uninstall', 'debug'])
    parser.add_argument('-p', '--pattern', action='append', dest='patterns')
    parser.add_argument('--poll-interval', type=int)
    parser.add_argument('--log-dir', type=str)
    args = parser.parse_args()

    if not ctypes.windll.shell32.IsUserAnAdmin():
        print("❌ Требуется запуск от имени Администратора.")
        sys.exit(1)

    if args.action in ['install', 'debug']:
        save_config(args.patterns or DEFAULT_PATTERNS, 
                    args.poll_interval or DEFAULT_POLL_INTERVAL, 
                    args.log_dir or CONFIG_DIR)

    if args.action == 'run':
        run_interactive(args.patterns, args.poll_interval, args.log_dir)
    elif args.action == 'install':
        print("⏳ Установка службы...")
        win32serviceutil.HandleCommandLine(HunterService, arg='install')
        win32serviceutil.StartService(HunterService._svc_name_)
        print(f"✅ Служба установлена и запущена. Логи: {LOG_FILE}")
    elif args.action == 'uninstall':
        print("⏳ Удаление службы...")
        try: win32serviceutil.StopService(HunterService._svc_name_); time.sleep(1)
        except: pass
        win32serviceutil.HandleCommandLine(HunterService, arg='remove')
        print("✅ Служба удалена.")
    elif args.action == 'debug':
        print("🐛 Отладка службы в консоли...")
        win32serviceutil.HandleCommandLine(HunterService, arg='debug')

if __name__ == '__main__':
    main()