/*
  FPV Timer Receiver v3 - BLE + Wi-Fi AP + WebSocket
  Board: ESP32-S3 Dev Module (N16R8)
  Libraries:
    - NimBLE-Arduino 2.x
    - WebSockets by Markus Sattler (Links2004)

  Keeps the v2 RSSI pass-by algorithm and first-pass-start / next-pass-lap logic.
  Supports six independent pilot detector/timer contexts: FPV-0001 ... FPV-0006.
*/

#include <Arduino.h>
#include <WiFi.h>
#include <WebSocketsServer.h>
#include <NimBLEDevice.h>
#include <esp_timer.h>

static const uint32_t SERIAL_BAUD = 115200;
static const char* WIFI_SSID = "FPV-TIMER";
static const char* WIFI_PASSWORD = "FPVrace2026";
static const uint16_t WEBSOCKET_PORT = 81;
static const uint8_t PILOT_COUNT = 6;

// Detection tuning retained from the supplied v2 firmware.
static const int16_t RSSI_ENTER_DBM = -78;
static const int16_t REARM_DROP_DB = 6;
static const int16_t PEAK_TO_FALL_DB = 8;
static const uint8_t MEDIAN_WINDOW = 5;
static const uint8_t ENTER_CONFIRM_SAMPLES = 3;
static const uint8_t FALL_CONFIRM_SAMPLES = 3;
static const uint32_t MIN_CANDIDATE_MS = 120;
static const uint32_t MAX_CANDIDATE_MS = 3000;
static const uint32_t REARM_HOLD_MS = 500;
static const uint32_t MIN_LAP_INTERVAL_MS = 2000;
static const uint32_t TELEMETRY_INTERVAL_MS = 150;

struct RxPacket {
  int64_t timestampUs;
  int8_t rssi;
  uint8_t pilotIndex;
};

static QueueHandle_t packetQueue = nullptr;
static WebSocketsServer webSocket(WEBSOCKET_PORT);

enum DetectorState : uint8_t {
  WAITING_FOR_SIGNAL = 0,
  TRACKING_CANDIDATE = 1,
  WAITING_FOR_REARM = 2
};

struct PilotContext {
  char name[9];
  DetectorState detectorState = WAITING_FOR_SIGNAL;
  int8_t rssiHistory[MEDIAN_WINDOW] = {};
  uint8_t historyCount = 0;
  uint8_t historyPos = 0;
  int8_t filteredRssi = -127;
  int8_t peakRssi = -127;
  int64_t peakTimestampUs = 0;
  int64_t candidateStartUs = 0;
  int64_t lastLapTimestampUs = 0;
  int64_t belowRearmStartUs = 0;
  uint8_t enterCount = 0;
  uint8_t fallCount = 0;
  uint32_t lapNumber = 0;
  bool timerStarted = false;
  int64_t firstPassTimestampUs = 0;
  int64_t lastTelemetryUs = 0;
};

static PilotContext pilots[PILOT_COUNT];

static int pilotIndexFromName(const std::string& name) {
  for (uint8_t i = 0; i < PILOT_COUNT; ++i) {
    if (name == pilots[i].name) return i;
  }
  return -1;
}

class ScanCallbacks : public NimBLEScanCallbacks {
  void onResult(const NimBLEAdvertisedDevice* device) override {
    if (!device || !device->haveName()) return;
    const int index = pilotIndexFromName(device->getName());
    if (index < 0 || !packetQueue) return;

    RxPacket packet;
    packet.timestampUs = esp_timer_get_time();
    packet.rssi = (int8_t)device->getRSSI();
    packet.pilotIndex = (uint8_t)index;
    xQueueSend(packetQueue, &packet, 0);
  }
};

static ScanCallbacks scanCallbacks;

static const char* stateName(DetectorState state) {
  switch (state) {
    case WAITING_FOR_SIGNAL: return "WAITING";
    case TRACKING_CANDIDATE: return "CANDIDATE";
    case WAITING_FOR_REARM: return "REARM";
    default: return "UNKNOWN";
  }
}

