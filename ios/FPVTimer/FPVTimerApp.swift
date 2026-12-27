import SwiftUI
import Combine
import Network
import AVFoundation
import AudioToolbox
import UniformTypeIdentifiers
import Charts

@main
struct FPVTimerApp: App {
    var body: some Scene { WindowGroup { RaceView() } }
}

struct Pilot: Identifiable {
    let id: String
    var name: String
    var laps = 0
    var last: Int?
    var best: Int?
    var total = 0
    var started = false
    var finished = false
    var status = "ОЖИДАНИЕ"
    var lapTimes: [Int] = []
}

struct LapRecord: Identifiable {
    let id = UUID()
    let pilot: String
    let lap: Int
    let time: Int
    let total: Int
}

enum RacePhase { case idle, countdown, running, stopped }

@MainActor
final class RaceModel: ObservableObject {
    @Published var pilots: [Pilot] = (1...6).map { Pilot(id: String(format: "FPV-%04d", $0), name: "Пилот \($0)") }
    @Published var records: [LapRecord] = []
    @Published var phase: RacePhase = .idle
    @Published var countdown = "10"
    @Published var raceLabel = "ГОТОВ К ЗАЕЗДУ"
    @Published var connection = "НЕ ПОДКЛЮЧЕНО"
    @Published var connected = false
    @Published var host = UserDefaults.standard.string(forKey: "receiver_ip") ?? "192.168.4.1"
    @Published var raceLaps = UserDefaults.standard.integer(forKey: "race_laps") == 0 ? 5 : UserDefaults.standard.integer(forKey: "race_laps")
    @Published var theme = UserDefaults.standard.string(forKey: "theme") ?? "Тёмная"
    @Published var musicEnabled = UserDefaults.standard.object(forKey: "music_enabled") as? Bool ?? true
    @Published var selectedPilot: String?
    @Published var showSettings = false
    @Published var showResults = false
    @Published var renameTarget: String?
    @Published var renameText = ""
    @Published var showRename = false
    @Published var selectedMusicName = "Не выбрана"

    private var socket: URLSessionWebSocketTask?
    private var session = URLSession(configuration: .default)
    private var raceStart: Date?
    private var countdownTask: Task<Void, Never>?
    private var player: AVAudioPlayer?
    private var musicBookmark: Data?

    init() {
        for i in pilots.indices {
            pilots[i].name = UserDefaults.standard.string(forKey: "pilot_name_" + pilots[i].id) ?? pilots[i].name
        }
        musicBookmark = UserDefaults.standard.data(forKey: "music_bookmark")
        if musicBookmark != nil { selectedMusicName = UserDefaults.standard.string(forKey: "music_name") ?? "Выбрана" }
    }

    func connect() {
        guard let url = URL(string: "ws://\(host):81") else { connection = "НЕВЕРНЫЙ АДРЕС"; return }
        disconnect()
        UserDefaults.standard.set(host, forKey: "receiver_ip")
        connection = "ПОДКЛЮЧЕНИЕ…"
        let task = session.webSocketTask(with: url)
        socket = task
        task.resume()
        connected = true
        connection = "ПОДКЛЮЧЕНО • \(host)"
        task.send(.string("STATUS")) { [weak self] error in
            if let error { Task { @MainActor in self?.connection = "ОШИБКА: \(error.localizedDescription)" } }
        }
        receiveNext()
    }

    func disconnect() {
        socket?.cancel(with: .normalClosure, reason: nil)
        socket = nil
        connected = false
        connection = "НЕ ПОДКЛЮЧЕНО"
    }

    private func receiveNext() {
        guard let task = socket else { return }
        task.receive { [weak self] result in
            Task { @MainActor in
                guard let self else { return }
                switch result {
                case .success(let message):
                    let text: String
                    switch message { case .string(let s): text = s; case .data(let d): text = String(data: d, encoding: .utf8) ?? ""; @unknown default: text = "" }
                    for line in text.split(whereSeparator: \.isNewline) { self.handle(String(line)) }
                    self.receiveNext()
                case .failure(let error):
                    self.connected = false
                    self.connection = "СВЯЗЬ ПОТЕРЯНА: \(error.localizedDescription)"
                    self.socket = nil
                }
            }
        }
    }

