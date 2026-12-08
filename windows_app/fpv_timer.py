import csv
import json
import queue
import threading
from datetime import datetime
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

import serial
import serial.tools.list_ports


BAUDRATE = 115200


def fmt_ms(value):
    try:
        value = max(0, int(value))
    except (TypeError, ValueError):
        return "—"
    minutes, rem = divmod(value, 60000)
    seconds, millis = divmod(rem, 1000)
    return f"{minutes:02d}:{seconds:02d}.{millis:03d}"


class FPVTimerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("FPV Timer — хронометраж")
        self.root.geometry("980x650")
        self.root.minsize(820, 540)

        self.serial_port = None
        self.reader_thread = None
        self.stop_reader = threading.Event()
        self.events = queue.Queue()
        self.rows = []
        self.pilot = "—"
        self.race_started = False

        self.port_var = tk.StringVar()
        self.connection_var = tk.StringVar(value="Отключено")
        self.receiver_var = tk.StringVar(value="Ожидание")
        self.pilot_var = tk.StringVar(value="—")
        self.rssi_var = tk.StringVar(value="—")
        self.ble_var = tk.StringVar(value="—")
        self.race_var = tk.StringVar(value="Не начат")
        self.laps_var = tk.StringVar(value="0")
        self.total_var = tk.StringVar(value="—")
        self.last_event_var = tk.StringVar(value="Нет событий")

        self._build_ui()
        self.refresh_ports()
        self.root.after(100, self.process_events)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        connection = ttk.LabelFrame(outer, text="Подключение", padding=10)
        connection.pack(fill="x")
        ttk.Label(connection, text="COM-порт:").pack(side="left")
        self.port_combo = ttk.Combobox(connection, textvariable=self.port_var, width=16, state="readonly")
        self.port_combo.pack(side="left", padx=(6, 8))
        ttk.Button(connection, text="Обновить", command=self.refresh_ports).pack(side="left")
        self.connect_btn = ttk.Button(connection, text="Подключить", command=self.connect)
        self.connect_btn.pack(side="left", padx=(14, 5))
        self.disconnect_btn = ttk.Button(connection, text="Отключить", command=self.disconnect, state="disabled")
        self.disconnect_btn.pack(side="left")
        ttk.Label(connection, textvariable=self.connection_var).pack(side="right")

        stats = ttk.LabelFrame(outer, text="Состояние приёмника", padding=10)
        stats.pack(fill="x", pady=10)
        fields = [
            ("Приёмник", self.receiver_var),
            ("Пилот", self.pilot_var),
            ("RSSI", self.rssi_var),
            ("BLE", self.ble_var),
        ]
        for i, (label, variable) in enumerate(fields):
            cell = ttk.Frame(stats)
            cell.grid(row=0, column=i, sticky="w", padx=(0, 30))
            ttk.Label(cell, text=label).pack(anchor="w")
            ttk.Label(cell, textvariable=variable, font=("Segoe UI", 12, "bold")).pack(anchor="w")

        race = ttk.LabelFrame(outer, text="Заезд", padding=10)
        race.pack(fill="x")
        for i, (label, variable) in enumerate([
            ("Статус", self.race_var), ("Кругов", self.laps_var), ("Общее время", self.total_var)
        ]):
            cell = ttk.Frame(race)
            cell.grid(row=0, column=i, sticky="w", padx=(0, 45))
            ttk.Label(cell, text=label).pack(anchor="w")
            ttk.Label(cell, textvariable=variable, font=("Segoe UI", 16, "bold")).pack(anchor="w")
        ttk.Button(race, text="Сбросить заезд", command=self.reset_race).grid(row=0, column=3, padx=10)

        laps = ttk.LabelFrame(outer, text="Круги", padding=8)
        laps.pack(fill="both", expand=True, pady=10)
        columns = ("lap", "lap_time", "total_time", "rssi", "received")
        self.table = ttk.Treeview(laps, columns=columns, show="headings", height=12)
        headings = {
            "lap": ("№", 55), "lap_time": ("Время круга", 140),
            "total_time": ("Общее время", 140), "rssi": ("RSSI", 80),
            "received": ("Получено на ПК", 190)
        }
        for key, (title, width) in headings.items():
            self.table.heading(key, text=title)
            self.table.column(key, width=width, anchor="center")
        scrollbar = ttk.Scrollbar(laps, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        self.table.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        bottom = ttk.Frame(outer)
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Экспорт CSV", command=self.export_csv).pack(side="left")
        ttk.Label(bottom, textvariable=self.last_event_var).pack(side="right")

    def refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.port_combo["values"] = ports
        if self.port_var.get() not in ports:
            self.port_var.set(ports[0] if ports else "")
        if not ports:
            self.connection_var.set("COM-порты не найдены")

    def connect(self):
        port_name = self.port_var.get().strip()
        if not port_name:
            messagebox.showwarning("FPV Timer", "Выберите COM-порт.")
            return
        try:
            self.serial_port = serial.Serial(port_name, BAUDRATE, timeout=0.5, write_timeout=1)
            self.stop_reader.clear()
            self.connection_var.set(f"Подключено: {port_name}")
            self.connect_btn.configure(state="disabled")
            self.disconnect_btn.configure(state="normal")
            self.serial_port.write(b"STATUS\n")
            self.reader_thread = threading.Thread(target=self.reader_loop, daemon=True)
            self.reader_thread.start()
        except (serial.SerialException, OSError) as exc:
            self.serial_port = None
            messagebox.showerror("Ошибка подключения", str(exc))

    def reader_loop(self):
        while not self.stop_reader.is_set():
            try:
                if self.serial_port is None:
                    break
                raw = self.serial_port.readline()
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                    if isinstance(event, dict):
                        event["_received"] = datetime.now().astimezone().isoformat(timespec="seconds")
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
                event = self.events.get_nowait()
                self.handle_event(event)
        except queue.Empty:
            pass
        self.root.after(100, self.process_events)

    def handle_event(self, event):
        kind = event.get("type", "")
        received = event.get("_received", datetime.now().astimezone().isoformat(timespec="seconds"))
        if kind == "boot":
            self.receiver_var.set("Готов")
            self.pilot = event.get("pilot", self.pilot)
            self.pilot_var.set(self.pilot)
            self.last_event_var.set("Приёмник запущен")
        elif kind in ("status", "telemetry"):
            self.pilot = event.get("pilot", self.pilot)
            self.pilot_var.set(self.pilot)
            rssi = event.get("filtered_rssi", event.get("rssi", event.get("raw_rssi")))
            self.rssi_var.set(str(rssi) if rssi is not None else "—")
            state = event.get("state")
            if state:
                self.ble_var.set(str(state))
            self.receiver_var.set("На связи")
            if kind == "status":
                self.last_event_var.set("Статус обновлён")
        elif kind == "start":
            self.race_started = True
            self.race_var.set("Старт дан")
            self.pilot = event.get("pilot", self.pilot)
            self.pilot_var.set(self.pilot)
            self.last_event_var.set(f"Старт · RSSI {event.get('rssi', '—')}")
        elif kind == "lap":
            lap_no = event.get("lap", len(self.rows) + 1)
            lap_ms = event.get("lap_time_ms")
            total_ms = event.get("total_time_ms")
            rssi = event.get("rssi", "—")
            row = {
                "pilot": event.get("pilot", self.pilot),
                "lap": lap_no,
                "lap_time_ms": lap_ms,
                "total_time_ms": total_ms,
                "rssi": rssi,
                "received": received,
            }
            self.rows.append(row)
            self.table.insert("", "end", values=(
                lap_no, fmt_ms(lap_ms), fmt_ms(total_ms), rssi, received.replace("T", " ")
            ))
            self.race_started = True
            self.race_var.set("Идёт заезд")
            self.laps_var.set(str(lap_no))
            self.total_var.set(fmt_ms(total_ms))
            self.last_event_var.set(f"Круг {lap_no} · {fmt_ms(lap_ms)}")
        elif kind == "error":
            self.last_event_var.set(f"Ошибка приёмника: {event.get('message', '')}")
        elif kind == "reader_error":
            self.connection_var.set("Ошибка чтения порта")
            self.disconnect()
            messagebox.showerror("Ошибка Serial", event.get("message", "Неизвестная ошибка"))
        elif kind == "text":
            self.last_event_var.set(event.get("message", "")[:100])

    def reset_race(self):
        if self.serial_port is None or not self.serial_port.is_open:
            messagebox.showwarning("FPV Timer", "Сначала подключитесь к приёмнику.")
            return
        try:
            self.serial_port.write(b"RESET\n")
            self.rows.clear()
            for item in self.table.get_children():
                self.table.delete(item)
            self.race_started = False
            self.race_var.set("Ожидание старта")
            self.laps_var.set("0")
            self.total_var.set("—")
            self.last_event_var.set("Отправлена команда RESET")
        except (serial.SerialException, OSError) as exc:
            messagebox.showerror("Ошибка", str(exc))

    def export_csv(self):
        if not self.rows:
            messagebox.showinfo("Экспорт CSV", "Пока нет кругов для экспорта.")
            return
        filename = filedialog.asksaveasfilename(
            title="Сохранить результаты", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")], initialfile="fpv_timer_results.csv"
        )
        if not filename:
            return
        try:
            with open(filename, "w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(file, fieldnames=[
                    "pilot", "lap", "lap_time_ms", "total_time_ms", "rssi", "received"
                ], delimiter=";")
                writer.writeheader()
                writer.writerows(self.rows)
            messagebox.showinfo("Экспорт CSV", f"Результаты сохранены:\n{filename}")
        except OSError as exc:
            messagebox.showerror("Ошибка сохранения", str(exc))

    def disconnect(self):
        self.stop_reader.set()
        port = self.serial_port
        self.serial_port = None
        if port is not None:
            try:
                if port.is_open:
                    port.close()
            except (serial.SerialException, OSError):
                pass
        self.connection_var.set("Отключено")
        self.connect_btn.configure(state="normal")
        self.disconnect_btn.configure(state="disabled")

    def on_close(self):
        self.disconnect()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = FPVTimerApp(root)
    root.mainloop()