static void emitJson(const String& json) {
  Serial.println(json);
  String payload = json;
webSocket.broadcastTXT(payload);
}

static int8_t medianOfHistory(const PilotContext& p) {
  int8_t values[MEDIAN_WINDOW];
  for (uint8_t i = 0; i < p.historyCount; ++i) values[i] = p.rssiHistory[i];

  for (uint8_t i = 0; i < p.historyCount; ++i) {
    for (uint8_t j = i + 1; j < p.historyCount; ++j) {
      if (values[j] < values[i]) {
        int8_t t = values[i];
        values[i] = values[j];
        values[j] = t;
      }
    }
  }
  return values[p.historyCount / 2];
}

static void emitStatus(const char* status, int pilotIndex = -1) {
  String json = "{\"type\":\"status\",\"status\":\"";
  json += status;
  json += "\",\"ip\":\"";
  json += WiFi.softAPIP().toString();
  json += "\",\"connected_clients\":";
  json += String(webSocket.connectedClients());
  json += ",\"pilots\":[";
  bool first = true;
  for (uint8_t i = 0; i < PILOT_COUNT; ++i) {
    if (pilotIndex >= 0 && i != pilotIndex) continue;
    if (!first) json += ',';
    first = false;
    json += "{\"pilot\":\"";
    json += pilots[i].name;
    json += "\",\"state\":\"";
    json += stateName(pilots[i].detectorState);
    json += "\",\"timer_started\":";
    json += pilots[i].timerStarted ? "true" : "false";
    json += ",\"lap\":";
    json += String(pilots[i].lapNumber);
    json += '}';
  }
  json += "]}";
  emitJson(json);
}

static void emitTelemetry(uint8_t index, int8_t rawRssi, int64_t nowUs) {
  PilotContext& p = pilots[index];
  if (nowUs - p.lastTelemetryUs < (int64_t)TELEMETRY_INTERVAL_MS * 1000) return;
  p.lastTelemetryUs = nowUs;

  String json = "{\"type\":\"telemetry\",\"pilot\":\"";
  json += p.name;
  json += "\",\"raw_rssi\":";
  json += String(rawRssi);
  json += ",\"filtered_rssi\":";
  json += String(p.filteredRssi);
  json += ",\"state\":\"";
  json += stateName(p.detectorState);
  json += "\",\"enter_count\":";
  json += String(p.enterCount);
  json += ",\"peak_rssi\":";
  json += String(p.peakRssi);
  json += ",\"fall_count\":";
  json += String(p.fallCount);
  json += ",\"enter_threshold\":";
  json += String(RSSI_ENTER_DBM);
  json += ",\"rearm_threshold\":";
  json += String((p.peakRssi > -127) ? (int16_t)(p.peakRssi - REARM_DROP_DB) : -127);
  json += ",\"timestamp_us\":";
  json += String((long long)nowUs);
  json += '}';
  emitJson(json);
}

static void resetPilot(uint8_t index, bool notify = true) {
  PilotContext& p = pilots[index];
  p.detectorState = WAITING_FOR_SIGNAL;
  memset(p.rssiHistory, 0, sizeof(p.rssiHistory));
  p.historyCount = 0;
  p.historyPos = 0;
  p.filteredRssi = -127;
  p.peakRssi = -127;
  p.peakTimestampUs = 0;
  p.candidateStartUs = 0;
  p.lastLapTimestampUs = 0;
  p.belowRearmStartUs = 0;
  p.enterCount = 0;
  p.fallCount = 0;
  p.lapNumber = 0;
  p.timerStarted = false;
  p.firstPassTimestampUs = 0;
  p.lastTelemetryUs = 0;

  if (notify) {
    String json = "{\"type\":\"status\",\"status\":\"RESET\",\"pilot\":\"";
    json += p.name;
    json += "\"}";
    emitJson(json);
  }
}

static void resetAll() {
  for (uint8_t i = 0; i < PILOT_COUNT; ++i) resetPilot(i, false);
  emitStatus("RESET");
}