    private func handle(_ text: String) {
        guard let data = text.data(using: .utf8), let e = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        let type = e["type"] as? String ?? ""
        let id = e["pilot"] as? String ?? e["pilot_id"] as? String ?? ""
        if type == "boot" { connection = "ПРИЁМНИК ГОТОВ • \(e["firmware"] as? String ?? "")"; return }
        if type == "error" { connection = "ОШИБКА: \(e["message"] as? String ?? "")"; return }
        guard let i = pilots.firstIndex(where: { $0.id == id }) else { return }
        if type == "status" || type == "telemetry" {
            if type == "status", !pilots[i].finished { pilots[i].status = (e["state"] as? String ?? "НА СВЯЗИ").uppercased() }
            if type == "telemetry", !pilots[i].finished && !pilots[i].started { pilots[i].status = "СИГНАЛ BLE" }
        }
        if type == "start" || type == "lap" {
            guard phase == .running, !pilots[i].finished else { return }
            let elapsed = Int(max(0, Date().timeIntervalSince(raceStart ?? Date()) * 1000))
            let lap = pilots[i].started ? (e["lap_time_ms"] as? Int ?? elapsed) : elapsed
            pilots[i].started = true
            pilots[i].laps += 1
            pilots[i].last = lap
            pilots[i].total += lap
            pilots[i].lapTimes.append(lap)
            pilots[i].best = min(pilots[i].best ?? lap, lap)
            pilots[i].finished = pilots[i].laps >= raceLaps
            pilots[i].status = pilots[i].finished ? "ФИНИШ" : "В ЗАЕЗДЕ"
            records.insert(LapRecord(pilot: pilots[i].name, lap: pilots[i].laps, time: lap, total: pilots[i].total), at: 0)
            if pilots.allSatisfy({ $0.finished }) { stop(all: true) }
        }
    }

    func start() {
        guard connected else { connection = "СНАЧАЛА ПОДКЛЮЧИТЕСЬ К ПРИЁМНИКУ"; return }
        guard phase == .idle else { return }
        phase = .countdown
        raceLabel = "ПОДГОТОВКА К СТАРТУ"
        countdownTask?.cancel()
        countdownTask = Task {
            for n in stride(from: 10, through: 1, by: -1) {
                if Task.isCancelled { return }
                countdown = String(n)
                if n <= 3 { AudioServicesPlaySystemSound(1057) }
                try? await Task.sleep(for: .seconds(1))
            }
            if Task.isCancelled { return }
            phase = .running
            raceStart = Date()
            raceLabel = "ЗАЕЗД ИДЁТ"
            countdown = "СТАРТ!"
            AudioServicesPlaySystemSound(1005)
            playMusic()
        }
    }

    func stop(all: Bool = false) {
        guard phase == .countdown || phase == .running else { return }
        countdownTask?.cancel()
        player?.stop()
        phase = .stopped
        raceLabel = all ? "ВСЕ ФИНИШИРОВАЛИ" : "ЗАЕЗД ОСТАНОВЛЕН"
        countdown = "ФИНИШ"
        let elapsed = Int(max(0, Date().timeIntervalSince(raceStart ?? Date()) * 1000))
        for i in pilots.indices where !pilots[i].finished {
            pilots[i].status = "НЕ ФИНИШИРОВАЛ"
            if pilots[i].started { pilots[i].total = elapsed }
        }
    }

    func reset() {
        guard connected else { connection = "СНАЧАЛА ПОДКЛЮЧИТЕСЬ"; return }
        socket?.send(.string("RESET")) { _ in }
        countdownTask?.cancel()
        player?.stop()
        for i in pilots.indices {
            pilots[i].laps = 0; pilots[i].last = nil; pilots[i].best = nil; pilots[i].total = 0
            pilots[i].started = false; pilots[i].finished = false; pilots[i].status = "ОЖИДАНИЕ"; pilots[i].lapTimes = []
        }
        records = []; phase = .idle; countdown = "10"; raceLabel = "ГОТОВ К ЗАЕЗДУ"; raceStart = nil
    }

