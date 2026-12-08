# FPV Timer для Windows

1. Установите Python 3.10+ и включите опцию **Add Python to PATH**.
2. Закройте Arduino Serial Monitor и другие программы, использующие COM-порт платы.
3. Запустите `Запустить_FPV_Timer.bat` либо выполните в PowerShell:

```powershell
python -m pip install -r requirements.txt
python fpv_timer.py
```

4. Выберите порт (например, COM4) и нажмите «Подключить».
5. Для сохранения результатов нажмите «Экспорт CSV».

Скорость Serial: 115200. Приложение отображает времена `lap_time_ms` и `total_time_ms`, рассчитанные прошивкой приёмника. Оно не пересчитывает круги по времени получения USB-пакетов.

Команды приёмнику: `STATUS` и `RESET` (строки с переводом строки).
