# FPV Timer

DIY-система хронометража FPV-заездов на BLE: ESP32-C3 транспондеры, ESP32-S3 приёмник, приложения для Windows и Android.

## Состав релиза
- **Прошивка приёмника** — ESP32-S3 N16R8, BLE-сканирование до шести пилотов, USB Serial и Wi-Fi WebSocket.
- **Прошивка транспондера** — ESP32-C3 SuperMini, BLE advertising с индивидуальным ID пилота.
- **Windows** — полноэкранное приложение, USB Serial/Wi-Fi, до шести пилотов, результаты, графики кругов, история, CSV и музыка.
- **Android** — портретная и альбомная ориентация, до шести пилотов, результаты и графики кругов, переименование пилотов, три темы, выбор папки/MP3 для музыки.

## Wi-Fi приёмника
Текущая прошивка приёмника создаёт точку доступа:

| Параметр | Значение |
|---|---|
| Wi-Fi SSID | `FPV-TIMER` |
| Пароль | `FPVrace2026` |
| IP приёмника | `192.168.4.1` |
| WebSocket | `ws://192.168.4.1:81` |
| USB Serial | `115200` |

Подключите компьютер или телефон к сети `FPV-TIMER`, затем откройте приложение.

## Прошивка устройств
Подробная инструкция: [firmware/README_RU.md](firmware/README_RU.md).

Кратко:
- Приёмник: `firmware/receiver/FPV_Timer_Receiver_v3_WIFI/FPV_Timer_Receiver_v3_WIFI.ino`, плата `ESP32S3 Dev Module`.
- Транспондер: `firmware/transponder/FPV_Timer_Transponder_v2/FPV_Timer_Transponder_v2.ino`, плата `ESP32C3 Dev Module`.
- Библиотеки: NimBLE-Arduino 2.x; для приёмника также WebSockets (Links2004).
- Для каждого дополнительного пилота прошивается отдельный ESP32-C3 с уникальным именем `FPV-0001` ... `FPV-0006`.

## Windows
Исходники: `windows_app/`.

Для запуска из исходников:
```powershell
py -m pip install -r windows_app/requirements.txt
py windows_app/fpv_timer.py
```

## Android
Проект Android Studio: `android/`.
Сборка APK:
```powershell
cd android
gradle --no-daemon :app:assembleDebug
```

## Готовые файлы
Откройте вкладку **Releases** репозитория. В релизе будут установщик Windows, EXE, Android APK, бинарные файлы прошивок и архив исходников прошивок.

## Ограничения измерения
Приёмник использует RSSI BLE и анализ профиля сигнала. RSSI зависит от ориентации антенны, положения дрона и отражений. Один приёмник не может строго доказать пересечение геометрической плоскости ворот. Зону обнаружения необходимо откалибровать на реальной рамке.