    func rename(_ pilot: Pilot) {
        renameTarget = pilot.id; renameText = pilot.name; showRename = true
    }
    func saveRename() {
        guard let id = renameTarget, let i = pilots.firstIndex(where: { $0.id == id }), !renameText.trimmingCharacters(in: .whitespaces).isEmpty else { return }
        pilots[i].name = String(renameText.trimmingCharacters(in: .whitespaces).prefix(24))
        UserDefaults.standard.set(pilots[i].name, forKey: "pilot_name_" + id)
    }
    func saveSettings() {
        raceLaps = min(50, max(1, raceLaps))
        UserDefaults.standard.set(raceLaps, forKey: "race_laps")
        UserDefaults.standard.set(theme, forKey: "theme")
        UserDefaults.standard.set(musicEnabled, forKey: "music_enabled")
    }
    func chooseMusic(_ url: URL) {
        guard url.startAccessingSecurityScopedResource() else { return }
        defer { url.stopAccessingSecurityScopedResource() }
        do {
            musicBookmark = try url.bookmarkData(options: [], includingResourceValuesForKeys: nil, relativeTo: nil)
            UserDefaults.standard.set(musicBookmark, forKey: "music_bookmark")
            UserDefaults.standard.set(url.lastPathComponent, forKey: "music_name")
            selectedMusicName = url.lastPathComponent
        } catch { connection = "НЕ УДАЛОСЬ СОХРАНИТЬ ФАЙЛ" }
    }
    private func playMusic() {
        guard musicEnabled, let data = musicBookmark else { return }
        var isStale = false
        guard let url = try? URL(resolvingBookmarkData: data, options: [], relativeTo: nil, bookmarkDataIsStale: &isStale),
              url.startAccessingSecurityScopedResource() else { return }
        do {
            player = try AVAudioPlayer(contentsOf: url)
            player?.prepareToPlay()
            player?.play()
        } catch {
            url.stopAccessingSecurityScopedResource()
            connection = "ОШИБКА MP3: \(error.localizedDescription)"
        }
    }
    func time(_ ms: Int?) -> String {
        guard let ms else { return "—" }
        return String(format: "%02d:%02d.%03d", ms / 60000, (ms % 60000) / 1000, ms % 1000)
    }
}

