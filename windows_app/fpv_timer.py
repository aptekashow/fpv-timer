import csv
import ctypes
import json
import queue
import sys
import threading
import time
import winsound
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

import customtkinter as ctk
import serial
import serial.tools.list_ports
import websocket

APP_NAME = "FPV Timer"
BAUDRATE = 115200
PILOT_COUNT = 6
DATA_DIR = Path.home() / "AppData" / "Roaming" / "FPVTimer"
SETTINGS_FILE = DATA_DIR / "pilots.json"


def resource_path(name):
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / name


ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


def fmt_ms(value):
    try:
        value = max(0, int(value))
    except (TypeError, ValueError):
        return "—"
    minutes, rem = divmod(value, 60000)
    seconds, millis = divmod(rem, 1000)
    return f"{minutes:02d}:{seconds:02d}.{millis:03d}"


def safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Mp3Player:
    """Small Windows MCI wrapper; no extra Python audio package is required."""

    def __init__(self):
        self.alias = "fpv_timer_music"
        self.is_open = False
        self.winmm = ctypes.windll.winmm
        self._mci_send = self.winmm.mciSendStringW
        self._mci_send.argtypes = (
            ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p)
        self._mci_send.restype = ctypes.c_uint
        self._mci_error = self.winmm.mciGetErrorStringW
        self._mci_error.argtypes = (ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint)
        self._mci_error.restype = ctypes.c_int

    def _send(self, command):
        result = self._mci_send(command, None, 0, None)
        if result:
            error = ctypes.create_unicode_buffer(256)
            self._mci_error(result, error, 256)
            raise RuntimeError(error.value or f"MCI error {result}")

    def play(self, path):
        self.stop()
        self._send(f'open "{Path(path)}" type mpegvideo alias {self.alias}')
        self.is_open = True
        try:
            self._send(f"play {self.alias}")
        except Exception:
            self.stop()
            raise

    def stop(self):
        if self.is_open:
            try:
                self._send(f"stop {self.alias}")
            finally:
                try:
                    self._send(f"close {self.alias}")
                finally:
                    self.is_open = False


class FPVTimerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("FPV TIMER  |  RACE CONTROL")
        icon_path = resource_path("fpv_timer_icon.ico")
        if icon_path.exists():
            try:
                self.root.iconbitmap(str(icon_path))
            except tk.TclError:
                pass
        self.root.geometry("1440x900")
        self.root.minsize(1120, 720)
        self.root.configure(fg_color="#080D18")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.fullscreen = False

        self.serial_port = None
        self.ws_app = None
        self.transport_var = tk.StringVar(value="USB")
        self.host_var = tk.StringVar(value="192.168.4.1")
        self.reader_thread = None
        self.stop_reader = threading.Event()
        self.events = queue.Queue()
        self.rows = []
        self.selected_pilot = "FPV-0001"
        self.pilots = {}
        self.load_settings()
        self.theme_var = tk.StringVar(value=self.theme)

        self.lap_count_var = tk.StringVar(value=str(self.race_laps))
        self.countdown_label = None
        self.start_btn = None
        self.race_phase = "idle"
        self.countdown_deadline = None
        self.countdown_job = None
        self.last_countdown_beep = None
        self.countdown_sound_cancel = threading.Event()
        self.countdown_sound_thread = None
        self.race_start_monotonic = None
        self.race_start_wall = None
        self.music_dir = resource_path("music")
        self.music_dir.mkdir(parents=True, exist_ok=True)
        self.music_player = Mp3Player()

        self.port_var = tk.StringVar()
        self.connection_text = tk.StringVar(value="ПРИЁМНИК НЕ ПОДКЛЮЧЁН")
        self.receiver_text = tk.StringVar(value="ОЖИДАНИЕ ПОДКЛЮЧЕНИЯ")
        self.race_text = tk.StringVar(value="ГОТОВ К ЗАЕЗДУ")
        self.last_event_text = tk.StringVar(value="Подключите приёмник и включите транспондеры")
        self.clock_text = tk.StringVar(value="00:00:00")

        self._setup_styles()
        self._build_ui()
        self.refresh_ports()
        self.root.after(100, self.process_events)
        self.root.after(250, self.animate)
        self.root.bind("<F11>", self.toggle_fullscreen)
        self.root.bind("<Escape>", self.leave_fullscreen)
        self.root.bind("<Control-e>", lambda _e: self.export_csv())

    def load_settings(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        saved = {}
        try:
            if SETTINGS_FILE.exists():
                saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            saved = {}
        settings = saved.get("_settings", {}) if isinstance(saved, dict) else {}
        self.race_laps = max(1, min(50, safe_int(settings.get("race_laps", 5), 5)))
        self.music_enabled = bool(settings.get("music_enabled", True))
        self.music_track = str(settings.get("music_track", "") or "")
        self.theme = str(settings.get("theme", "Темная (Pornhub)"))
        if self.theme not in ("Светлая (Ozon)", "Темная (Pornhub)", "Цветная (Google)"):
            self.theme = "Темная (Pornhub)"
        for i in range(1, PILOT_COUNT + 1):
            pid = f"FPV-{i:04d}"
            item = saved.get(pid, {})
            self.pilots[pid] = self.new_pilot(pid, item.get("name", f"Пилот {i}"), item.get("enabled", True))

    def save_settings(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        data = {pid: {"name": p["name"], "enabled": p["enabled"]} for pid, p in self.pilots.items()}
        data["_settings"] = {
            "race_laps": self.race_laps,
            "music_enabled": self.music_enabled,
            "music_track": self.music_track,
            "theme": self.theme_var.get(),
        }
        SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def new_pilot(pid, name, enabled=True):
        return {
            "id": pid, "name": name, "enabled": enabled, "status": "ОЖИДАНИЕ",
            "laps": 0, "last_ms": None, "best_ms": None, "total_ms": None,
            "rssi": None, "last_seen": None, "flash": 0, "started": False,
            "finished": False, "last_crossing_monotonic": None,
        }

    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", background="#111A2B", foreground="#E8EEF9",
                        fieldbackground="#111A2B", rowheight=34, borderwidth=0,
                        font=("Segoe UI", 11))
        style.configure("Treeview.Heading", background="#1A2940", foreground="#AFC4E8",
                        relief="flat", font=("Segoe UI", 10, "bold"))
        style.map("Treeview", background=[("selected", "#214D7C")],
                  foreground=[("selected", "#FFFFFF")])

    def _build_ui(self):
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self.root, fg_color="#0D1525", corner_radius=0, height=82)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(header, text="FPV", font=("Segoe UI Black", 30), text_color="#35D6C5").grid(row=0, column=0, padx=(26, 4), pady=16)
        ctk.CTkLabel(header, text="TIMER", font=("Segoe UI Black", 30), text_color="#F4F7FC").grid(row=0, column=0, padx=(88, 0), pady=16, sticky="w")
        ctk.CTkLabel(header, text="RACE CONTROL  /  BLE LAP TIMING", font=("Segoe UI", 12, "bold"),
                     text_color="#7186A8").grid(row=0, column=1, padx=28, sticky="w")
        self.connection_badge = ctk.CTkLabel(header, textvariable=self.connection_text,
                     font=("Segoe UI", 11, "bold"), text_color="#FFB86B",
                     fg_color="#302315", corner_radius=14, padx=16, pady=9)
        self.connection_badge.grid(row=0, column=2, padx=10)
        self.theme_menu = ctk.CTkOptionMenu(
            header, variable=self.theme_var,
            values=["Светлая (Ozon)", "Темная (Pornhub)", "Цветная (Google)"],
            width=175, height=36, command=self.change_theme)
        self.theme_menu.grid(row=0, column=3, padx=8)
        ctk.CTkButton(header, text="⛶  ПОЛНЫЙ ЭКРАН", width=170, height=38,
                      fg_color="#1A2940", hover_color="#263B5A",
                      command=self.toggle_fullscreen).grid(row=0, column=4, padx=(8, 24))

        main = ctk.CTkFrame(self.root, fg_color="transparent")
        main.grid(row=1, column=0, sticky="nsew", padx=22, pady=(16, 20))
        main.grid_columnconfigure(0, weight=3)
        main.grid_columnconfigure(1, weight=2)
        main.grid_rowconfigure(1, weight=1)

        toolbar = ctk.CTkFrame(main, fg_color="#101B2D", corner_radius=16)
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 16))
        ctk.CTkLabel(toolbar, text="СВЯЗЬ", text_color="#8EA3C4", font=("Segoe UI", 10, "bold")).pack(side="left", padx=(14, 6), pady=12)
        self.transport_combo = ctk.CTkOptionMenu(toolbar, variable=self.transport_var, values=["USB", "Wi-Fi"], width=92, height=36, command=self.on_transport_change)
        self.transport_combo.pack(side="left", padx=(0, 10), pady=10)
        self.host_entry = ctk.CTkEntry(toolbar, textvariable=self.host_var, width=130, height=36, placeholder_text="192.168.4.1")
        self.host_entry.pack(side="left", padx=(0, 10), pady=10)
        ctk.CTkLabel(toolbar, text="ПОРТ", text_color="#8EA3C4", font=("Segoe UI", 10, "bold")).pack(side="left", padx=(4, 8), pady=12)
        self.port_combo = ctk.CTkComboBox(toolbar, variable=self.port_var, values=[], width=120, height=36,
                                          fg_color="#0B1423", border_color="#263A58", button_color="#263A58")
        self.port_combo.pack(side="left", padx=(0, 8), pady=10)
        ctk.CTkButton(toolbar, text="↻", width=38, height=36, fg_color="#1D2D45",
                      hover_color="#2B4263", command=self.refresh_ports).pack(side="left", padx=(0, 12))
        self.connect_btn = ctk.CTkButton(toolbar, text="ПОДКЛЮЧИТЬ", width=140, height=36,
                      fg_color="#087F75", hover_color="#0A9C8F", command=self.connect)
        self.connect_btn.pack(side="left", padx=4, pady=10)
        self.disconnect_btn = ctk.CTkButton(toolbar, text="ОТКЛЮЧИТЬ", width=120, height=36,
                      fg_color="#29364B", hover_color="#3A4C68", command=self.disconnect, state="disabled")
        self.disconnect_btn.pack(side="left", padx=4, pady=10)
        ctk.CTkButton(toolbar, text="ИМЕНА ПИЛОТОВ", width=150, height=36, fg_color="#29364B",
                      hover_color="#3A4C68", command=self.edit_pilots).pack(side="left", padx=(16, 4), pady=10)
        ctk.CTkButton(toolbar, text="РЕЗУЛЬТАТЫ", width=125, height=36, fg_color="#087F75",
                      hover_color="#0A9C8F", command=self.show_results).pack(side="left", padx=4, pady=10)
        ctk.CTkButton(toolbar, text="СБРОС ЗАЕЗДА", width=135, height=36, fg_color="#7D3545",
                      hover_color="#A64258", command=self.reset_race).pack(side="left", padx=4, pady=10)
        ctk.CTkButton(toolbar, text="ЭКСПОРТ CSV", width=120, height=36, fg_color="#29364B",
                      hover_color="#3A4C68", command=self.export_csv).pack(side="right", padx=14, pady=10)

        left = ctk.CTkFrame(main, fg_color="transparent")
        left.grid(row=1, column=0, sticky="nsew", padx=(0, 14))
        left.grid_columnconfigure((0, 1), weight=1)
        left.grid_rowconfigure((1, 2, 3), weight=1)
        ctk.CTkLabel(left, text="УЧАСТНИКИ  /  LIVE TIMING", font=("Segoe UI", 13, "bold"),
                     text_color="#8EA3C4").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

        self.pilot_cards = {}
        for index, pid in enumerate(self.pilots):
            card = ctk.CTkFrame(left, fg_color="#111D30", corner_radius=16,
                                border_width=1, border_color="#1D2D45")
            r, c = divmod(index, 2)
            card.grid(row=r + 1, column=c, sticky="nsew", padx=(0, 8) if c == 0 else (8, 0),
                      pady=(0, 12))
            card.grid_columnconfigure(0, weight=1)
            top = ctk.CTkFrame(card, fg_color="transparent")
            top.grid(row=0, column=0, sticky="ew", padx=16, pady=(13, 2))
            top.grid_columnconfigure(0, weight=1)
            name = ctk.CTkLabel(top, text=self.pilots[pid]["name"], font=("Segoe UI", 17, "bold"),
                                text_color="#F0F5FF")
            name.grid(row=0, column=0, sticky="w")
            status = ctk.CTkLabel(top, text="ОЖИДАНИЕ", font=("Segoe UI", 9, "bold"),
                                  text_color="#9AAAC3", fg_color="#25344A", corner_radius=9, padx=10, pady=5)
            status.grid(row=0, column=1, sticky="e")
            ident = ctk.CTkLabel(card, text=pid, font=("Consolas", 10), text_color="#637A9D")
            ident.grid(row=1, column=0, sticky="w", padx=16)
            values = ctk.CTkFrame(card, fg_color="transparent")
            values.grid(row=2, column=0, sticky="ew", padx=16, pady=(9, 13))
            values.grid_columnconfigure((0, 1, 2, 3), weight=1)
            last = self._metric(values, "ПОСЛЕДНИЙ", "—", 0, "#E8EEF9")
            best = self._metric(values, "ЛУЧШИЙ", "—", 1, "#35D6C5")
            laps = self._metric(values, "КРУГИ", "0", 2, "#E8EEF9")
            total = self._metric(values, "СУММА", "—", 3, "#E8EEF9")
            self.pilot_cards[pid] = {"frame": card, "name": name, "status": status,
                                     "last": last, "best": best, "laps": laps, "total": total, "ident": ident}

        right = ctk.CTkFrame(main, fg_color="transparent")
        right.grid(row=1, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(2, weight=1)

        hero = ctk.CTkFrame(right, fg_color="#101B2D", corner_radius=18)
        hero.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        ctk.CTkLabel(hero, text="ЛУЧШИЙ КРУГ ЗАЕЗДА", font=("Segoe UI", 11, "bold"),
                     text_color="#8EA3C4").pack(anchor="w", padx=20, pady=(17, 2))
        self.best_name = ctk.CTkLabel(hero, text="ОЖИДАЕМ РЕЗУЛЬТАТЫ", font=("Segoe UI", 18, "bold"),
                                     text_color="#F0F5FF")
        self.best_name.pack(anchor="w", padx=20, pady=(5, 0))
        self.best_time = ctk.CTkLabel(hero, text="—:—.———", font=("Segoe UI Black", 42),
                                     text_color="#35D6C5")
        self.best_time.pack(anchor="w", padx=18, pady=(0, 4))
        self.best_sub = ctk.CTkLabel(hero, text="РЕКОРД НЕ УСТАНОВЛЕН", font=("Segoe UI", 10, "bold"),
                                    text_color="#7186A8")
        self.best_sub.pack(anchor="w", padx=20, pady=(0, 17))

        race_panel = ctk.CTkFrame(right, fg_color="#101B2D", corner_radius=18)
        race_panel.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        ctk.CTkLabel(race_panel, text="СОСТОЯНИЕ ЗАЕЗДА", font=("Segoe UI", 10, "bold"),
                     text_color="#8EA3C4").pack(anchor="w", padx=18, pady=(14, 4))
        ctk.CTkLabel(race_panel, textvariable=self.race_text, font=("Segoe UI", 19, "bold"),
                     text_color="#F0F5FF").pack(anchor="w", padx=18, pady=(0, 4))
        ctk.CTkLabel(race_panel, textvariable=self.receiver_text, font=("Segoe UI", 10),
                     text_color="#7D91B2").pack(anchor="w", padx=18, pady=(0, 8))
        self.countdown_label = ctk.CTkLabel(
            race_panel, text="СТАРТ НЕ ДАН", font=("Segoe UI Black", 27, "bold"),
            text_color="#35D6C5")
        self.countdown_label.pack(anchor="center", padx=18, pady=(2, 10))
        race_controls = ctk.CTkFrame(race_panel, fg_color="transparent")
        race_controls.pack(fill="x", padx=14, pady=(0, 14))
        self.start_btn = ctk.CTkButton(
            race_controls, text="▶  СТАРТ", width=150, height=42,
            font=("Segoe UI", 14, "bold"), fg_color="#087F75",
            hover_color="#0A9C8F", command=self.start_race)
        self.start_btn.pack(side="left", padx=(0, 8))
        self.stop_btn = ctk.CTkButton(
            race_controls, text="■  СТОП", width=105, height=42,
            font=("Segoe UI", 12, "bold"), fg_color="#7D3545",
            hover_color="#A64258", command=self.stop_race, state="disabled")
        self.stop_btn.pack(side="left", padx=(0, 10))
        ctk.CTkLabel(race_controls, text="КРУГОВ:", font=("Segoe UI", 10, "bold"),
                     text_color="#8EA3C4").pack(side="left", padx=(2, 6))
        self.laps_menu = ctk.CTkOptionMenu(
            race_controls, variable=self.lap_count_var,
            values=[str(i) for i in range(1, 51)], width=72, height=36,
            command=self.on_lap_count_change)
        self.laps_menu.pack(side="left")
        ctk.CTkButton(
            race_controls, text="МУЗЫКА", width=100, height=36,
            fg_color="#29364B", hover_color="#3A4C68",
            command=self.open_music_settings).pack(side="right")

        ranking = ctk.CTkFrame(right, fg_color="#101B2D", corner_radius=18)
        ranking.grid(row=2, column=0, sticky="nsew", pady=(0, 14))
        ranking.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(ranking, text="РЕЙТИНГ ЛУЧШИХ КРУГОВ", font=("Segoe UI", 11, "bold"),
                     text_color="#8EA3C4").pack(anchor="w", padx=18, pady=(15, 8))
        self.ranking_labels = []
        for _ in range(PILOT_COUNT):
            line = ctk.CTkFrame(ranking, fg_color="#152238", corner_radius=10)
            line.pack(fill="x", padx=12, pady=4)
            rank = ctk.CTkLabel(line, text="—", width=28, font=("Segoe UI", 13, "bold"), text_color="#8EA3C4")
            rank.pack(side="left", padx=(8, 2), pady=8)
            pilot = ctk.CTkLabel(line, text="Свободный слот", font=("Segoe UI", 11, "bold"), text_color="#DCE6F6")
            pilot.pack(side="left", padx=6)
            lap = ctk.CTkLabel(line, text="—", font=("Consolas", 12, "bold"), text_color="#35D6C5")
            lap.pack(side="right", padx=12)
            self.ranking_labels.append((line, rank, pilot, lap))

        footer = ctk.CTkFrame(right, fg_color="#0D1525", corner_radius=12)
        footer.grid(row=3, column=0, sticky="ew")
        ctk.CTkLabel(footer, text="СОБЫТИЕ", font=("Segoe UI", 9, "bold"), text_color="#637A9D").pack(anchor="w", padx=14, pady=(8, 0))
        ctk.CTkLabel(footer, textvariable=self.last_event_text, font=("Segoe UI", 10),
                     text_color="#B8C7DE", wraplength=450, justify="left").pack(anchor="w", padx=14, pady=(2, 9))

        history = ctk.CTkFrame(main, fg_color="#101B2D", corner_radius=16)
        history.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(2, 0))
        history.grid_columnconfigure(0, weight=1)
        history.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(history, text="ИСТОРИЯ КРУГОВ", font=("Segoe UI", 11, "bold"),
                     text_color="#8EA3C4").grid(row=0, column=0, sticky="w", padx=16, pady=(10, 5))
        columns = ("pilot", "lap", "lap_time", "total", "rssi", "received")
        self.table = ttk.Treeview(history, columns=columns, show="headings", height=5)
        headings = [("pilot", "ПИЛОТ", 190), ("lap", "КРУГ", 70), ("lap_time", "ВРЕМЯ КРУГА", 150),
                    ("total", "ОБЩЕЕ ВРЕМЯ", 150), ("rssi", "RSSI", 80), ("received", "ВРЕМЯ СОБЫТИЯ", 210)]
        for key, label, width in headings:
            self.table.heading(key, text=label)
            self.table.column(key, width=width, anchor="center")
        self.table.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))

        self.update_pilot_cards()
        self.update_ranking()
        self.apply_theme()

    def _metric(self, parent, label, value, column, color):
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.grid(row=0, column=column, sticky="w")
        ctk.CTkLabel(box, text=label, font=("Segoe UI", 9, "bold"), text_color="#7186A8").pack(anchor="w")
        val = ctk.CTkLabel(box, text=value, font=("Segoe UI", 18, "bold"), text_color=color)
        val.pack(anchor="w", pady=(2, 0))
        return val

    def on_transport_change(self, value=None):
        wifi = self.transport_var.get() == "Wi-Fi"
        self.port_combo.configure(state="disabled" if wifi else "normal")
        self.host_entry.configure(state="normal" if wifi else "disabled")

    def refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.port_combo.configure(values=ports or ["Нет портов"])
        if self.port_var.get() not in ports:
            self.port_var.set(ports[0] if ports else "Нет портов")

    def connect(self):
        if self.transport_var.get() == "Wi-Fi":
            host = self.host_var.get().strip() or "192.168.4.1"
            url = f"ws://{host}:81"
            try:
                self.stop_reader.clear()
                self.ws_app = websocket.WebSocketApp(url, on_open=self.ws_on_open, on_message=self.ws_on_message, on_error=self.ws_on_error, on_close=self.ws_on_close)
                self.reader_thread = threading.Thread(target=self.ws_app.run_forever, kwargs={"ping_interval": 20, "ping_timeout": 10}, daemon=True)
                self.reader_thread.start()
                self.connection_text.set(f"ПОДКЛЮЧЕНИЕ WI-FI  •  {host}")
                self.connection_badge.configure(text_color="#72B7FF", fg_color="#172E4B")
                self.connect_btn.configure(state="disabled")
                self.disconnect_btn.configure(state="normal")
                self.receiver_text.set("ПОДКЛЮЧАЕМСЯ К ПРИЁМНИКУ")
                self.last_event_text.set(f"WebSocket: {url}")
            except Exception as exc:
                self.ws_app = None
                messagebox.showerror("Ошибка Wi-Fi", str(exc))
            return
        port_name = self.port_var.get().strip()
        if not port_name or port_name == "Нет портов":
            messagebox.showwarning(APP_NAME, "Выберите доступный COM-порт.")
            return
        try:
            self.serial_port = serial.Serial(port_name, BAUDRATE, timeout=0.5, write_timeout=1)
            self.stop_reader.clear()
            self.serial_port.write(b"STATUS\n")
            self.reader_thread = threading.Thread(target=self.reader_loop, daemon=True)
            self.reader_thread.start()
            self.connection_text.set(f"ПОДКЛЮЧЕНО  •  {port_name}")
            self.connection_badge.configure(text_color="#55E0B5", fg_color="#12352F")
            self.connect_btn.configure(state="disabled")
            self.disconnect_btn.configure(state="normal")
            self.receiver_text.set("ПРИЁМНИК НА СВЯЗИ")
            self.last_event_text.set(f"Подключено к {port_name}, скорость 115200")
        except (serial.SerialException, OSError) as exc:
            self.serial_port = None
            messagebox.showerror("Ошибка подключения", str(exc))

    def ws_on_open(self, ws):
        self.events.put({"type": "transport", "message": "Wi-Fi WebSocket подключён"})
        try:
            ws.send("STATUS")
        except Exception:
            pass

    def ws_on_message(self, ws, message):
        for part in str(message).splitlines():
            line = part.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    event["_received"] = datetime.now().astimezone().isoformat(timespec="seconds")
                    event["_monotonic_received"] = time.monotonic()
                    self.events.put(event)
            except json.JSONDecodeError:
                self.events.put({"type": "text", "message": line})

    def ws_on_error(self, ws, error):
        self.events.put({"type": "transport_error", "message": str(error)})

    def ws_on_close(self, ws, status_code, message):
        if not self.stop_reader.is_set():
            self.events.put({"type": "transport_closed", "message": str(message or status_code or "Соединение закрыто")})

    def send_command(self, command):
        if self.transport_var.get() == "Wi-Fi":
            if self.ws_app is None or self.ws_app.sock is None or not self.ws_app.sock.connected:
                raise OSError("Нет подключения WebSocket")
            self.ws_app.send(command)
        else:
            if self.serial_port is None or not self.serial_port.is_open:
                raise OSError("Нет подключения USB")
            self.serial_port.write((command + "\n").encode("utf-8"))

    def reader_loop(self):
        while not self.stop_reader.is_set():
            try:
                port = self.serial_port
                if port is None:
                    break
                raw = port.readline()
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                    if isinstance(event, dict):
                        event["_received"] = datetime.now().astimezone().isoformat(timespec="seconds")
                        event["_monotonic_received"] = time.monotonic()
                        self.events.put(event)
                except json.JSONDecodeError:
                    self.events.put({"type": "text", "message": line})
            except (serial.SerialException, OSError) as exc:
                if not self.stop_reader.is_set():
                    self.events.put({"type": "reader_error", "message": str(exc)})
                break

    def process_events(self):
        try:
            while True:
                self.handle_event(self.events.get_nowait())
        except queue.Empty:
            pass
        self.root.after(100, self.process_events)

    def resolve_pilot(self, event):
        pid = str(event.get("pilot") or event.get("pilot_id") or self.selected_pilot).strip()
        if pid not in self.pilots:
            # Keep unknown IDs visible by assigning a free slot; never overwrite an active pilot.
            free = next((key for key, p in self.pilots.items() if not p["started"] and p["laps"] == 0 and p["status"] == "ОЖИДАНИЕ"), None)
            if free is not None:
                old = self.pilots.pop(free)
                self.pilots[pid] = self.new_pilot(pid, old["name"], old["enabled"])
                self.pilot_cards[pid] = self.pilot_cards.pop(free)
                self.pilot_cards[pid]["ident"].configure(text=pid)
                self.pilot_cards[pid]["name"].configure(text=old["name"])
            else:
                return None
        return pid

    def handle_event(self, event):
        kind = event.get("type", "")
        received = event.get("_received", datetime.now().astimezone().isoformat(timespec="seconds"))
        if kind == "boot":
            self.receiver_text.set(f"ПРИЁМНИК ГОТОВ  •  {event.get('firmware', '')}")
            self.last_event_text.set("ESP32-S3 перезапущен")
            return
        if kind in ("status", "telemetry", "start", "lap"):
            pid = self.resolve_pilot(event)
            if pid is None:
                self.last_event_text.set(f"Неизвестный пилот: {event.get('pilot', '—')} — нет свободного слота")
                return
            p = self.pilots[pid]
            p["last_seen"] = time.time()
            rssi = event.get("filtered_rssi", event.get("rssi", event.get("raw_rssi")))
            if rssi is not None:
                p["rssi"] = safe_int(rssi, None)
            if kind == "telemetry":
                if not p["finished"]:
                    p["status"] = "СИГНАЛ BLE"
                self.receiver_text.set("ПРИЁМНИК ПОЛУЧАЕТ TELEMETRY")
            elif kind == "status":
                if not p["finished"]:
                    p["status"] = str(event.get("state", "НА СВЯЗИ")).upper()
            elif kind in ("start", "lap"):
                try:
                    crossing_time = float(event.get("_monotonic_received", time.monotonic()))
                except (TypeError, ValueError):
                    crossing_time = time.monotonic()
                if self.race_phase != "running" or self.race_start_monotonic is None:
                    p["status"] = "ОЖИДАНИЕ СТАРТА"
                    self.update_pilot_cards()
                    return
                if crossing_time < self.race_start_monotonic or p["finished"]:
                    return

                first_counted_crossing = not p["started"]
                firmware_lap_ms = safe_int(event.get("lap_time_ms"), -1)
                if first_counted_crossing:
                    # The first gate pass after the common start signal is lap 1.
                    lap_ms = max(0, int((crossing_time - self.race_start_monotonic) * 1000))
                else:
                    # Keep receiver-side high-resolution lap timing where available.
                    lap_ms = firmware_lap_ms if firmware_lap_ms >= 0 else max(
                        0, int((crossing_time - p["last_crossing_monotonic"]) * 1000))

                # Sum the lap durations: firmware total_time_ms may include pre-start passes.
                total_ms = max(0, safe_int(p["total_ms"], 0)) + lap_ms
                lap_no = p["laps"] + 1
                p["laps"] = lap_no
                p["last_ms"] = lap_ms
                p["total_ms"] = total_ms
                p["last_crossing_monotonic"] = crossing_time
                p["started"] = True
                is_best = p["best_ms"] is None or lap_ms < p["best_ms"]
                if is_best:
                    p["best_ms"] = lap_ms
                    p["flash"] = 10

                self.rows.append({
                    "pilot_id": pid, "pilot": p["name"], "lap": lap_no,
                    "lap_time_ms": lap_ms, "total_time_ms": total_ms,
                    "rssi": p["rssi"] if p["rssi"] is not None else "",
                    "received": received,
                })
                self.table.insert("", 0, values=(
                    p["name"], lap_no, fmt_ms(lap_ms), fmt_ms(total_ms),
                    p["rssi"] if p["rssi"] is not None else "—",
                    received.replace("T", " ")))

                if lap_no >= self.race_laps:
                    p["finished"] = True
                    p["status"] = "ФИНИШ"
                    p["total_ms"] = total_ms
                    p["last_crossing_monotonic"] = None
                    self.rows.append({
                        "pilot_id": pid, "pilot": p["name"], "lap": "ФИНИШ",
                        "lap_time_ms": "", "total_time_ms": total_ms,
                        "rssi": p["rssi"] if p["rssi"] is not None else "",
                        "received": received,
                    })
                    self.table.insert("", 0, values=(
                        p["name"], "ФИНИШ", "—", fmt_ms(total_ms),
                        p["rssi"] if p["rssi"] is not None else "—",
                        received.replace("T", " ")))
                    self.last_event_text.set(
                        f"ФИНИШ  •  {p['name']} ({pid})  •  {lap_no}/{self.race_laps} кругов  •  "
                        f"ОБЩЕЕ ВРЕМЯ: {fmt_ms(total_ms)}")
                else:
                    p["status"] = "В ЗАЕЗДЕ"
                    self.last_event_text.set(
                        f"{p['name']}  •  круг {lap_no}/{self.race_laps}: {fmt_ms(lap_ms)}"
                        + ("  ★ ЛУЧШИЙ КРУГ" if is_best else ""))
                finished_count = sum(1 for pilot in self.pilots.values() if pilot["finished"])
                self.race_text.set(f"ЗАЕЗД ИДЁТ  •  ФИНИШ: {finished_count}")
                active_pilots = [pilot for pilot in self.pilots.values() if pilot["started"] or pilot["finished"]]
                if active_pilots and all(pilot["finished"] for pilot in active_pilots):
                    self.stop_race(all_finished=True)
            self.update_pilot_cards()
            self.update_ranking()
            if kind in ("start", "lap"):
                self.update_best_lap(is_best)
        elif kind == "error":
            self.last_event_text.set(f"ОШИБКА ПРИЁМНИКА: {event.get('message', '')}")
        elif kind == "transport":
            self.connection_text.set("ПОДКЛЮЧЕНО  •  WI-FI")
            self.connection_badge.configure(text_color="#55E0B5", fg_color="#12352F")
            self.receiver_text.set("ПРИЁМНИК НА СВЯЗИ ПО WI-FI")
            self.last_event_text.set(event.get("message", "Wi-Fi подключён"))
        elif kind in ("transport_error", "transport_closed"):
            self.connection_text.set("ОШИБКА WI-FI / НЕТ СВЯЗИ")
            self.connection_badge.configure(text_color="#FFB86B", fg_color="#302315")
            self.connect_btn.configure(state="normal")
            self.disconnect_btn.configure(state="disabled")
            self.receiver_text.set("ОЖИДАНИЕ ПОДКЛЮЧЕНИЯ")
            self.last_event_text.set(event.get("message", "Соединение потеряно"))
        elif kind == "reader_error":
            self.disconnect()
            messagebox.showerror("Ошибка Serial", event.get("message", "Ошибка чтения порта"))
        elif kind == "text":
            self.last_event_text.set(event.get("message", "")[:120])

    def update_best_lap(self, new_record=False):
        eligible = [(p["best_ms"], p["name"], pid) for pid, p in self.pilots.items() if p["best_ms"] is not None]
        if not eligible:
            self.best_name.configure(text="ОЖИДАЕМ РЕЗУЛЬТАТЫ")
            self.best_time.configure(text="—:—.———")
            self.best_sub.configure(text="РЕКОРД НЕ УСТАНОВЛЕН")
            return
        ms, name, pid = min(eligible)
        self.best_name.configure(text=f"{name}  •  {pid}")
        self.best_time.configure(text=fmt_ms(ms))
        self.best_sub.configure(text="НОВЫЙ РЕКОРД!" if new_record else "ЛУЧШИЙ РЕЗУЛЬТАТ СЕССИИ")
        if new_record:
            self.best_time.configure(text_color="#FFFFFF")

    def update_pilot_cards(self):
        for pid, p in self.pilots.items():
            card = self.pilot_cards.get(pid)
            if not card:
                continue
            card["name"].configure(text=p["name"])
            card["status"].configure(text=p["status"])
            card["last"].configure(text=fmt_ms(p["last_ms"]))
            card["best"].configure(text=fmt_ms(p["best_ms"]))
            card["laps"].configure(text=str(p["laps"]))
            live_total = p["total_ms"]
            if p["started"] and not p["finished"] and self.race_start_monotonic is not None:
                live_total = int((time.monotonic() - self.race_start_monotonic) * 1000)
            card["total"].configure(text=fmt_ms(live_total))
            if p["status"] == "В ЗАЕЗДЕ":
                card["status"].configure(text_color="#55E0B5", fg_color="#12352F")
            elif p["status"] == "ФИНИШ":
                card["status"].configure(text_color="#FFD166", fg_color="#493B1C")
            elif p["status"] == "СИГНАЛ BLE":
                card["status"].configure(text_color="#72B7FF", fg_color="#172E4B")
            else:
                card["status"].configure(text_color="#9AAAC3", fg_color="#25344A")

    def update_ranking(self):
        ranked = sorted(((p["best_ms"], p["name"], pid) for pid, p in self.pilots.items()
                         if p["best_ms"] is not None), key=lambda item: item[0])
        for i, widgets in enumerate(self.ranking_labels):
            line, rank, name, lap = widgets
            if i < len(ranked):
                ms, pilot_name, pid = ranked[i]
                rank.configure(text=f"{i + 1:02d}")
                name.configure(text=pilot_name)
                lap.configure(text=fmt_ms(ms))
                color = "#173C37" if i == 0 else "#18283E" if i < 3 else "#152238"
                line.configure(fg_color=color)
            else:
                rank.configure(text="—")
                name.configure(text="Ожидание пилота")
                lap.configure(text="—")
                line.configure(fg_color="#152238")
        self.update_best_lap()

    def animate(self):
        pulse = int((time.time() * 3) % 2)
        for p in self.pilots.values():
            if p["flash"] > 0:
                p["flash"] -= 1
                card = self.pilot_cards.get(p["id"])
                if card:
                    card["frame"].configure(border_color="#35D6C5" if pulse else "#A4FFF0",
                                             border_width=2)
            else:
                card = self.pilot_cards.get(p["id"])
                if card:
                    card["frame"].configure(border_color="#1D2D45", border_width=1)
        self.update_pilot_cards()
        self.root.after(250, self.animate)

    def _beep_async(self, frequency, duration_ms):
        def play():
            try:
                winsound.Beep(frequency, duration_ms)
            except RuntimeError:
                pass
        threading.Thread(target=play, daemon=True).start()

    def on_lap_count_change(self, value=None):
        self.race_laps = max(1, min(50, safe_int(value or self.lap_count_var.get(), 5)))
        self.lap_count_var.set(str(self.race_laps))
        self.save_settings()

    def start_race(self):
        connected = (
            self.ws_app is not None and self.ws_app.sock is not None and self.ws_app.sock.connected
        ) if self.transport_var.get() == "Wi-Fi" else (
            self.serial_port is not None and self.serial_port.is_open
        )
        if not connected:
            messagebox.showwarning(APP_NAME, "Сначала подключитесь к приёмнику.")
            return
        if self.race_phase in ("countdown", "running"):
            return
        if self.race_phase == "stopped":
            messagebox.showinfo(APP_NAME, "Сначала сбросьте результаты предыдущего заезда.")
            return
        self.stop_music()
        self.race_laps = max(1, min(50, safe_int(self.lap_count_var.get(), 5)))
        self.save_settings()
        self.race_phase = "countdown"
        self.countdown_sound_cancel.set()
        self.countdown_sound_cancel = threading.Event()
        countdown_started_at = time.monotonic()
        self.countdown_deadline = countdown_started_at + 10.0
        self.last_countdown_beep = None
        self.countdown_sound_thread = threading.Thread(
            target=self._countdown_sound_sequence,
            args=(countdown_started_at, self.countdown_sound_cancel),
            daemon=True,
            name="FPV-countdown-sound",
        )
        self.countdown_sound_thread.start()
        self.start_btn.configure(state="disabled", text="ОТСЧЁТ...")
        self.stop_btn.configure(state="normal")
        self.race_text.set("ОБРАТНЫЙ ОТСЧЁТ")
        self.countdown_label.configure(text="10", text_color="#FFD166")
        self.last_event_text.set(f"Старт через 10 секунд  •  дистанция {self.race_laps} кругов")
        self._countdown_tick()

    def _countdown_sound_sequence(self, started_at, cancel_event):
        # One dedicated worker plays the complete sequence, independently of Tkinter.
        # Three short warning beeps, then one long start tone of a different pitch.
        for second_mark in (7, 8, 9):
            delay = started_at + second_mark - time.monotonic()
            if delay > 0 and cancel_event.wait(delay):
                return
            if cancel_event.is_set():
                return
            try:
                winsound.Beep(880, 160)
            except RuntimeError:
                pass

        delay = started_at + 10.0 - time.monotonic()
        if delay > 0 and cancel_event.wait(delay):
            return
        if cancel_event.is_set():
            return
        try:
            winsound.Beep(1450, 1000)
        except RuntimeError:
            pass

    def _countdown_tick(self):
        if self.race_phase != "countdown" or self.countdown_deadline is None:
            return
        remaining_time = self.countdown_deadline - time.monotonic()
        remaining = max(0, int(remaining_time + 0.999))
        if remaining > 0:
            self.countdown_label.configure(text=str(remaining), text_color="#FFD166")
            self.countdown_job = self.root.after(50, self._countdown_tick)
            return

        self.race_phase = "running"
        self.race_start_monotonic = time.monotonic()
        self.race_start_wall = datetime.now().astimezone()
        self.countdown_label.configure(text="СТАРТ!", text_color="#35D6C5")
        self.race_text.set("ЗАЕЗД ИДЁТ")
        self.stop_btn.configure(state="normal")
        self.last_event_text.set(
            f"СТАРТ ЗАЕЗДА  •  {self.race_start_wall.strftime('%H:%M:%S')}  •  "
            f"дистанция {self.race_laps} кругов")
        # The countdown sound worker plays the long start tone at this moment.
        # Music begins only after the long start tone has finished.
        self.root.after(1050, self.play_music_after_start)

    def refresh_music_tracks(self):
        self.music_dir.mkdir(parents=True, exist_ok=True)
        return sorted(
            (path.name for path in self.music_dir.iterdir()
             if path.is_file() and path.suffix.lower() == ".mp3"),
            key=str.lower)

    def open_music_settings(self):
        dialog = ctk.CTkToplevel(self.root)
        dialog.title("Музыка старта")
        dialog.geometry("500x300")
        dialog.configure(fg_color="#0D1525")
        dialog.transient(self.root)
        dialog.grab_set()
        ctk.CTkLabel(dialog, text="МУЗЫКА ПОСЛЕ СТАРТОВОГО СИГНАЛА",
                     font=("Segoe UI", 17, "bold"), text_color="#F0F5FF").pack(
                         anchor="w", padx=22, pady=(22, 12))
        tracks = self.refresh_music_tracks()
        enabled_var = tk.BooleanVar(value=self.music_enabled)
        selected_var = tk.StringVar(
            value=self.music_track if self.music_track in tracks else (tracks[0] if tracks else "Нет MP3-файлов"))
        ctk.CTkCheckBox(
            dialog, text="Включать музыку после сигнала старта",
            variable=enabled_var, text_color="#DCE6F6").pack(anchor="w", padx=24, pady=8)
        ctk.CTkLabel(dialog, text=f"Папка: {self.music_dir}",
                     font=("Segoe UI", 10), text_color="#8EA3C4",
                     wraplength=450).pack(anchor="w", padx=24, pady=(8, 4))
        track_menu = ctk.CTkOptionMenu(
            dialog, variable=selected_var, values=tracks or ["Нет MP3-файлов"],
            width=440, height=36)
        track_menu.pack(padx=24, pady=10)

        def save_music():
            self.music_enabled = bool(enabled_var.get())
            chosen = selected_var.get()
            self.music_track = chosen if chosen in tracks else ""
            self.save_settings()
            dialog.destroy()

        def refresh_tracks():
            nonlocal tracks
            tracks = self.refresh_music_tracks()
            track_menu.configure(values=tracks or ["Нет MP3-файлов"])
            selected_var.set(self.music_track if self.music_track in tracks else (
                tracks[0] if tracks else "Нет MP3-файлов"))

        actions = ctk.CTkFrame(dialog, fg_color="transparent")
        actions.pack(fill="x", padx=24, pady=(8, 18))
        ctk.CTkButton(actions, text="ОБНОВИТЬ СПИСОК", width=170,
                      fg_color="#29364B", hover_color="#3A4C68",
                      command=refresh_tracks).pack(side="left")
        ctk.CTkButton(actions, text="СОХРАНИТЬ", width=140,
                      fg_color="#087F75", hover_color="#0A9C8F",
                      command=save_music).pack(side="right")

    def play_music_after_start(self):
        if self.race_phase != "running" or not self.music_enabled:
            return
        tracks = self.refresh_music_tracks()
        selected = self.music_track if self.music_track in tracks else (tracks[0] if tracks else "")
        if not selected:
            self.last_event_text.set("Заезд начался • папка music не содержит MP3")
            return
        try:
            self.music_track = selected
            self.music_player.play(self.music_dir / selected)
            self.last_event_text.set(f"Музыка: {selected}")
        except Exception as exc:
            self.last_event_text.set(f"Не удалось запустить MP3: {exc}")

    def stop_music(self):
        try:
            self.music_player.stop()
        except Exception:
            pass

    def edit_pilots(self):
        dialog = ctk.CTkToplevel(self.root)
        dialog.title("Настройка пилотов")
        dialog.geometry("520x500")
        dialog.configure(fg_color="#0D1525")
        dialog.transient(self.root)
        dialog.grab_set()
        ctk.CTkLabel(dialog, text="ИМЕНА УЧАСТНИКОВ", font=("Segoe UI", 20, "bold"),
                     text_color="#F0F5FF").pack(anchor="w", padx=24, pady=(22, 8))
        entries = {}
        for pid, p in self.pilots.items():
            row = ctk.CTkFrame(dialog, fg_color="#142138", corner_radius=10)
            row.pack(fill="x", padx=20, pady=5)
            ctk.CTkLabel(row, text=pid, width=100, font=("Consolas", 12),
                         text_color="#6F87AA").pack(side="left", padx=12, pady=10)
            entry = ctk.CTkEntry(row, width=290, height=34)
            entry.insert(0, p["name"])
            entry.pack(side="left", padx=8)
            entries[pid] = entry

        def save():
            for pid, entry in entries.items():
                value = entry.get().strip()
                if value:
                    self.pilots[pid]["name"] = value[:32]
            self.save_settings()
            self.update_pilot_cards()
            self.update_ranking()
            for row in self.rows:
                if row["pilot_id"] in self.pilots:
                    row["pilot"] = self.pilots[row["pilot_id"]]["name"]
            dialog.destroy()
        ctk.CTkButton(dialog, text="СОХРАНИТЬ", height=42, fg_color="#087F75",
                      hover_color="#0A9C8F", command=save).pack(fill="x", padx=20, pady=20)

    def stop_race(self, all_finished=False):
        if self.race_phase not in ("countdown", "running"):
            return
        if self.countdown_job is not None:
            try:
                self.root.after_cancel(self.countdown_job)
            except tk.TclError:
                pass
            self.countdown_job = None
        self.countdown_sound_cancel.set()
        self.stop_music()
        self.countdown_deadline = None
        self.race_phase = "stopped"
        now = time.monotonic()
        for p in self.pilots.values():
            if p["enabled"] and not p["finished"]:
                p["status"] = "ЧМО"
                if p["started"] and self.race_start_monotonic is not None:
                    p["total_ms"] = int((now - self.race_start_monotonic) * 1000)
        self.start_btn.configure(state="normal", text="▶  СТАРТ")
        self.stop_btn.configure(state="disabled")
        self.countdown_label.configure(text="ЗАЕЗД ЗАВЕРШЁН", text_color="#FFD166")
        finished = sum(1 for p in self.pilots.values() if p["finished"])
        self.race_text.set("ВСЕ ФИНИШИРОВАЛИ" if all_finished else f"ЗАЕЗД ОСТАНОВЛЕН  •  ФИНИШ: {finished}")
        self.last_event_text.set("Все участники финишировали" if all_finished else "Заезд остановлен. Не финишировавшие пилоты отмечены как ЧМО.")
        self.update_pilot_cards()
        self.update_ranking()

    def _results_order(self):
        pilots = list(self.pilots.items())
        pilots.sort(key=lambda item: (
            0 if item[1]["finished"] else 1,
            item[1]["total_ms"] if item[1]["finished"] and item[1]["total_ms"] is not None else 0,
            -item[1]["laps"],
            item[1]["total_ms"] if item[1]["total_ms"] is not None else float("inf"),
            item[1]["name"].lower()))
        return pilots

    def show_results(self):
        colors = self._theme_colors()
        dialog = ctk.CTkToplevel(self.root)
        dialog.title("Результаты заезда")
        dialog.geometry("980x620")
        dialog.minsize(760, 480)
        dialog.configure(fg_color=colors["window"])
        dialog.transient(self.root)
        ctk.CTkLabel(dialog, text="ИТОГОВЫЕ РЕЗУЛЬТАТЫ",
                     font=("Segoe UI", 22, "bold"), text_color=colors["text"]).pack(anchor="w", padx=22, pady=(20, 4))
        ctk.CTkLabel(dialog, text="Дважды нажмите на пилота, чтобы открыть график его кругов",
                     font=("Segoe UI", 11), text_color=colors["muted"]).pack(anchor="w", padx=22, pady=(0, 12))
        frame = ctk.CTkFrame(dialog, fg_color=colors["panel"], corner_radius=12)
        frame.pack(fill="both", expand=True, padx=18, pady=(0, 18))
        cols = ("place", "pilot", "laps", "total", "best", "status")
        table = ttk.Treeview(frame, columns=cols, show="headings", height=12)
        for key, title, width in (
            ("place", "МЕСТО", 80), ("pilot", "ПИЛОТ", 240), ("laps", "КРУГИ", 90),
            ("total", "ОБЩЕЕ ВРЕМЯ", 170), ("best", "ЛУЧШИЙ КРУГ", 170), ("status", "СТАТУС", 130)):
            table.heading(key, text=title)
            table.column(key, width=width, anchor="center")
        table.pack(fill="both", expand=True, padx=12, pady=12)
        for place, (pid, p) in enumerate(self._results_order(), 1):
            total = fmt_ms(p["total_ms"])
            if p["started"] and not p["finished"] and self.race_phase == "running" and self.race_start_monotonic is not None:
                total = fmt_ms(int((time.monotonic() - self.race_start_monotonic) * 1000))
            table.insert("", "end", iid=pid, values=(place, p["name"], p["laps"], total, fmt_ms(p["best_ms"]), p["status"]))
        def open_selected(_event=None):
            selected = table.selection()
            if selected:
                self.show_pilot_lap_chart(selected[0])
        table.bind("<Double-1>", open_selected)
        table.bind("<Return>", open_selected)
        ctk.CTkButton(dialog, text="ЗАКРЫТЬ", width=130, command=dialog.destroy).pack(pady=(0, 16))

    def show_pilot_lap_chart(self, pid):
        p = self.pilots.get(pid)
        if not p:
            return
        laps = [(safe_int(row.get("lap"), -1), safe_int(row.get("lap_time_ms"), 0))
                for row in self.rows if row.get("pilot_id") == pid and str(row.get("lap", "")).isdigit()]
        laps.sort(key=lambda item: item[0])
        colors = self._theme_colors()
        chart = ctk.CTkToplevel(self.root)
        chart.title(f"Круги — {p['name']}")
        chart.geometry("820x500")
        chart.configure(fg_color=colors["window"])
        chart.transient(self.root)
        ctk.CTkLabel(chart, text=f"{p['name']}  •  ГРАФИК КРУГОВ",
                     font=("Segoe UI", 20, "bold"), text_color=colors["text"]).pack(anchor="w", padx=20, pady=(18, 4))
        ctk.CTkLabel(chart, text=f"Лучший круг: {fmt_ms(p['best_ms'])}    Всего кругов: {len(laps)}",
                     text_color=colors["muted"]).pack(anchor="w", padx=20, pady=(0, 8))
        canvas = tk.Canvas(chart, bg=colors["panel"], highlightthickness=0, height=340)
        canvas.pack(fill="both", expand=True, padx=18, pady=(4, 18))
        if not laps:
            canvas.create_text(400, 160, text="Пилот ещё не проехал ни одного круга",
                               fill=colors["muted"], font=("Segoe UI", 14))
            return
        canvas.update_idletasks()
        width, height = max(500, canvas.winfo_width()), max(260, canvas.winfo_height())
        left, right, top, bottom = 75, width - 35, 25, height - 55
        values = [v for _, v in laps]
        low, high = min(values), max(values)
        spread = max(1, high - low)
        points = []
        for index, (lap_no, value) in enumerate(laps):
            x = left + (right - left) * (index / max(1, len(laps) - 1))
            y = bottom - (value - low) / spread * (bottom - top)
            points.append((x, y, lap_no, value))
        canvas.create_line(left, top, left, bottom, fill=colors["muted"])
        canvas.create_line(left, bottom, right, bottom, fill=colors["muted"])
        canvas.create_text(8, top, anchor="w", text=fmt_ms(high), fill=colors["muted"])
        canvas.create_text(8, bottom, anchor="w", text=fmt_ms(low), fill=colors["muted"])
        if len(points) > 1:
            for a, b in zip(points, points[1:]):
                canvas.create_line(a[0], a[1], b[0], b[1], fill=colors["accent"], width=3)
        for x, y, lap_no, value in points:
            canvas.create_oval(x-5, y-5, x+5, y+5, fill=colors["accent"], outline="")
            canvas.create_text(x, bottom+20, text=str(lap_no), fill=colors["text"])
            canvas.create_text(x, y-16, text=fmt_ms(value), fill=colors["text"], font=("Segoe UI", 9, "bold"))

    def _theme_colors(self):
        themes = {
            "Светлая (Ozon)": {"window":"#F3F7FC","panel":"#FFFFFF","text":"#172B4D","muted":"#64748B","accent":"#005BFF","button":"#005BFF","border":"#D7E3F3"},
            "Темная (Pornhub)": {"window":"#080808","panel":"#171717","text":"#F5F5F5","muted":"#A3A3A3","accent":"#FF9900","button":"#FF9900","border":"#333333"},
            "Цветная (Google)": {"window":"#F8F9FA","panel":"#FFFFFF","text":"#202124","muted":"#5F6368","accent":"#4285F4","button":"#34A853","border":"#DADCE0"},
        }
        return themes.get(self.theme_var.get(), themes["Темная (Pornhub)"])

    def change_theme(self, value=None):
        self.theme = value or self.theme_var.get()
        self.theme_var.set(self.theme)
        self.apply_theme()
        self.save_settings()

    def apply_theme(self):
        colors = self._theme_colors()
        mapping = {
            "#080D18": colors["window"], "#0D1525": colors["panel"], "#101B2D": colors["panel"],
            "#111D30": colors["panel"], "#111A2B": colors["panel"], "#142138": colors["panel"],
            "#152238": colors["panel"], "#18283E": colors["panel"], "#1A2940": colors["border"],
            "#1D2D45": colors["border"], "#25344A": colors["border"], "#263B5A": colors["border"],
            "#29364B": colors["border"], "#2B4263": colors["border"], "#087F75": colors["button"],
            "#0A9C8F": colors["accent"], "#35D6C5": colors["accent"], "#55E0B5": colors["accent"],
            "#E8EEF9": colors["text"], "#F0F5FF": colors["text"], "#F4F7FC": colors["text"],
            "#DCE6F6": colors["text"], "#B8C7DE": colors["muted"], "#8EA3C4": colors["muted"],
            "#7186A8": colors["muted"], "#637A9D": colors["muted"], "#7D91B2": colors["muted"],
            "#AFC4E8": colors["muted"], "#7D3545": "#C62828" if self.theme.startswith("Светлая") else "#7D3545",
            "#A64258": "#B71C1C" if self.theme.startswith("Светлая") else "#A64258",
        }
        previous_name = getattr(self, "_applied_theme_name", None)
        if previous_name:
            previous = {
                "Светлая (Ozon)": {"window":"#F3F7FC","panel":"#FFFFFF","text":"#172B4D","muted":"#64748B","accent":"#005BFF","button":"#005BFF","border":"#D7E3F3"},
                "Темная (Pornhub)": {"window":"#080808","panel":"#171717","text":"#F5F5F5","muted":"#A3A3A3","accent":"#FF9900","button":"#FF9900","border":"#333333"},
                "Цветная (Google)": {"window":"#F8F9FA","panel":"#FFFFFF","text":"#202124","muted":"#5F6368","accent":"#4285F4","button":"#34A853","border":"#DADCE0"},
            }.get(previous_name, {})
            for key in ("window", "panel", "text", "muted", "accent", "button", "border"):
                if key in previous:
                    mapping[previous[key].upper()] = colors[key]
        def recolor(widget):
            for option in ("fg_color", "hover_color", "border_color", "text_color", "button_color"):
                try:
                    current = widget.cget(option)
                    if isinstance(current, str) and current.upper() in mapping:
                        widget.configure(**{option: mapping[current.upper()]})
                except (tk.TclError, ValueError):
                    pass
            try:
                children = widget.winfo_children()
            except tk.TclError:
                children = []
            for child in children:
                recolor(child)
        recolor(self.root)
        self._applied_theme_name = self.theme_var.get()
        self.root.configure(fg_color=colors["window"])
        style = ttk.Style()
        style.configure("Treeview", background=colors["panel"], foreground=colors["text"],
                        fieldbackground=colors["panel"], rowheight=34, borderwidth=0,
                        font=("Segoe UI", 11))
        style.configure("Treeview.Heading", background=colors["border"], foreground=colors["text"],
                        relief="flat", font=("Segoe UI", 10, "bold"))

    def reset_race(self):
        connected = (self.ws_app is not None and self.ws_app.sock is not None and self.ws_app.sock.connected) if self.transport_var.get() == "Wi-Fi" else (self.serial_port is not None and self.serial_port.is_open)
        if not connected:
            messagebox.showwarning(APP_NAME, "Сначала подключитесь к приёмнику.")
            return
        if not messagebox.askyesno("Сброс заезда", "Очистить результаты всех шести пилотов и отправить RESET приёмнику?"):
            return
        try:
            if self.countdown_job is not None:
                try:
                    self.root.after_cancel(self.countdown_job)
                except tk.TclError:
                    pass
                self.countdown_job = None
            self.race_phase = "idle"
            self.countdown_deadline = None
            self.countdown_sound_cancel.set()
            self.race_start_monotonic = None
            self.stop_music()
            self.start_btn.configure(state="normal", text="▶  СТАРТ")
            self.stop_btn.configure(state="disabled")
            self.countdown_label.configure(text="СТАРТ НЕ ДАН", text_color="#35D6C5")
            self.send_command("RESET")
            for pid, old in list(self.pilots.items()):
                self.pilots[pid] = self.new_pilot(pid, old["name"], old["enabled"])
            self.rows.clear()
            for item in self.table.get_children():
                self.table.delete(item)
            self.race_text.set("ГОТОВ К ЗАЕЗДУ")
            self.last_event_text.set("Результаты сброшены")
            self.countdown_label.configure(text="СТАРТ НЕ ДАН", text_color="#35D6C5")
            self.update_pilot_cards()
            self.update_ranking()
        except (serial.SerialException, OSError) as exc:
            messagebox.showerror("Ошибка сброса", str(exc))

    def export_csv(self):
        if not self.rows:
            messagebox.showinfo("Экспорт CSV", "Пока нет кругов для экспорта.")
            return
        filename = filedialog.asksaveasfilename(
            title="Сохранить результаты", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")], initialfile="fpv_timer_results.csv")
        if not filename:
            return
        try:
            with open(filename, "w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(file, fieldnames=[
                    "pilot_id", "pilot", "lap", "lap_time_ms", "total_time_ms", "rssi", "received"
                ], delimiter=";")
                writer.writeheader()
                writer.writerows(self.rows)
            messagebox.showinfo("Экспорт CSV", f"Результаты сохранены:\n{filename}")
        except OSError as exc:
            messagebox.showerror("Ошибка сохранения", str(exc))

    def toggle_fullscreen(self, _event=None):
        self.fullscreen = not self.fullscreen
        self.root.attributes("-fullscreen", self.fullscreen)
        return "break"

    def leave_fullscreen(self, _event=None):
        if self.fullscreen:
            self.fullscreen = False
            self.root.attributes("-fullscreen", False)
        return "break"

    def disconnect(self):
        self.stop_reader.set()
        ws = self.ws_app
        self.ws_app = None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        port = self.serial_port
        self.serial_port = None
        if port is not None:
            try:
                if port.is_open:
                    port.close()
            except (serial.SerialException, OSError):
                pass
        self.connection_text.set("ПРИЁМНИК НЕ ПОДКЛЮЧЁН")
        self.connection_badge.configure(text_color="#FFB86B", fg_color="#302315")
        self.connect_btn.configure(state="normal")
        self.disconnect_btn.configure(state="disabled")
        self.receiver_text.set("ОЖИДАНИЕ ПОДКЛЮЧЕНИЯ")

    def on_close(self):
        self.countdown_sound_cancel.set()
        self.stop_music()
        self.disconnect()
        self.root.destroy()


if __name__ == "__main__":
    root = ctk.CTk()
    app = FPVTimerApp(root)
    root.mainloop()
