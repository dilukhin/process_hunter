import psutil
import wmi
import tkinter as tk
from tkinter import scrolledtext, messagebox
import threading
import time
from datetime import datetime
import ctypes
from ctypes import wintypes

# Белый список критических системных процессов
SYSTEM_PROCESSES = {
    'system', 'smss.exe', 'csrss.exe', 'wininit.exe', 'services.exe',
    'lsass.exe', 'svchost.exe', 'explorer.exe', 'winlogon.exe',
    'dwm.exe', 'taskmgr.exe', 'ctfmon.exe', 'runtimebroker.exe',
    'searchui.exe', 'shell-experience-host.exe', 'startmenuexperiencehost.exe'
}

# Процессы, которые НЕЛЬЗЯ приостанавливать
CRITICAL_PROCESSES = {
    'system', 'smss.exe', 'csrss.exe', 'wininit.exe', 'services.exe',
    'lsass.exe', 'winlogon.exe'
}

class ProcessHunter:
    def __init__(self):
        self.target_name = 'whatsapp.root.exe'
        self.found_first_time = False
        self.suspended_processes = set()
        self.log_messages = []
        self.stop_event = threading.Event()
        
    def log(self, message):
        """Добавление сообщения в лог"""
        timestamp = datetime.now().strftime("%H:%M:%S")
        log_entry = f"[{timestamp}] {message}"
        self.log_messages.append(log_entry)
        print(log_entry)
        
    def is_critical_process(self, proc_name):
        """Проверка, является ли процесс критическим"""
        return proc_name.lower() in CRITICAL_PROCESSES
    
    def is_system_process(self, proc_name):
        """Проверка, является ли процесс системным"""
        return proc_name.lower() in SYSTEM_PROCESSES
    
    def suspend_process(self, pid):
        """Приостановка процесса"""
        try:
            # Используем Windows API для приостановки
            handle = ctypes.windll.kernel32.OpenProcess(0x0002, False, pid)
            if handle:
                # SuspendThread для всех потоков процесса
                ctypes.windll.ntdll.NtSuspendProcess(handle)
                ctypes.windll.kernel32.CloseHandle(handle)
                self.log(f"✓ Приостановлен процесс PID: {pid}")
                return True
        except Exception as e:
            self.log(f"✗ Ошибка при приостановке PID {pid}: {e}")
        return False
    
    def get_child_processes(self, parent_pid):
        """Получение всех дочерних процессов"""
        try:
            parent = psutil.Process(parent_pid)
            children = parent.children(recursive=True)
            return children
        except:
            return []
    
    def find_and_hunt(self):
        """Поиск и обработка целевого процесса (polling)"""
        try:
            for proc in psutil.process_iter(['pid', 'name', 'ppid']):
                try:
                    proc_name = proc.info['name']
                    if proc_name and proc_name.lower() == self.target_name:
                        pid = proc.info['pid']
                        ppid = proc.info['ppid']
                        
                        if pid not in self.suspended_processes:
                            self.handle_target_process(pid, ppid, proc_name)
                            
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception as e:
            self.log(f"Ошибка при сканировании: {e}")
    
    def handle_target_process(self, pid, ppid, proc_name):
        """Обработка найденного целевого процесса"""
        self.log(f"\n{'='*60}")
        self.log(f"🎯 ОБНАРУЖЕН: {proc_name} (PID: {pid}, PPID: {ppid})")
        self.log(f"{'='*60}")
        
        # Показываем сообщение ПЕРЕД действиями
        if not self.found_first_time:
            self.found_first_time = True
            # Показываем окно с логом
            root.after(0, show_log_window)
            time.sleep(0.5)  # Небольшая задержка чтобы окно отрисовалось
            
        # Получаем дочерние процессы
        children = self.get_child_processes(pid)
        self.log(f"Найдено дочерних процессов: {len(children)}")
        
        # Сначала приостанавливаем дочерние процессы
        for child in children:
            try:
                child_name = child.name().lower()
                if not self.is_critical_process(child_name):
                    self.suspend_process(child.pid)
                    self.suspended_processes.add(child.pid)
                else:
                    self.log(f"⚠ Пропущен критический процесс: {child_name} (PID: {child.pid})")
            except:
                continue
        
        # Приостанавливаем целевой процесс
        self.suspend_process(pid)
        self.suspended_processes.add(pid)
        
        # Проверяем родительский процесс
        if ppid and ppid != 0:
            try:
                parent_proc = psutil.Process(ppid)
                parent_name = parent_proc.name().lower()
                
                if not self.is_system_process(parent_name) and not self.is_critical_process(parent_name):
                    self.log(f"\n📋 Родительский процесс: {parent_name} (PID: {ppid})")
                    self.log("Приостанавливаю родительский процесс...")
                    self.suspend_process(ppid)
                    self.suspended_processes.add(ppid)
                else:
                    self.log(f"⚠ Родительский процесс в белом списке: {parent_name}")
            except:
                pass
        
        self.log(f"✅ Процесс {proc_name} и его дерево приостановлены\n")
        
    def wmi_event_handler(self, wmi_event):
        """Обработчик WMI событий создания процесса"""
        try:
            proc_name = wmi_event.Properties_('Name').Value
            if proc_name and proc_name.lower() == self.target_name:
                self.log(f"\n🔔 WMI: Обнаружено создание процесса {proc_name}")
                # Небольшая задержка чтобы процесс успел запуститься
                time.sleep(0.2)
                self.find_and_hunt()
        except Exception as e:
            self.log(f"Ошибка в WMI обработчике: {e}")
    
    def polling_thread(self):
        """Поток polling"""
        self.log("🔄 Запущен polling (проверка каждые 2 секунды)")
        while not self.stop_event.is_set():
            self.find_and_hunt()
            time.sleep(2)
    
    def wmi_thread(self):
        """Поток WMI подписки"""
        try:
            self.log(" Запущен WMI мониторинг создания процессов")
            c = wmi.WMI()
            watcher = c.watch_for(
                "Win32_ProcessStartTrace",
                delay_secs=1
            )
            
            while not self.stop_event.is_set():
                try:
                    event = watcher(timeout=2)
                    self.wmi_event_handler(event)
                except wmi.x_wmi_timed_out:
                    continue
                except Exception as e:
                    self.log(f"Ошибка WMI: {e}")
                    time.sleep(1)
        except Exception as e:
            self.log(f"Ошибка инициализации WMI: {e}")
    
    def start(self):
        """Запуск мониторинга"""
        self.log("🚀 ЗАПУСК МОНИТОРИНГА ПРОЦЕССОВ")
        self.log(f"🎯 Целевой процесс: {self.target_name}")
        self.log(f"🛡️  Защищённые процессы: {len(CRITICAL_PROCESSES)}")
        
        # Запускаем потоки
        t_polling = threading.Thread(target=self.polling_thread, daemon=True)
        t_wmi = threading.Thread(target=self.wmi_thread, daemon=True)
        
        t_polling.start()
        t_wmi.start()
        
        return t_polling, t_wmi
    
    def stop(self):
        """Остановка мониторинга"""
        self.stop_event.set()
        self.log("⏹️ Мониторинг остановлен")

