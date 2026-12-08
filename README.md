# FPV Timer — Windows

Windows-интерфейс для BLE-приёмника FPV Timer на ESP32-S3.

## Возможности
- Подключение к USB Serial (115200 бод)
- Отображение состояния приёмника, пилота, RSSI и состояния BLE
- Отображение старта и кругов
- Использование времени круга и общего времени из прошивки (без пересчёта на ПК)
- Сброс заезда командой RESET
- Запрос состояния командой STATUS
- Экспорт таблицы кругов в CSV (UTF-8 с BOM, удобно для Excel)

## Требования
- Windows 10/11
- Python 3.10 или новее
- USB-драйвер платы ESP32-S3
- Закрытый Arduino Serial Monitor и другие программы, занявшие COM-порт

## Запуск
1. Установите Python с https://www.python.org/downloads/ и включите Add Python to PATH.
2. Откройте PowerShell в папке windows_app.
3. Выполните:
   `python -m pip install -r requirements.txt`
4. Запустите:
   `python fpv_timer.py`
5. Выберите COM-порт и нажмите «Подключить».

Скорость порта: 115200.

## Протокол
Приложение принимает JSON Lines от приёмника. Поддерживаются события `boot`, `status`, `telemetry`, `start`, `lap`, `error`.
При подключении отправляется `STATUS\n`; кнопка сброса отправляет `RESET\n`.

Важно: точность хронометража определяется прошивкой ESP32-S3. Windows только отображает полученные значения `lap_time_ms` и `total_time_ms`.
