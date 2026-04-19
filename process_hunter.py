#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
import os
import argparse
import threading
import time
import ctypes
import psutil
import wmi
import logging
import win32service
import win32serviceutil
import win32con
import servicemanager
from datetime import datetime

# ================= КОНФИГУРАЦИЯ =================
SERVICE_NAME = "ProcessHunter"
SERVICE_DISPLAY_NAME = "Process Hunter Monitor"
SERVICE_DESC = "Monitors and suspends WhatsApp.Root.exe and its process tree"
LOG_DIR = os.path.join(os.environ.get('PROGRAMDATA', r'C:\ProgramData'), 'ProcessHunter')
LOG_FILE = os.path.join(LOG_DIR, 'hunter.log')

# Белый список критических процессов (НИКОГДА не приостанавливать)
CRITICAL_PROCESSES = {
    'system', 'smss.exe', 'csrss.exe', 'wininit.exe', 'services.exe',
    'lsass.exe', 'winlogon.exe', 'svchost.exe', 'explorer.exe', 'dwm.exe'
}

class ProcessHunter:
    def __init__(self, log_to_file=False):
        self.target = 'whatsapp.root.exe'
        self.suspended_pids = set()
        self.stop_event = threading.Event()
        self.log_to_file = log_to_file
        
        # Настройка логирования
        os.makedirs(LOG_DIR, exist_ok=True)
        self.logger = logging.getLogger('ProcessHunter')
        self.logger.setLevel(logging.INFO)
        formatter = logging.Formatter('[%(asctime)s] %(message)s', datefmt='%H:%M:%S')
        
        if log_to_file:
            fh = logging.FileHandler(LOG_FILE, encoding='utf-8')
            fh.setFormatter(formatter)
            self.logger.addHandler(fh)
        else:
            ch = logging.StreamHandler()
            ch.setFormatter(formatter)
            self.logger.addHandler(ch)

    def log(self, msg):
        self.logger.info(msg)

    def is_critical(self, name):
        return name.lower() in CRITICAL_PROCESSES

    def suspend_process(self, pid):
        try:
            handle = ctypes.windll.kernel32.OpenProcess(0x0002, False, pid)
            if handle:
                ctypes.windll.ntdll.NtSuspendProcess(handle)
                ctypes.windll.kernel32.CloseHandle(handle)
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
                    if name and name.lower() == self.target:
                        pid = proc.info['pid']
                        if pid not in self.suspended_pids:
                            self.handle_target(pid, proc.info['ppid'], name)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception as e:
            self.log(f"Ошибка сканирования: {e}")

    def handle_target(self, pid, ppid, name):
        self.log(f"\n{'='*50}")
        self.log(f"🎯 ОБНАРУЖЕН: {name} (PID: {pid}, PPID: {ppid})")
        self.log(f"{'='*50}")

        # 1. Дочерние процессы
        children = self.get_children(pid)
        for child in children:
            try:
                if not self.is_critical(child.name()):
                    self.suspend_process(child.pid)
                    self.suspended_pids.add(child.pid)
            except:
                pass

        # 2. Целевой процесс
        self.suspend_process(pid)
        self.suspended_pids.add(pid)

        # 3. Родитель (если не системный)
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
        self.log("🔄 Polling запущен (интервал 2с)")
        while not self.stop_event.is_set():
            self.hunt_once()
            time.sleep(2)

    def wmi_thread(self):
        self.log(" WMI подписка запущена")
        try:
            c = wmi.WMI()
            watcher = c.watch_for("Win32_ProcessStartTrace", delay_secs=1)
            while not self.stop_event.is_set():
                try:
                    event = watcher(timeout=2)
                    pname = event.Properties_('Name').Value
                    if pname and pname.lower() == self.target:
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
        self.log(f"🎯 Цель: {self.target}")
        self.polling_thread()
        self.wmi_thread()

    def stop(self):
        self.stop_event.set()
        self.log("⏹️ Мониторинг остановлен")


# ================= WINDOWS SERVICE =================
class HunterService(win32serviceutil.ServiceFramework):
    _svc_name_ = SERVICE_NAME
    _svc_display_name_ = SERVICE_DISPLAY_NAME
    _svc_description_ = SERVICE_DESC

    def __init__(self, args):
        super().__init__(args)
        self.stop_event = threading.Event()
        # В режиме службы GUI невозможен (Session 0), поэтому логируем в файл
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


# ================= CLI & ЗАПУСК =================
def run_interactive():
    """Интерактивный режим с GUI-логом (только для отладки/ручного запуска)"""
    import tkinter as tk
    from tkinter import scrolledtext, messagebox
    
    root = tk.Tk()
    root.withdraw()
    
    hunter = ProcessHunter(log_to_file=False)
    
    messagebox.showinfo("Process Hunter", 
        f"🛡️ Мониторинг запущен!\n"
        f"🎯 Цель: {hunter.target}\n"
        f"📊 Режим: Interactive (GUI + Console)\n\n"
        "Окно лога откроется при первом обнаружении.")
    
    hunter.start()
    
    # Простой консольный вывод для интерактивного режима
    # (Tkinter в потоках с WMI может конфликтовать, поэтому оставляем консоль)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        hunter.stop()

def print_help():
    print("""
️ Process Hunter - Monitor & Suspend Tool
==========================================
Использование:
  python process_hunter.py              # Запуск в интерактивном режиме (консоль)
  python process_hunter.py --install    # Установить как службу SYSTEM (автозапуск при загрузке)
  python process_hunter.py --uninstall  # Удалить службу
  python process_hunter.py --help       # Показать эту справку
  python process_hunter.py --debug      # Запуск службы в консоли (для отладки)

Особенности:
  • Автоматически определяет путь к скрипту и python.exe
  • В режиме службы работает от SYSTEM, стартует до входа пользователя
  • Логи сохраняются в: %PROGRAMDATA%\\ProcessHunter\\hunter.log
  • GUI-лог доступен только в интерактивном режиме (ограничение Session 0 Windows)
""")

if __name__ == '__main__':
    # Требуем администратора для установки службы
    is_admin = ctypes.windll.shell32.IsUserAnAdmin()
    
    if '--help' in sys.argv or '-h' in sys.argv:
        print_help()
    elif '--install' in sys.argv:
        if not is_admin:
            print("❌ Ошибка: требуются права Администратора для установки службы.")
            sys.exit(1)
        print("⏳ Установка службы...")
        win32serviceutil.HandleCommandLine(HunterService, arg='install')
        print(f"✅ Служба '{SERVICE_DISPLAY_NAME}' установлена.")
        print("🔄 Запуск...")
        win32serviceutil.StartService(SERVICE_NAME)
        print(" Служба запущена. Логи: " + LOG_FILE)
    elif '--uninstall' in sys.argv:
        if not is_admin:
            print("❌ Ошибка: требуются права Администратора.")
            sys.exit(1)
        print("⏳ Остановка и удаление службы...")
        try:
            win32serviceutil.StopService(SERVICE_NAME)
            time.sleep(1)
        except:
            pass
        win32serviceutil.HandleCommandLine(HunterService, arg='remove')
        print("✅ Служба удалена.")
    elif '--debug' in sys.argv:
        if not is_admin:
            print("⚠️ Для отладки службы рекомендуются права Администратора.")
        print("🐛 Запуск в режиме отладки службы (консоль)...")
        win32serviceutil.HandleCommandLine(HunterService, arg='debug')
    else:
        # По умолчанию: интерактивный режим
        if not is_admin:
            print("️ Рекомендуется запуск от Администратора для доступа ко всем процессам.")
        run_interactive()