static void emitPassEvent(uint8_t index, int64_t eventTimestampUs, int8_t eventRssi) {
  PilotContext& p = pilots[index];
  if (!p.timerStarted) {
    p.timerStarted = true;
    p.firstPassTimestampUs = eventTimestampUs;
    p.lastLapTimestampUs = eventTimestampUs;

    String json = "{\"type\":\"start\",\"pilot\":\"";
    json += p.name;
    json += "\",\"timestamp_us\":";
    json += String((long long)eventTimestampUs);
    json += ",\"rssi\":";
    json += String(eventRssi);
    json += '}';
    emitJson(json);
    return;
  }

  const int64_t lapUs = eventTimestampUs - p.lastLapTimestampUs;
  if (lapUs < (int64_t)MIN_LAP_INTERVAL_MS * 1000) return;

  p.lastLapTimestampUs = eventTimestampUs;
  ++p.lapNumber;

  String json = "{\"type\":\"lap\",\"pilot\":\"";
  json += p.name;
  json += "\",\"lap\":";
  json += String(p.lapNumber);
  json += ",\"lap_time_ms\":";
  json += String((long)(lapUs / 1000));
  json += ",\"total_time_ms\":";
  json += String((long)((eventTimestampUs - p.firstPassTimestampUs) / 1000));
  json += ",\"timestamp_us\":";
  json += String((long long)eventTimestampUs);
  json += ",\"rssi\":";
  json += String(eventRssi);
  json += '}';
  emitJson(json);
}

static void processPacket(const RxPacket& packet) {
  PilotContext& p = pilots[packet.pilotIndex];

  p.rssiHistory[p.historyPos] = packet.rssi;
  p.historyPos = (p.historyPos + 1) % MEDIAN_WINDOW;
  if (p.historyCount < MEDIAN_WINDOW) ++p.historyCount;
  p.filteredRssi = medianOfHistory(p);

  const int64_t nowUs = packet.timestampUs;
  switch (p.detectorState) {
    case WAITING_FOR_SIGNAL:
      if (p.filteredRssi >= RSSI_ENTER_DBM) {
        if (p.enterCount < 255) ++p.enterCount;
      } else {
        p.enterCount = 0;
      }
      if (p.enterCount >= ENTER_CONFIRM_SAMPLES) {
        p.detectorState = TRACKING_CANDIDATE;
        p.candidateStartUs = nowUs;
        p.peakRssi = p.filteredRssi;
        p.peakTimestampUs = nowUs;
        p.fallCount = 0;
        p.enterCount = 0;
      }
      break;

    case TRACKING_CANDIDATE: {
      if (p.filteredRssi > p.peakRssi) {
        p.peakRssi = p.filteredRssi;
        p.peakTimestampUs = nowUs;
        p.fallCount = 0;
      }
      const bool enoughTime =
          (nowUs - p.candidateStartUs) >= (int64_t)MIN_CANDIDATE_MS * 1000;
      const bool fellFromPeak =
          p.filteredRssi <= (p.peakRssi - PEAK_TO_FALL_DB);
      if (enoughTime && fellFromPeak) {
        if (p.fallCount < 255) ++p.fallCount;
      } else {
        p.fallCount = 0;
      }
      if (p.fallCount >= FALL_CONFIRM_SAMPLES) {
        emitPassEvent(packet.pilotIndex, p.peakTimestampUs, p.peakRssi);
        p.detectorState = WAITING_FOR_REARM;
        p.belowRearmStartUs = 0;
        p.fallCount = 0;
      } else if ((nowUs - p.candidateStartUs) >
                 (int64_t)MAX_CANDIDATE_MS * 1000) {
        p.detectorState = WAITING_FOR_REARM;
        p.belowRearmStartUs = 0;
      }
      break;
    }

    case WAITING_FOR_REARM: {
      const int16_t rearmThreshold =
          (p.peakRssi > -127) ? (int16_t)(p.peakRssi - REARM_DROP_DB) : -127;
      if (p.filteredRssi <= rearmThreshold) {
        if (p.belowRearmStartUs == 0) p.belowRearmStartUs = nowUs;
        if ((nowUs - p.belowRearmStartUs) >= (int64_t)REARM_HOLD_MS * 1000) {
          p.detectorState = WAITING_FOR_SIGNAL;
          p.belowRearmStartUs = 0;
          p.enterCount = 0;
          p.peakRssi = -127;
        }
      } else {
        p.belowRearmStartUs = 0;
      }
      break;
    }
  }
  emitTelemetry(packet.pilotIndex, packet.rssi, nowUs);
}