struct RaceView: View {
    @StateObject private var model = RaceModel()
    @State private var musicPicker = false
    private var dark: Bool { model.theme == "Тёмная" }
    private var bg: Color { dark ? Color(red: 0.04, green: 0.05, blue: 0.07) : Color(red: 0.95, green: 0.97, blue: 0.99) }
    private var panel: Color { dark ? Color(red: 0.11, green: 0.13, blue: 0.16) : .white }
    private var fg: Color { dark ? .white : Color(red: 0.10, green: 0.15, blue: 0.22) }
    private var accent: Color { model.theme == "Google" ? Color(red: 0.15, green: 0.55, blue: 0.35) : Color(red: 0.10, green: 0.40, blue: 0.95) }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 12) {
                    HStack {
                        Text("FPV TIMER").font(.system(size: 25, weight: .black, design: .rounded)).foregroundStyle(accent)
                        Spacer()
                        Circle().fill(model.connected ? .green : .red).frame(width: 9, height: 9)
                        Text(model.connection).font(.system(size: 10, weight: .semibold)).foregroundStyle(fg).lineLimit(2)
                    }
                    HStack {
                        TextField("IP приёмника", text: $model.host).textInputAutocapitalization(.never).keyboardType(.URL).autocorrectionDisabled().padding(10).background(panel).clipShape(RoundedRectangle(cornerRadius: 10))
                        Button(model.connected ? "ОТКЛ." : "ПОДКЛ.") { model.connected ? model.disconnect() : model.connect() }
                            .buttonStyle(.borderedProminent).tint(accent)
                        Button { model.showSettings = true } label: { Image(systemName: "gearshape.fill") }.buttonStyle(.bordered)
                    }
                    HStack {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(model.raceLabel).font(.system(size: 12, weight: .bold)).foregroundStyle(accent)
                            Text(model.countdown).font(.system(size: 30, weight: .black, design: .rounded)).foregroundStyle(accent)
                        }
                        Spacer()
                        Button { model.start() } label: { Label("СТАРТ", systemImage: "play.fill").frame(minWidth: 92) }
                            .buttonStyle(.borderedProminent).tint(accent).disabled(model.phase != .idle)
                        Button { model.stop() } label: { Label("СТОП", systemImage: "stop.fill").frame(minWidth: 80) }
                            .buttonStyle(.bordered).disabled(model.phase != .running && model.phase != .countdown)
                    }.padding(12).background(panel).clipShape(RoundedRectangle(cornerRadius: 14))
                    HStack { Text("ПИЛОТЫ").font(.caption.bold()); Spacer(); Text("НАЖМИТЕ ДЛЯ ПЕРЕИМЕНОВАНИЯ").font(.system(size: 9)).foregroundStyle(.secondary) }
                    LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 9) {
                        ForEach(model.pilots) { p in
                            Button { model.rename(p) } label: {
                                VStack(alignment: .leading, spacing: 5) {
                                    Text(p.name).font(.system(size: 15, weight: .bold)).lineLimit(1)
                                    Text(p.id + " • " + p.status).font(.system(size: 9, weight: .medium)).foregroundStyle(.secondary).lineLimit(1)
                                    HStack { Text("КРУГИ"); Spacer(); Text("\(p.laps)/\(model.raceLaps)") }.font(.system(size: 11, weight: .semibold))
                                    metric("Посл.", model.time(p.last))
                                    metric("Луч.", model.time(p.best))
                                    metric("Общее", model.time(p.total == 0 ? nil : p.total))
                                }.foregroundStyle(fg).padding(11).frame(maxWidth: .infinity, minHeight: 142, alignment: .leading)
                                    .background(panel).clipShape(RoundedRectangle(cornerRadius: 13))
                                    .overlay(RoundedRectangle(cornerRadius: 13).stroke(p.finished ? .green.opacity(0.7) : accent.opacity(0.18), lineWidth: 1))
                            }.buttonStyle(.plain)
                        }
                    }
                    HStack {
                        Text("ИСТОРИЯ КРУГОВ").font(.caption.bold())
                        Spacer()
                        Button("РЕЗУЛЬТАТЫ") { model.showResults = true }.font(.caption.bold())
                        Button("СБРОС") { model.reset() }.font(.caption.bold()).foregroundStyle(.red)
                    }
                    VStack(alignment: .leading, spacing: 5) {
                        if model.records.isEmpty { Text("Пока нет кругов").foregroundStyle(.secondary) }
                        ForEach(model.records.prefix(25)) { r in
                            HStack { Text(r.pilot).lineLimit(1); Spacer(); Text("#\(r.lap)"); Text(model.time(r.time)).monospacedDigit() }
                                .font(.system(size: 11)).foregroundStyle(fg)
                            Divider()
                        }
                    }.padding(10).frame(maxWidth: .infinity, alignment: .leading).background(panel).clipShape(RoundedRectangle(cornerRadius: 12))
                }.padding(12)
            }.background(bg).foregroundStyle(fg)
                .navigationBarHidden(true)
                .sheet(isPresented: $model.showSettings) { settings }
                .sheet(isPresented: $model.showResults) { results }
                .alert("Переименовать пилота", isPresented: $model.showRename) {
                    TextField("Имя пилота", text: $model.renameText)
                    Button("Отмена", role: .cancel) {}
                    Button("Сохранить") { model.saveRename() }
                }
                .fileImporter(isPresented: $musicPicker, allowedContentTypes: [.audio], allowsMultipleSelection: false) { result in
                    if case .success(let urls) = result, let url = urls.first { model.chooseMusic(url) }
                }
        }.preferredColorScheme(dark ? .dark : .light)
    }

    private func metric(_ label: String, _ value: String) -> some View {
        HStack { Text(label).foregroundStyle(.secondary); Spacer(); Text(value).fontWeight(.semibold).monospacedDigit() }.font(.system(size: 11))
    }

    private var settings: some View {
        NavigationStack {
            Form {
                Section("Заезд") {
                    Stepper("Кругов до финиша: \(model.raceLaps)", value: $model.raceLaps, in: 1...50)
                    Toggle("Музыка после стартового сигнала", isOn: $model.musicEnabled)
                    Button("Выбрать MP3: \(model.selectedMusicName)") { musicPicker = true }
                }
                Section("Оформление") {
                    Picker("Тема", selection: $model.theme) {
                        Text("Светлая").tag("Светлая")
                        Text("Тёмная").tag("Тёмная")
                        Text("Google").tag("Google")
                    }
                }
                Section("Приёмник") { Text("Wi-Fi: FPV-TIMER"); Text("Пароль: FPVrace2026"); Text("WebSocket: ws://192.168.4.1:81") }
            }
            .navigationTitle("Настройки")
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Готово") { model.saveSettings(); model.showSettings = false } } }
        }
    }

    private var results: some View {
        let ordered = model.pilots.sorted { a, b in
            if a.finished != b.finished { return a.finished }
            if a.laps != b.laps { return a.laps > b.laps }
            return a.total < b.total
        }
        return NavigationStack {
            List {
                ForEach(ordered) { p in
                    let index = (ordered.firstIndex(where: { $0.id == p.id }) ?? 0) + 1
                    VStack(alignment: .leading, spacing: 5) {
                        HStack {
                            Text("#\(index)  \(p.name)").fontWeight(.bold)
                            Spacer()
                            Text(p.status).font(.caption).foregroundStyle(p.finished ? .green : .secondary)
                        }
                        HStack { Text("Круги: \(p.laps)"); Spacer(); Text("Общее: \(model.time(p.total == 0 ? nil : p.total))"); Spacer(); Text("Лучший: \(model.time(p.best))") }.font(.caption).foregroundStyle(.secondary)
                        if !p.lapTimes.isEmpty {
                            Chart(Array(p.lapTimes.enumerated()), id: \.offset) { item in
                                BarMark(x: .value("Круг", item.offset + 1), y: .value("Время", item.element))
                            }.frame(height: 90)
                        }
                    }.padding(.vertical, 4)
                }
            }.navigationTitle("Результаты").toolbar { ToolbarItem(placement: .confirmationAction) { Button("Закрыть") { model.showResults = false } } }
        }
    }
}