# Глобальные переменные для GUI
root = None
log_window = None
log_text = None
hunter = None

def update_log():
    """Обновление лога в GUI"""
    global log_text, hunter
    if log_text and hunter:
        # Получаем новые сообщения
        current_log = '\n'.join(hunter.log_messages)
        log_text.delete(1.0, tk.END)
        log_text.insert(tk.END, current_log)
        log_text.see(tk.END)  # Автопрокрутка вниз
    root.after(1000, update_log)

def show_log_window():
    """Показ окна с логом"""
    global log_window, log_text, root
    
    if log_window is None or not log_window.winfo_exists():
        log_window = tk.Toplevel(root)
        log_window.title("🛡️ Process Hunter - Лог обнаружений")
        log_window.geometry("800x600")
        log_window.attributes('-topmost', True)
        
        # Создаем скроллируемый текст
        log_text = scrolledtext.ScrolledText(log_window, wrap=tk.WORD, font=('Consolas', 10))
        log_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        # Кнопки управления
        btn_frame = tk.Frame(log_window)
        btn_frame.pack(fill=tk.X, padx=10, pady=5)
        
        def on_close():
            if messagebox.askyesno("Подтверждение", "Остановить мониторинг?"):
                hunter.stop()
                root.quit()
                root.destroy()
        
        btn_stop = tk.Button(btn_frame, text="⏹️ Остановить и выйти", 
                           command=on_close, bg='#ff4444', fg='white', padx=10, pady=5)
        btn_stop.pack(side=tk.LEFT, padx=5)
        
        btn_clear = tk.Button(btn_frame, text="🗑️ Очистить лог", 
                            command=lambda: log_text.delete(1.0, tk.END), padx=10, pady=5)
        btn_clear.pack(side=tk.LEFT, padx=5)
        
        status_label = tk.Label(btn_frame, text="🟢 Мониторинг активен", fg='green')
        status_label.pack(side=tk.RIGHT, padx=10)
        
        log_window.protocol("WM_DELETE_WINDOW", on_close)

def main():
    global root, hunter
    
    # Инициализация tkinter
    root = tk.Tk()
    root.withdraw()  # Скрываем главное окно
    
    # Создаем охотника
    hunter = ProcessHunter()
    
    # Показываем информационное сообщение
    messagebox.showinfo("Process Hunter", 
        "🛡️ Process Hunter запущен!\n\n"
        "🎯 Цель: WhatsApp.Root.exe\n"
        "📊 Методы: Polling (2 сек) + WMI события\n"
        "🛑 Действия: Suspend процесса и дерева\n\n"
        "Окно с логом появится при первом обнаружении.")
    
    # Запускаем мониторинг
    hunter.start()
    
    # Запускаем обновление лога
    root.after(1000, update_log)
    
    # Запускаем главный цикл
    try:
        root.mainloop()
    except KeyboardInterrupt:
        hunter.stop()

if __name__ == "__main__":
    # Требуются права администратора для приостановки процессов
    if not ctypes.windll.shell32.IsUserAnAdmin():
        print("⚠️  Требуется запуск от имени администратора!")
        print("Перезапустите программу с правами администратора.")
        input("Нажмите Enter для выхода...")
    else:
        main()