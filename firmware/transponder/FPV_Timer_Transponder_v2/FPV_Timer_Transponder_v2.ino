/*
  FPV Timer v2 - BLE Transponder
  Board: ESP32C3 Dev Module
  Library: NimBLE-Arduino 2.x

  NOTE:
  TX power is deliberately reduced to improve near-field selectivity.
  The actual 50 cm detection boundary must be calibrated at the real gate.
*/

#include <Arduino.h>
#include <NimBLEDevice.h>

// Set a unique name for each drone: FPV-0001 ... FPV-0006.
static const char* DEVICE_NAME = "FPV-0001";
static const uint16_t ADV_MIN_INTERVAL = 32; // 20 ms, units of 0.625 ms
static const uint16_t ADV_MAX_INTERVAL = 48; // 30 ms

void setup() {
  Serial.begin(115200);
  delay(300);

  NimBLEDevice::init("");
  NimBLEDevice::setPower(ESP_PWR_LVL_N12);

  NimBLEAdvertising* advertising = NimBLEDevice::getAdvertising();

  NimBLEAdvertisementData advData;
  advData.setName(DEVICE_NAME);
  advData.setFlags(0x06);

  advertising->setAdvertisementData(advData);
  advertising->setMinInterval(ADV_MIN_INTERVAL);
  advertising->setMaxInterval(ADV_MAX_INTERVAL);

  const bool started = advertising->start();

  Serial.println();
  Serial.println("# FPV Timer Transponder v2");
  Serial.print("# ID=");
  Serial.println(DEVICE_NAME);
  Serial.println("# TX_POWER=ESP_PWR_LVL_N12");
  Serial.print("# BLE advertising: ");
  Serial.println(started ? "STARTED" : "FAILED");
}

void loop() {
  delay(1000);
}