static void handleCommand(String command) {
  command.trim();
  command.toUpperCase();
  if (command == "RESET" || command == "RESET ALL") {
    resetAll();
    return;
  }
  if (command == "STATUS") {
    emitStatus("OK");
    return;
  }
  if (command.startsWith("RESET ")) {
    String id = command.substring(6);
    for (uint8_t i = 0; i < PILOT_COUNT; ++i) {
      if (id == pilots[i].name) {
        resetPilot(i);
        return;
      }
    }
  }
  emitJson("{\"type\":\"error\",\"message\":\"Unknown command. Use STATUS, RESET, or RESET FPV-0001..FPV-0006\"}");
}

static void handleSerialCommands() {
  static String command;
  while (Serial.available()) {
    const char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (command.length()) handleCommand(command);
      command = "";
    } else if (c >= 32 && c <= 126 && command.length() < 80) {
      command += c;
    }
  }
}

static void webSocketEvent(uint8_t client, WStype_t type, uint8_t* payload, size_t length) {
  if (type == WStype_CONNECTED) {
    String hello = "{\"type\":\"boot\",\"firmware\":\"FPV Timer Receiver v3 WiFi\",\"ip\":\"";
    hello += WiFi.softAPIP().toString();
    hello += "\",\"websocket_port\":";
    hello += String(WEBSOCKET_PORT);
    hello += ",\"pilot_count\":";
    hello += String(PILOT_COUNT);
    hello += '}';
    webSocket.sendTXT(client, hello);
    emitStatus("CLIENT_CONNECTED");
  } else if (type == WStype_TEXT) {
    String command;
    for (size_t i = 0; i < length; ++i) command += (char)payload[i];
    handleCommand(command);
  }
}

void setup() {
  Serial.begin(SERIAL_BAUD);
  delay(400);

  for (uint8_t i = 0; i < PILOT_COUNT; ++i) {
    snprintf(pilots[i].name, sizeof(pilots[i].name), "FPV-%04u", i + 1);
  }

  packetQueue = xQueueCreate(240, sizeof(RxPacket));

  WiFi.mode(WIFI_AP);
  WiFi.softAP(WIFI_SSID, WIFI_PASSWORD);
  delay(100);
  webSocket.begin();
  webSocket.onEvent(webSocketEvent);

  NimBLEDevice::init("FPV-TIMER-RX");
  NimBLEScan* scan = NimBLEDevice::getScan();
  scan->setScanCallbacks(&scanCallbacks, true);
  scan->setActiveScan(false);
  scan->setInterval(100);
  scan->setWindow(90);

  String boot = "{\"type\":\"boot\",\"firmware\":\"FPV Timer Receiver v3 WiFi\",\"ssid\":\"";
  boot += WIFI_SSID;
  boot += "\",\"ip\":\"";
  boot += WiFi.softAPIP().toString();
  boot += "\",\"websocket_port\":";
  boot += String(WEBSOCKET_PORT);
  boot += ",\"pilot_count\":";
  boot += String(PILOT_COUNT);
  boot += '}';
  emitJson(boot);
  emitStatus("SCANNING");

  scan->start(0, false);
}

void loop() {
  webSocket.loop();
  handleSerialCommands();

  RxPacket packet;
  uint8_t processed = 0;
  while (packetQueue && processed < 40 &&
         xQueueReceive(packetQueue, &packet, 0) == pdTRUE) {
    if (packet.pilotIndex < PILOT_COUNT) processPacket(packet);
    ++processed;
  }
  delay(1);
}